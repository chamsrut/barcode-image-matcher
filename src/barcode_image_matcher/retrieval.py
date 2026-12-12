"""``bim retrieve``: collect image candidates for each sampled product, cheapest source first.

Per product: Open Food Facts by barcode (free), then Serper images by barcode, then Serper
images by brand + name + size (``gl=rs``). The search stops at the first source with a
candidate that clearly matches (``scoring.is_clear_match``: same brand and pack size), so
products without a brand or a parsed size always go through all three.

Resumable: every response is cached, and a status table in the cache database records each
finished product. A rerun skips finished products and replays the finished steps of unfinished
ones from the cache, so stopping a run and starting it again only re-pays for requests that
were in flight. Products whose source kept failing are marked failed and tried again next time.

A run stops early, and says where, when the Serper call cap is reached, the key is missing or
refused, or Serper keeps failing. ``plan_run`` (``--dry-run``) reads only the cache. A real
run writes counts to ``reports/retrieval.json``; the candidates stay in the cache.
"""

from __future__ import annotations

import asyncio
import csv
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from barcode_image_matcher.cache import HttpCache
from barcode_image_matcher.config import USER_AGENT, Settings
from barcode_image_matcher.pricelists import header_key, strip_internal_codes
from barcode_image_matcher.scoring import is_clear_match, without_site_name
from barcode_image_matcher.sizes import PackSize, format_amount, parse_size
from barcode_image_matcher.sources import Candidate, off, serper

SERPER_STEPS = ("serper_barcode", "serper_text")
STOP_POINTS = ("off", *SERPER_STEPS)
N_EXAMPLES = 5

