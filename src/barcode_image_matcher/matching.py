"""``bim score``: decide, for each sampled product, which candidate image (if any) to keep.

Cheap evidence first: every candidate cached by ``bim retrieve`` is scored on its metadata alone
(``scoring.rank``: barcode in title or link, brand, pack size, variant words, name overlap,
source domain, image dimensions). Only the best candidate is downloaded and checked, and a
second one only when the first image turns out to be unusable, so at most
``ImageConfig.per_product`` (2) images are fetched per product.

Candidates come from the cache database only: this stage never calls Serper or Open Food
Facts. Its one network use is downloading those candidate images, which are cached by URL, so
a rerun costs nothing. Every product ends in matched / uncertain / unmatched with a reason code
in ``data/out/results.csv``, and ``data/out/score_log.jsonl`` keeps every candidate's score
and reasons. A run over the whole sample also writes counts to ``reports/summary.json``.
"""

from __future__ import annotations

import asyncio
import csv
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from barcode_image_matcher.cache import HttpCache
from barcode_image_matcher.config import USER_AGENT, Settings
from barcode_image_matcher.images import ImageResult, download_image
from barcode_image_matcher.retrieval import StatusTable
from barcode_image_matcher.scoring import (
    DECISIONS,
    REJECTION_CODES,
    Decision,
    ProductInfo,
    ScoredCandidate,
    decide,
    product_flags,
    rank,
)
from barcode_image_matcher.sizes import parse_size
from barcode_image_matcher.sources import Candidate, off, serper

STRATA = ("random", "hard_size_variant", "hard_multipack")
RESULT_COLUMNS = (
    "code stratum name brands size decision reason reasons score status path source rank title "
    "domain tier image_url page_url image_file image_width image_height license attribution"
).split()
# A host that failed like this usually fails for its other pictures too.
HOST_FAILURES = ("http_error", "timeout", "bad_url")
LIST_NAMES = ("retailer", "aggregator", "database", "blocked")


@dataclass
class Outcome:
    """What became of one product: the decision, the image kept and every download tried."""

    product: ProductInfo
    stratum: str
    decision: str
    reason: str
    reasons: tuple[str, ...]
    chosen: ScoredCandidate | None = None
    ranked: list[ScoredCandidate] = field(default_factory=list)
    attempts: list[ImageResult] = field(default_factory=list)

    @property
    def image(self) -> ImageResult | None:
        return self.attempts[-1] if self.attempts and self.attempts[-1].ok else None


@dataclass
class ScoreRun:
    products: int
    decisions: Counter
    images_saved: int
    images_failed: int
    wrote_summary: bool
    primary_reasons: dict[str, Counter]


def load_products(sample_path: Path) -> list[tuple[ProductInfo, str]]:
    """(product, stratum) for each row of a sample CSV (``bim sample``), in file order."""
    with sample_path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    products = []
    for row in rows:
        names = tuple(n for n in row["names"].split(" | ") if n) or (row["name"],)
        brands = tuple(b for b in row["brands"].split(" | ") if b)
        size = parse_size(row["size"]) if row["size"] else None
        products.append((ProductInfo(row["code"], names, brands, size), row["stratum"]))
    return products


def cached_candidates(cache: HttpCache, code: str, steps: list[dict[str, Any]]) -> list[Candidate]:
    """Candidates of the retrieval steps that ran, rebuilt from the cache; no network."""
    found: list[Candidate] = []
    for step in steps:
        source, query = step["source"], step["query"]
        if source == "off":
            response = off.lookup(cache, code)
            if response is not None:
                found += off.candidates(code, response)
        else:
            response = serper.lookup(cache, query)
            if response is not None:
                found += serper.candidates(source, response)
    return found


def _relative(path: Path, root: Path) -> str:
    path = path.resolve()
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name


