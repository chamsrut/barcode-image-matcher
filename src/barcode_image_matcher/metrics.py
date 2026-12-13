"""``bim metrics``: precision, coverage and cost from the hand labels (reports/metrics.json).

Labels 2, 3 and 4 (wrong product, wrong size or variant, bad image) all count as errors. Skipped
and unlabelled products, and labels made on an image that has since changed (stale), are left out
of every rate and counted instead. Nothing here creates or guesses a label.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from math import sqrt
from pathlib import Path
from typing import Any

from barcode_image_matcher.config import Settings
from barcode_image_matcher.labeling import LABELS, LABELS_HEADER, SKIP

Z95 = 1.959964
CORRECT = "1"
_DECISIONS = ("matched", "uncertain")
_ERROR_TYPES = ("wrong_product", "wrong_size_or_variant", "bad_image")
_RESULT_COLUMNS = ("code", "stratum", "decision", "reason", "path", "image_file", "score")

# Minimum chosen scores for the precision/coverage table. An analysis setting only: it changes no
# decision, so it lives here and not in config.py.
SCORE_THRESHOLDS = (60.0, 80.0, 100.0, 120.0)


def wilson(correct: int, n: int) -> tuple[float, float] | None:
    """95% Wilson score interval for ``correct`` of ``n``, or None when n is 0."""
    if n == 0:
        return None
    p = correct / n
    z2 = Z95**2
    centre = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = Z95 * sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


def rate(correct: int, n: int) -> dict[str, Any]:
    """A rate object: counts, the rate and its Wilson interval (both null when n is 0)."""
    interval = wilson(correct, n)
    return {
        "n": n,
        "correct": correct,
        "rate": round(correct / n, 4) if n else None,
        "ci95": list(interval) if interval else None,
    }


def load_labels(path: Path) -> dict[str, tuple[str, str]]:
    """Read labels.csv as ``{code: (label, image_sha256)}``; raise ValueError on bad content."""
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header is None or tuple(header) != LABELS_HEADER:
            raise ValueError(f"{path.name}: header must be {','.join(LABELS_HEADER)}, got {header}")
        labels: dict[str, tuple[str, str]] = {}
        for line, row in enumerate(reader, start=2):
            if len(row) != len(LABELS_HEADER):
                raise ValueError(f"{path.name} line {line}: expected 3 fields, got {len(row)}")
            code, label, digest = (field.strip() for field in row)
            if label not in LABELS and label != SKIP:
                raise ValueError(f"{path.name} line {line}: unknown label {label!r} for {code}")
            if code in labels:
                raise ValueError(f"{path.name} line {line}: duplicate code {code}")
            labels[code] = (label, digest)
    return labels


def _image_sha256(root: Path, relative: str) -> str | None:
    path = root / relative if relative else None
    return hashlib.sha256(path.read_bytes()).hexdigest() if path and path.is_file() else None


def read_results(path: Path) -> list[dict[str, str]]:
    """Read results.csv with every column as a string (barcodes keep their leading zeros).

    Raises ValueError naming the columns this module needs that the file lacks.
    """
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in _RESULT_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path.name}: missing columns {', '.join(missing)}")
        return list(reader)


def _coverage(rows: list[dict[str, str]]) -> dict[str, Any]:
    matched = sum(r["decision"] == "matched" for r in rows)
    return {
        "matched": matched,
        "searchable": len(rows),
        "rate": round(matched / len(rows), 4) if rows else None,
    }


def _is_hard(row: dict[str, str]) -> bool:
    return row["stratum"].startswith("hard")


def compute(
    rows: list[dict[str, str]],
    labels: dict[str, tuple[str, str]],
    image_sha256: dict[str, str | None],
    retrieval: dict[str, Any],
    price_per_1k: float,
) -> dict[str, Any]:
    """Metrics from parsed inputs (no I/O): everything in metrics.json except the bookkeeping.

    ``image_sha256`` maps each code to the sha256 of its current image file (None if missing);
    a label whose digest differs is stale and not used.
    ``ValueError`` if a label's code is not a matched or uncertain product.
    """
    by_code = {r["code"]: r for r in rows}
    to_label = {c for c, r in by_code.items() if r["decision"] in _DECISIONS}
    for code in labels:
        if code not in to_label:
            raise ValueError(f"label for {code}: not a matched or uncertain product in results.csv")

    used: dict[str, str] = {}
    skipped = stale = 0
    for code, (label, digest) in labels.items():
        if label == SKIP:
            skipped += 1
        elif digest != image_sha256.get(code):
            stale += 1
        else:
            used[code] = LABELS[label]

    def rate_of(selected: list[dict[str, str]]) -> dict[str, Any]:
        done = [used[r["code"]] for r in selected if r["code"] in used]
        return rate(done.count("correct"), len(done))

    matched = [r for r in rows if r["decision"] == "matched"]
    thresholds = [
        _at_least(t, [r for r in matched if float(r["score"]) >= t], len(rows), rate_of)
        for t in SCORE_THRESHOLDS
    ]
    uncertain = [r for r in rows if r["decision"] == "uncertain"]
    matched_labels = Counter(used[r["code"]] for r in matched if r["code"] in used)
    reasons = sorted({r["reason"] for r in uncertain})
    calls = retrieval["serper_queries"]["barcode"] + retrieval["serper_queries"]["text"]
    searched = retrieval["products"]
    return {
        "labels": {
            "to_label": len(to_label),
            "labelled": len(used),
            "skipped": skipped,
            "unlabelled": len(to_label) - len(labels),
            "stale": stale,
            "by_label": {name: list(used.values()).count(name) for name in LABELS.values()},
        },
        "precision": {
            "matched": rate_of(matched),
            "by_evidence": {
                evidence: rate_of([r for r in matched if r["path"] == evidence])
                for evidence in ("barcode", "brand_size_variant")
            },
            "by_stratum": {
                "random": rate_of([r for r in matched if r["stratum"] == "random"]),
                "hard": rate_of([r for r in matched if _is_hard(r)]),
            },
        },
        "score_thresholds": thresholds,
        "errors_on_matched": {kind: matched_labels[kind] for kind in _ERROR_TYPES},
        "uncertain": {
            "correct": rate_of(uncertain),
            "by_reason": {
                reason: rate_of([r for r in uncertain if r["reason"] == reason])
                for reason in reasons
            },
        },
        "coverage": {
            "all": _coverage(rows),
            "random": _coverage([r for r in rows if r["stratum"] == "random"]),
            "hard": _coverage([r for r in rows if _is_hard(r)]),
        },
        "cost": {
            "serper_calls": calls,
            "products_searched": searched,
            "matched": len(matched),
            "calls_per_matched": round(calls / len(matched), 2) if matched else None,
            "price_per_1k_calls": price_per_1k,
            "cost_per_1000_products": round(calls / searched * price_per_1k, 2)
            if searched
            else None,
        },
    }


def _at_least(
    threshold: float, kept: list[dict[str, str]], searchable: int, rate_of: Any
) -> dict[str, Any]:
    """One score_thresholds entry: matched products scoring at least ``threshold``."""
    return {
        "min_score": threshold,
        "matched": len(kept),
        "coverage": round(len(kept) / searchable, 4) if searchable else None,
        "precision": rate_of(kept),
    }


def _evaluated_version(path: Path) -> dict[str, str] | None:
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"commit": data["commit"], "frozen_at": data["frozen_at"]}


def run(settings: Settings, labels_path: Path | None = None) -> dict[str, Any]:
    """Compute the metrics from results.csv, labels.csv and retrieval.json; write metrics.json."""
    paths = settings.paths
    labels_path = labels_path or paths.out / "labels.csv"
    results_path = paths.results_csv
    retrieval_path = paths.reports / "retrieval.json"
    rows = read_results(results_path)
    labels = load_labels(labels_path)
    shas = {r["code"]: _image_sha256(paths.root, r["image_file"]) for r in rows}
    retrieval = json.loads(retrieval_path.read_text(encoding="utf-8"))
    metrics = {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "evaluated_version": _evaluated_version(paths.reports / "evaluated_version.json"),
        "inputs": {
            "results": results_path.relative_to(paths.root).as_posix(),
            "labels": relative(labels_path, paths.root),
            "retrieval": retrieval_path.relative_to(paths.root).as_posix(),
        },
        **compute(rows, labels, shas, retrieval, settings.serper_price_per_1k),
    }
    paths.reports.mkdir(parents=True, exist_ok=True)
    (paths.reports / "metrics.json").write_text(
        json.dumps(metrics, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return metrics


def relative(path: Path, root: Path) -> str:
    """Project-relative POSIX path, or just the file name for a path outside the project."""
    resolved = path.resolve()
    return resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else path.name