_SCHEMA = """
CREATE TABLE IF NOT EXISTS retrieval (
    code           TEXT PRIMARY KEY,
    status         TEXT NOT NULL,     -- done | failed
    stopped_at     TEXT,              -- off | serper_barcode | serper_text
    clear_match    INTEGER NOT NULL,
    serper_queries INTEGER NOT NULL,
    steps          TEXT NOT NULL,     -- JSON: source, query, candidates, clear ranks
    error          TEXT,
    updated_at     TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Product:
    code: str
    name: str
    brands: tuple[str, ...]
    size: PackSize | None


def load_sample(path: Path) -> list[Product]:
    """Products of a sample CSV (``bim sample``): code, name, brands (``" | "``-joined), size."""
    with path.open(encoding="utf-8", newline="") as fh:
        return [
            Product(
                code=row["code"],
                name=row["name"],
                brands=tuple(b for b in row["brands"].split(" | ") if b),
                size=parse_size(row["size"]) if row["size"] else None,
            )
            for row in csv.DictReader(fh)
        ]


def _size_text(size: PackSize) -> str:
    amount, unit = size.amount, size.unit
    if unit in ("g", "ml") and amount >= 1000:
        amount, unit = amount / 1000, {"g": "kg", "ml": "l"}[unit]
    text = f"{format_amount(amount)}{'kom' if unit == 'pcs' else unit}"
    return f"{size.count}x{text}" if size.count > 1 else text


_BRACKETS = re.compile(r"\([^()]*\)")
_LOOSE_SLASH = re.compile(r"/(?=\s|$)")


def text_query(product: Product) -> str:
    """Brand + name + size. The name loses Lidl's internal codes, notes in brackets (drained
    weight, quality tier) and a repeated final size; the brand goes in front when the name lacks
    it (unless it is one of Maxi's bracketed labels); the size is added when the name has none."""
    text = _LOOSE_SLASH.sub(" ", _BRACKETS.sub(" ", strip_internal_codes(product.name)))
    words = text.split()
    if len(words) > 1 and words[-1].lower() in map(str.lower, words[:-1]) and parse_size(words[-1]):
        words.pop()
    text = " ".join(words)
    brand = product.brands[0] if product.brands else ""
    key = header_key(brand)
    if key and "(" not in brand and not re.search(rf"\b{re.escape(key)}\b", header_key(text)):
        text = f"{brand} {text}"
    if product.size is not None and parse_size(text) is None:
        text = f"{text} {_size_text(product.size)}"
    return text


def _serper_steps(product: Product) -> list[tuple[str, str]]:
    return [("serper_barcode", product.code), ("serper_text", text_query(product))]


def _clear(product: Product, candidates: list[Candidate]) -> list[int]:
    return [
        c.rank
        for c in candidates
        if is_clear_match(product.brands, product.size, without_site_name(c.title, c.domain))
    ]


class StatusTable:
    """One row per searched product, in the cache database next to the responses."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> StatusTable:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def rows(self) -> dict[str, dict[str, Any]]:
        query = (
            "SELECT code, status, stopped_at, clear_match, serper_queries, steps, error "
            "FROM retrieval"
        )
        return {
            code: {
                "status": status,
                "stopped_at": stopped_at,
                "clear_match": bool(clear),
                "serper_queries": queries,
                "steps": json.loads(steps),
                "error": error,
            }
            for code, status, stopped_at, clear, queries, steps, error in self._db.execute(query)
        }

    def save(
        self, code: str, status: str, outcome: Outcome | None = None, error: str | None = None
    ) -> None:
        steps = outcome.steps if outcome else []
        self._db.execute(
            "INSERT OR REPLACE INTO retrieval VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                code,
                status,
                outcome.stopped_at if outcome else None,
                int(bool(outcome and outcome.clear_match)),
                sum(s["source"] in SERPER_STEPS for s in steps),
                json.dumps(steps, ensure_ascii=False),
                error,
                datetime.now(UTC).isoformat(),
            ),
        )
        self._db.commit()


def select(
    products: list[Product], rows: dict[str, dict[str, Any]], limit: int | None, redo: bool
) -> list[Product]:
    """Products to search, in sample order: the unfinished ones (all with ``redo``), at most
    ``limit``."""
    todo = [p for p in products if redo or rows.get(p.code, {}).get("status") != "done"]
    return todo if limit is None else todo[:limit]


@dataclass
class Outcome:
    stopped_at: str
    clear_match: bool
    steps: list[dict[str, Any]]


class SourceFailed(RuntimeError):
    """A source kept failing (after retries) for one product."""

    def __init__(self, source: str, exc: httpx.HTTPError):
        if isinstance(exc, httpx.HTTPStatusError):
            detail = f"HTTP {exc.response.status_code}"
        else:
            detail = type(exc).__name__
        super().__init__(f"{source}: {detail}")
        self.source = source


async def retrieve_one(
    product: Product, off_client: off.OffClient, serper_client: serper.SerperClient
) -> Outcome:
    try:
        response = await off_client.product(product.code)
    except httpx.HTTPError as exc:
        raise SourceFailed("Open Food Facts", exc) from exc
    candidates = off.candidates(product.code, response)
    step = {"source": "off", "query": product.code, "found": off.found(response)}
    steps = [{**step, "candidates": len(candidates), "clear": _clear(product, candidates)}]
    if steps[-1]["clear"]:
        return Outcome("off", True, steps)
    for source, query in _serper_steps(product):
        try:
            response = await serper_client.images(query)
        except httpx.HTTPError as exc:
            raise SourceFailed("Serper", exc) from exc
        candidates = serper.candidates(source, response)
        steps.append(
            {
                "source": source,
                "query": query,
                "candidates": len(candidates),
                "clear": _clear(product, candidates),
            }
        )
        if steps[-1]["clear"]:
            return Outcome(source, True, steps)
    return Outcome("serper_text", False, steps)


@dataclass
class Plan:
    products: int
    done: int
    todo: int
    off_requests: int
    serper_barcode_calls: int
    serper_text_calls: int
    serper_cached: int
    settled_by_cache: int
    fits_under_cap: int
    max_calls: int
    price_per_1k: float
    examples: list[tuple[str, str]]

    @property
    def serper_calls(self) -> int:
        return self.serper_barcode_calls + self.serper_text_calls

    @property
    def cost(self) -> float:
        return self.serper_calls * self.price_per_1k / 1000


def _plan_product(cache: HttpCache, product: Product) -> tuple[bool, Counter, int, bool]:
    """(Open Food Facts request needed, Serper calls by step in the worst case, Serper answers
    reused from the cache, search already settled by a cached clear match)."""
    response = off.lookup(cache, product.code)
    if response is not None and _clear(product, off.candidates(product.code, response)):
        return False, Counter(), 0, True
    calls: Counter = Counter()
    cached = 0
    for source, query in _serper_steps(product):
        answer = serper.lookup(cache, query)
        if answer is None:
            calls[source] += 1  # worst case: this call finds no clear match
            continue
        cached += 1
        if _clear(product, serper.candidates(source, answer)):
            return response is None, calls, cached, True
    return response is None, calls, cached, False


def plan_run(
    settings: Settings, sample_path: Path, *, limit: int | None = None, redo: bool = False
) -> Plan:
    """What a run would do, read from the status table and the cache only."""
    products = load_sample(sample_path)
    with HttpCache(settings.paths.cache_db) as cache, StatusTable(settings.paths.cache_db) as t:
        rows = t.rows()
        todo = select(products, rows, limit, redo)
        calls: Counter = Counter()
        off_requests = cached = settled = fits = spent = 0
        for product in todo:
            off_needed, needed, used, done_by_cache = _plan_product(cache, product)
            off_requests += off_needed
            calls += needed
            cached += used
            settled += done_by_cache
            spent += sum(needed.values())
            fits += spent <= settings.serper_max_calls
    return Plan(
        products=len(products),
        done=sum(rows.get(p.code, {}).get("status") == "done" for p in products),
        todo=len(todo),
        off_requests=off_requests,
        serper_barcode_calls=calls["serper_barcode"],
        serper_text_calls=calls["serper_text"],
        serper_cached=cached,
        settled_by_cache=settled,
        fits_under_cap=fits,
        max_calls=settings.serper_max_calls,
        price_per_1k=settings.serper_price_per_1k,
        examples=[(p.code, text_query(p)) for p in todo[:N_EXAMPLES]],
    )


@dataclass
class RunResult:
    todo: int = 0
    finished: int = 0
    failed: int = 0
    serper_calls: int = 0
    off_requests: int = 0
    cache_hits: int = 0
    stop_kind: str | None = None  # "cap" | "error"
    stop_reason: str | None = None
    stopped_at_code: str | None = None
    stopped_at_index: int | None = None


def _describe(outcome: Outcome) -> str:
    queries = sum(s["source"] in SERPER_STEPS for s in outcome.steps)
    match = "clear match" if outcome.clear_match else "no clear match"
    noun = "query" if queries == 1 else "queries"
    return f"{match}, stopped at {outcome.stopped_at}, {queries} Serper {noun}"


async def _search(
    todo: list[Product],
    cache: HttpCache,
    status: StatusTable,
    settings: Settings,
    echo: Callable[[str], None],
    retry_policy: Callable | None,
    off_interval: float,
) -> RunResult:
    result = RunResult(todo=len(todo))
    if todo and not settings.off_user_agent:
        echo(
            "OFF_USER_AGENT is not set: Open Food Facts gets the generic User-Agent, "
            "without a contact address (see .env.example)."
        )
    stop = asyncio.Event()
    slots = asyncio.Semaphore(max(1, settings.http_concurrency))
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=httpx.Timeout(30.0), follow_redirects=True
    ) as client:
        off_client = off.OffClient(
            client,
            cache,
            user_agent=settings.off_user_agent or USER_AGENT,
            min_interval=off_interval,
            retry_policy=retry_policy,
        )
        serper_client = serper.SerperClient(
            client,
            cache,
            api_key=settings.serper_api_key,
            max_calls=settings.serper_max_calls,
            retry_policy=retry_policy,
        )

        def halt(index: int, product: Product, kind: str, reason: str) -> None:
            if stop.is_set():
                return
            stop.set()
            serper_client.stop_spending()
            off_client.stop()
            result.stop_kind, result.stop_reason = kind, reason
            result.stopped_at_code, result.stopped_at_index = product.code, index

        async def work(index: int, product: Product) -> None:
            async with slots:
                if stop.is_set():
                    return
                prefix = f"{index:>4}/{len(todo)}  {product.code}"
                try:
                    outcome = await retrieve_one(product, off_client, serper_client)
                except off.Stopped:
                    return  # halted while this product waited for Open Food Facts
                except serper.CallCapReached as exc:
                    halt(index, product, "cap", str(exc))
                    return
                except serper.SerperRefused as exc:
                    echo(f"{prefix}  {exc}: {exc.detail}")
                    halt(index, product, "error", str(exc))
                    return
                except serper.MissingApiKey as exc:
                    halt(index, product, "error", str(exc))
                    return
                except SourceFailed as exc:
                    status.save(product.code, "failed", error=str(exc))
                    result.failed += 1
                    echo(f"{prefix}  failed: {exc}")
                    if exc.source == "Serper":
                        halt(index, product, "error", f"Serper kept failing ({exc})")
                    return
                status.save(product.code, "done", outcome)
                result.finished += 1
                echo(f"{prefix}  {_describe(outcome)}")

        await asyncio.gather(*(work(i, p) for i, p in enumerate(todo, 1)))
        result.serper_calls = serper_client.calls
        result.off_requests = off_client.http.network_calls
        result.cache_hits = off_client.http.cache_hits + serper_client.http.cache_hits
    return result


def _relative(path: Path, root: Path) -> str:
    path = path.resolve()
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name


def summarize(
    products: list[Product],
    rows: dict[str, dict[str, Any]],
    settings: Settings,
    sample_path: Path,
    result: RunResult,
) -> dict[str, Any]:
    """Counts for ``reports/retrieval.json``: every finished product so far, plus the last run."""
    searched = [rows[p.code] for p in products if p.code in rows]
    done = [r for r in searched if r["status"] == "done"]
    queries = Counter(s["source"] for r in done for s in r["steps"] if s["source"] in SERPER_STEPS)
    total = sum(queries.values())
    off_steps = [r["steps"][0] for r in done]
    price = settings.serper_price_per_1k
    return {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "sample_file": _relative(sample_path, settings.paths.root),
        "products": len(products),
        "status": {
            "done": len(done),
            "failed": len(searched) - len(done),
            "not_started": len(products) - len(searched),
        },
        "search_stopped_at": {s: sum(r["stopped_at"] == s for r in done) for s in STOP_POINTS},
        "clear_match": sum(r["clear_match"] for r in done),
        "no_candidates": sum(all(s["candidates"] == 0 for s in r["steps"]) for r in done),
        "open_food_facts": {
            "found": sum(s["found"] for s in off_steps),
            "with_image": sum(s["candidates"] > 0 for s in off_steps),
        },
        "serper_queries": {
            "barcode": queries["serper_barcode"],
            "text": queries["serper_text"],
            "per_finished_product": round(total / len(done), 2) if done else None,
        },
        "serper_cost": {"price_per_1k_calls": price, "estimated": round(total * price / 1000, 4)},
        "last_run": {
            "products_searched": result.finished + result.failed,
            "serper_calls": result.serper_calls,
            "off_requests": result.off_requests,
            "cache_hits": result.cache_hits,
            "serper_max_calls": settings.serper_max_calls,
            "stop_reason": result.stop_reason,
            "stopped_at_product": result.stopped_at_code,
        },
    }


def run(
    settings: Settings,
    sample_path: Path,
    *,
    limit: int | None = None,
    redo: bool = False,
    echo: Callable[[str], None] = print,
    retry_policy: Callable | None = None,
    off_interval: float = off.MIN_INTERVAL,
) -> RunResult:
    products = load_sample(sample_path)
    paths = settings.paths
    with HttpCache(paths.cache_db) as cache, StatusTable(paths.cache_db) as status:
        todo = select(products, status.rows(), limit, redo)
        result = asyncio.run(
            _search(todo, cache, status, settings, echo, retry_policy, off_interval)
        )
        report = summarize(products, status.rows(), settings, sample_path, result)
    paths.reports.mkdir(parents=True, exist_ok=True)
    (paths.reports / "retrieval.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return result