def _host(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


async def _decide_with_images(
    product: ProductInfo,
    stratum: str,
    ranked: list[ScoredCandidate],
    download: Callable[[str, Path], Awaitable[ImageResult]],
    settings: Settings,
) -> Outcome:
    """Download the chosen image; when it fails, choose again among the rest, within the limit.

    Matched products' images go to ``data/images/``, uncertain ones to its ``uncertain/`` folder,
    by the decision at the time of the download. After a failure to reach the host (HTTP error,
    timeout, unusable URL) the candidates on the same host are dropped too; a bad picture
    (broken, too small, ...) only drops itself.
    """
    cfg = settings.scoring
    decision = decide(product, ranked, cfg)
    outcome = Outcome(product, stratum, decision.decision, decision.reason, decision.reasons)
    outcome.chosen, outcome.ranked = decision.chosen, ranked
    remaining = list(ranked)
    while outcome.chosen is not None and len(outcome.attempts) < settings.images.per_product:
        tried = outcome.chosen
        folder = settings.paths.images
        if outcome.decision == "uncertain":
            folder = settings.paths.uncertain_images
        result = await download(tried.candidate.image_url, folder / f"{product.code}.webp")
        outcome.attempts.append(result)
        if result.ok:
            if len(outcome.attempts) > 1:
                outcome.reasons += ("first_image_failed",)
            return outcome
        host = _host(tried.candidate.image_url)
        dropped = result.reason in HOST_FAILURES and host is not None
        remaining = [
            s
            for s in remaining
            if s is not tried and not (dropped and _host(s.candidate.image_url) == host)
        ]
        decision: Decision = decide(product, remaining, cfg)
        outcome.decision, outcome.reason = decision.decision, decision.reason
        outcome.reasons, outcome.chosen = decision.reasons, decision.chosen
    if outcome.attempts:  # every image tried failed
        outcome.decision, outcome.reason, outcome.chosen = "unmatched", "image_failed", None
        outcome.reasons = (*product_flags(product, cfg), "image_failed")
    return outcome


async def _score_all(
    settings: Settings,
    cache: HttpCache,
    todo: list[tuple[ProductInfo, str]],
    rows: dict[str, dict[str, Any]],
) -> list[Outcome]:
    root = settings.paths.root
    slots = asyncio.Semaphore(max(1, settings.http_concurrency))
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, follow_redirects=True
    ) as client:

        async def work(product: ProductInfo, stratum: str) -> Outcome:
            row = rows.get(product.code)
            if row is None or row["status"] != "done":
                return Outcome(product, stratum, "unmatched", "not_retrieved", ("not_retrieved",))
            found = cached_candidates(cache, product.code, row["steps"])
            ranked = rank(product, found, settings.scoring)

            async def download(url: str, dest: Path) -> ImageResult:
                async with slots:
                    return await download_image(client, cache, url, dest, settings.images, root)

            return await _decide_with_images(product, stratum, ranked, download, settings)

        return list(await asyncio.gather(*(work(p, s) for p, s in todo)))


def _result_row(outcome: Outcome, root: Path) -> dict[str, Any]:
    product, chosen, image = outcome.product, outcome.chosen, outcome.image
    row: dict[str, Any] = {
        "code": product.code,
        "stratum": outcome.stratum,
        "name": product.names[0],
        "brands": " | ".join(product.brands),
        "size": str(product.size) if product.size else "",
        "decision": outcome.decision,
        "reason": outcome.reason,
        "reasons": ";".join(outcome.reasons),
    }
    if chosen is not None:
        c = chosen.candidate
        row |= {
            "score": round(chosen.score, 2),
            "status": chosen.status,
            "path": chosen.path or "",
            "source": c.source,
            "rank": c.rank,
            "title": c.title,
            "domain": c.domain or "",
            "tier": chosen.tier,
            "image_url": c.image_url,
            "page_url": c.page_url or "",
            "license": c.license or "",
            "attribution": c.attribution or "",
        }
    if image is not None and image.path is not None:
        row |= {
            "image_file": _relative(image.path, root),
            "image_width": image.width,
            "image_height": image.height,
        }
    return row


def _log_entry(outcome: Outcome, settings: Settings) -> dict[str, Any]:
    product = outcome.product
    return {
        "code": product.code,
        "stratum": outcome.stratum,
        "names": list(product.names),
        "brands": list(product.brands),
        "size": str(product.size) if product.size else None,
        "flags": list(product_flags(product, settings.scoring)),
        "decision": outcome.decision,
        "reason": outcome.reason,
        "reasons": list(outcome.reasons),
        "chosen": outcome.chosen.as_dict() if outcome.chosen else None,
        "images": [a.as_dict(settings.paths.root) for a in outcome.attempts],
        "candidates": [s.as_dict() for s in outcome.ranked],
    }


def _counts(counter: Counter) -> dict[str, int]:
    """Largest count first, ties by key."""
    return dict(sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])))


def _by_decision(pairs: Sequence[tuple[str, Any]]) -> dict[str, dict[str, int]]:
    grouped: dict[str, Counter] = {d: Counter() for d in DECISIONS}
    for decision, key in pairs:
        grouped[decision][key] += 1
    return {d: _counts(c) for d, c in grouped.items()}


def summarize(outcomes: list[Outcome], settings: Settings, sample_path: Path) -> dict[str, Any]:
    """Counts for ``reports/summary.json``: the pipeline's own decisions, not verified matches."""
    cfg = settings.scoring
    strata = [*STRATA, *sorted({o.stratum for o in outcomes} - set(STRATA))]
    by_stratum = {
        s: {d: sum(o.stratum == s and o.decision == d for o in outcomes) for d in DECISIONS}
        for s in strata
    }
    chosen = [o.chosen for o in outcomes if o.chosen is not None]
    scored = [s for o in outcomes for s in o.ranked]
    rejected = [s for s in scored if s.status == "rejected"]
    attempts = [a for o in outcomes for a in o.attempts]
    final = [o.image for o in outcomes if o.image is not None]
    scoring_cfg = {k: v for k, v in asdict(cfg).items() if not k.endswith("_domains")}
    return {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "sample_file": _relative(sample_path, settings.paths.root),
        "products": len(outcomes),
        "decisions": {d: sum(o.decision == d for o in outcomes) for d in DECISIONS},
        "decisions_by_stratum": by_stratum,
        "primary_reasons": _by_decision([(o.decision, o.reason) for o in outcomes]),
        "reason_codes": _by_decision(
            [(o.decision, code) for o in outcomes for code in dict.fromkeys(o.reasons)]
        ),
        "chosen": {
            "source": _counts(Counter(s.candidate.source for s in chosen)),
            "tier": _counts(Counter(s.tier for s in chosen)),
        },
        "candidates": {
            "total": len(scored),
            "strong": sum(s.status == "strong" for s in scored),
            "plausible": sum(s.status == "plausible" for s in scored),
            "rejected": len(rejected),
            "rejection_reasons": _counts(
                Counter(r for s in rejected for r in s.reasons if r in REJECTION_CODES)
            ),
        },
        "images": {
            "saved": len(final),
            "saved_matched": sum(o.image is not None and o.decision == "matched" for o in outcomes),
            "saved_uncertain": sum(
                o.image is not None and o.decision == "uncertain" for o in outcomes
            ),
            "reused": sum(i.cached for i in final),
            "first_choice": sum(len(o.attempts) == 1 and o.image is not None for o in outcomes),
            "second_choice": sum(len(o.attempts) == 2 and o.image is not None for o in outcomes),
            "products_failed": sum(o.reason == "image_failed" for o in outcomes),
            "download_failures": _counts(Counter(a.reason for a in attempts if not a.ok)),
        },
        "thresholds": {
            "scoring": scoring_cfg,
            "domain_lists": {n: len(getattr(cfg, f"{n}_domains")) for n in LIST_NAMES},
            "images": asdict(settings.images),
        },
    }


def _write_outputs(outcomes: list[Outcome], settings: Settings) -> None:
    paths = settings.paths
    paths.out.mkdir(parents=True, exist_ok=True)
    with paths.results_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=RESULT_COLUMNS, restval="")
        writer.writeheader()
        writer.writerows(_result_row(o, paths.root) for o in outcomes)
    with paths.score_log.open("w", encoding="utf-8") as fh:
        for outcome in outcomes:
            fh.write(json.dumps(_log_entry(outcome, settings), ensure_ascii=False) + "\n")


def run(
    settings: Settings,
    sample_path: Path,
    *,
    limit: int | None = None,
    echo: Callable[[str], None] = print,
) -> ScoreRun:
    products = load_products(sample_path)
    todo = products if limit is None else products[:limit]
    with HttpCache(settings.paths.cache_db) as cache, StatusTable(settings.paths.cache_db) as t:
        outcomes = asyncio.run(_score_all(settings, cache, todo, t.rows()))
    for outcome in outcomes:
        image = outcome.image
        for folder in (settings.paths.images, settings.paths.uncertain_images):
            stale = folder / f"{outcome.product.code}.webp"  # an earlier run's picture
            if image is None or image.path != stale:
                stale.unlink(missing_ok=True)
        detail = f", image {'reused' if image.cached else 'saved'}" if image else ""
        echo(f"{outcome.product.code}  {outcome.decision}: {outcome.reason}{detail}")
    _write_outputs(outcomes, settings)
    wrote_summary = limit is None
    if wrote_summary:
        summary = summarize(outcomes, settings, sample_path)
        settings.paths.reports.mkdir(parents=True, exist_ok=True)
        (settings.paths.reports / "summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    reasons = {d: Counter(o.reason for o in outcomes if o.decision == d) for d in DECISIONS}
    return ScoreRun(
        products=len(outcomes),
        decisions=Counter(o.decision for o in outcomes),
        images_saved=sum(o.image is not None for o in outcomes),
        images_failed=sum(o.reason == "image_failed" for o in outcomes),
        wrote_summary=wrote_summary,
        primary_reasons=reasons,
    )
