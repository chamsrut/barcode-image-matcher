"""``bim profile``: load the registered price lists, normalize, dedupe, classify, parse sizes.

Writes ``data/interim/products.parquet`` (one row per normalized barcode),
``data/interim/rejected_rows.parquet`` (rows that can't be used, with a reason) and
``reports/profile.json`` (counts only). Every data row is accounted for: superseded by a newer
list for the same store, not a current-list row, unusable barcode, or part of a product.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from barcode_image_matcher.gtin import classify_gtin, explain_gtin
from barcode_image_matcher.pricelists import ParsedFile, read_price_list
from barcode_image_matcher.sizes import PackSize, parse_size
from barcode_image_matcher.sources.manual import KNOWN_CHAINS

SEARCHABLE_KINDS = ("serbian", "other")
MAX_SERPER_CALLS_PER_PRODUCT = 2  # image search by barcode, then by brand + name + size
CROSS_CHECK_TOLERANCE = 0.02

# Reference unit of the unit price -> (dimension of the parsed size, bases to try).
# A basis is (multiplier from "price / unit price" to grams/ml/pieces, label).
_PER_KG_L = (1000.0, "per kg/l")
_PER_100 = (100.0, "per 100 g/ml")
_REFERENCE_UNITS: dict[str, tuple[str, tuple[tuple[float, str], ...]]] = {
    "kg": ("g", (_PER_KG_L,)),
    "g": ("g", (_PER_KG_L, _PER_100)),  # Lidl prices some small items per 100 g
    "l": ("ml", (_PER_KG_L,)),
    "ml": ("ml", (_PER_KG_L, _PER_100)),
    "kom": ("pcs", ((1.0, "per piece"),)),
    "rln": ("pcs", ((1.0, "per piece"),)),
}


def _ranked(counts: Counter) -> dict[str, int]:
    """Counts as a dict, largest first and ties by name, so reruns write identical JSON."""
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def cross_check(
    size: PackSize | None, ref_unit: str | None, implied: float | None, from_pack_qty: bool
) -> tuple[str, str]:
    """Compare the parsed size with the size implied by the price list.

    ``implied`` is the pack quantity in the reference unit: the chain's own quantity column if
    it has one (Maxi), otherwise regular price / unit price. Returns (status, detail) where
    status is agree | disagree | not_checkable and detail is the basis used or the reason.
    """
    if size is None:
        return "not_checkable", "no size in name"
    if ref_unit not in _REFERENCE_UNITS:
        return "not_checkable", "unsupported reference unit"
    if implied is None or implied != implied or implied <= 0:  # None, NaN or nonsense
        return "not_checkable", "no unit price"
    dimension, bases = _REFERENCE_UNITS[ref_unit]
    if size.unit != dimension:
        return "not_checkable", "unit mismatch"
    if dimension == "pcs" and abs(implied - 1) < 1e-9 and size.total > 1:
        # One sales unit ("1 kom") says nothing about the number of pieces inside the pack.
        return "not_checkable", "priced per pack"
    # Maxi rounds its quantity to 0.001 of the reference unit (1 g or 1 ml).
    rounding = 0.5 * bases[0][0] / 1000 if from_pack_qty else 0.0
    if from_pack_qty:
        bases = ((bases[0][0], "pack quantity"),)
    for factor, label in bases:
        expected = implied * factor
        allowed = max(CROSS_CHECK_TOLERANCE * max(size.total, expected), rounding)
        if abs(size.total - expected) <= allowed:
            return "agree", label
    return "disagree", bases[0][1]


@dataclass
class ProfileResult:
    products: pl.DataFrame
    rejected: pl.DataFrame
    profile: dict[str, Any]


def input_files(sources: dict[str, Any], root: Path) -> list[tuple[str, Path]]:
    """(chain, path) for every file registered in ``reports/sources.json``."""
    files: list[tuple[str, Path]] = []
    for entry in sources.get("manual", {}).get("files", []):
        files.append((entry["chain"], root / entry["file"]))
    for entry in sources.get("datagov", {}).get("files", []):
        if entry.get("sha256"):
            files.append((entry["retailer"], root / entry["local_file"]))
    return files


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def build(parsed: list[ParsedFile], price_per_1k: float) -> ProfileResult:
    rows = pl.concat([p.rows for p in parsed], how="vertical")
    ragged = pl.concat([p.rejected for p in parsed], how="vertical")
    data_rows = rows.height

    # 1. Keep the newest price list per (chain, store).
    rows = rows.with_columns(_latest=pl.col("list_date").max().over("chain", "store_id"))
    superseded = pl.col("list_date").is_not_null() & (pl.col("list_date") < pl.col("_latest"))
    n_superseded = rows.filter(superseded).height
    rows = rows.filter(~superseded).drop("_latest")

    # 2. Keep current-list rows (files without a list-type column count as current).
    list_types = dict(rows.group_by("list_type").len().iter_rows())
    current = rows.filter(pl.col("list_type").is_in(["current", "not_stated"]))

    # 3. Normalize barcodes once per distinct raw value.
    current = current.with_columns(pl.col("barcode_raw").fill_null(""))
    raws = current["barcode_raw"].unique().to_list()
    explained = [explain_gtin(r) for r in raws]
    barcode_map = pl.DataFrame(
        {
            "barcode_raw": raws,
            "code": [c for c, _ in explained],
            "barcode_notes": [n for _, n in explained],
        },
        schema={"barcode_raw": pl.Utf8, "code": pl.Utf8, "barcode_notes": pl.List(pl.Utf8)},
    )
    current = current.join(barcode_map, on="barcode_raw", how="left")
    unusable = current.filter(pl.col("code").is_null())
    usable = current.filter(pl.col("code").is_not_null())

    rejected = pl.concat(
        [
            ragged,
            unusable.select(
                "chain",
                "source_file",
                "line_no",
                reason=pl.lit("barcode: ") + pl.col("barcode_notes").list.last(),
                raw=pl.col("barcode_raw") + pl.lit(" | ") + pl.col("name").fill_null(""),
            ),
        ],
        how="vertical",
    )

    # 4. One row per product, with every name and brand variant (most frequent first).
    def variants(column: str) -> pl.DataFrame:
        return (
            usable.filter(pl.col(column).is_not_null())
            .group_by("code", column)
            .len()
            .sort(["code", "len", column], descending=[False, True, False])
            .group_by("code", maintain_order=True)
            .agg(pl.col(column).alias(f"{column}s"))
        )

    products = (
        usable.group_by("code")
        .agg(
            n_rows=pl.len(),
            chains=pl.col("chain").unique().sort(),
            n_stores=pl.struct("chain", "store_id").n_unique(),
            units=pl.col("unit").drop_nulls().unique().sort(),
            pack_qtys=pl.col("pack_qty").drop_nulls().unique().sort(),
            price_median=pl.col("regular_price").median(),
            barcode_notes=pl.col("barcode_notes")
            .list.explode(keep_nulls=False, empty_as_null=False)
            .unique()
            .sort(),
        )
        .join(variants("name"), on="code", how="left")
        .join(variants("brand"), on="code", how="left")
        .with_columns(pl.col("brands").fill_null([]), pl.col("names").fill_null([]))
        .sort("code")
    )

    # 5. Implied pack quantity per (product, chain) for the price cross-check.
    implied = (
        usable.with_columns(
            implied=pl.when(pl.col("pack_qty").is_not_null())
            .then(pl.col("pack_qty"))
            .when(pl.col("unit_price") > 0)
            .then(pl.col("regular_price") / pl.col("unit_price"))
            .otherwise(None),
            from_qty=pl.col("pack_qty").is_not_null(),
        )
        .group_by("code", "chain")
        .agg(
            implied=pl.col("implied").median(),
            from_qty=pl.col("from_qty").any(),
            # The most frequent value; a tie goes to the first in sort order, so reruns agree.
            ref_unit=pl.col("unit_price_unit").drop_nulls().mode().sort().first(),
            name=pl.col("name").drop_nulls().mode().sort().first(),
        )
        .sort("code", "chain")  # a fixed chain order, so the detail chosen below never varies
    )
    by_code: dict[str, list[dict[str, Any]]] = {}
    for rec in implied.iter_rows(named=True):
        by_code.setdefault(rec["code"], []).append(rec)

    size_cache: dict[str, PackSize | None] = {}

    def size_of(name: str | None) -> PackSize | None:
        if not name:
            return None
        if name not in size_cache:
            size_cache[name] = parse_size(name)
        return size_cache[name]

    extra: dict[str, list[Any]] = {
        k: []
        for k in (
            "kind",
            "name",
            "size_count",
            "size_amount",
            "size_unit",
            "size_total",
            "size_conflict",
            "xcheck_status",
            "xcheck_detail",
            "xcheck_by_chain",
        )
    }
    basis_counter: Counter = Counter()
    for code, names in zip(products["code"].to_list(), products["names"].to_list(), strict=True):
        kind = classify_gtin(code)
        extra["kind"].append(kind)
        extra["name"].append(names[0] if names else None)
        parsed_sizes = [(n, size_of(n)) for n in names]
        found = [s for _, s in parsed_sizes if s is not None]
        size = found[0] if found else None
        extra["size_count"].append(size.count if size else None)
        extra["size_amount"].append(size.amount if size else None)
        extra["size_unit"].append(size.unit if size else None)
        extra["size_total"].append(size.total if size else None)
        extra["size_conflict"].append(len({(s.unit, round(s.total, 3)) for s in found}) > 1)

        checks = {}
        for rec in by_code.get(code, []):
            checks[rec["chain"]] = cross_check(
                size_of(rec["name"]), rec["ref_unit"], rec["implied"], rec["from_qty"]
            )
        statuses = [s for s, _ in checks.values()]
        if "disagree" in statuses:
            status = "disagree"
        elif "agree" in statuses:
            status = "agree"
        else:
            status = "not_checkable"
        detail = next((d for s, d in checks.values() if s == status), "")
        extra["xcheck_status"].append(status)
        extra["xcheck_detail"].append(detail)
        extra["xcheck_by_chain"].append(json.dumps({c: list(v) for c, v in sorted(checks.items())}))
        if kind in SEARCHABLE_KINDS:  # the profile reports on searchable products only
            basis_counter.update(d for s, d in checks.values() if s == "agree")

    products = products.with_columns(
        *(pl.Series(k, v, strict=False) for k, v in extra.items())
    ).select(
        "code",
        "kind",
        "name",
        "names",
        "brands",
        "chains",
        "n_stores",
        "n_rows",
        "units",
        "pack_qtys",
        "price_median",
        "size_count",
        "size_amount",
        "size_unit",
        "size_total",
        "size_conflict",
        "xcheck_status",
        "xcheck_detail",
        "xcheck_by_chain",
        "barcode_notes",
    )

    profile = _profile_dict(
        parsed=parsed,
        data_rows=data_rows,
        n_superseded=n_superseded,
        list_types=list_types,
        current=current,
        unusable=unusable,
        ragged=ragged,
        products=products,
        barcode_map=barcode_map,
        basis_counter=basis_counter,
        price_per_1k=price_per_1k,
    )
    return ProfileResult(products, rejected, profile)


def _profile_dict(
    *,
    parsed: list[ParsedFile],
    data_rows: int,
    n_superseded: int,
    list_types: dict[str, int],
    current: pl.DataFrame,
    unusable: pl.DataFrame,
    ragged: pl.DataFrame,
    products: pl.DataFrame,
    barcode_map: pl.DataFrame,
    basis_counter: Counter,
    price_per_1k: float,
) -> dict[str, Any]:
    n_current = current.height
    n_non_current = sum(n for t, n in list_types.items() if t not in ("current", "not_stated"))
    assert data_rows == n_superseded + n_non_current + n_current, "row accounting is off"

    # Coverage per chain.
    coverage = []
    for chain in sorted({p.report.chain for p in parsed}):
        reports = [p.report for p in parsed if p.report.chain == chain]
        rows = current.filter(pl.col("chain") == chain)
        info = KNOWN_CHAINS.get(chain)
        stores = sorted(rows["store_id"].drop_nulls().unique().to_list())
        dates = sorted(d.isoformat() for d in rows["list_date"].drop_nulls().unique().to_list())
        coverage.append(
            {
                "chain": chain,
                "chain_name": info.name if info else chain,
                "source_page": info.source_page if info else None,
                "files": len(reports),
                "stores": len(stores),
                "store_names": [
                    next((r.stores[s] for r in reports if s in r.stores), s) for s in stores
                ]
                if len(stores) <= 10
                else None,
                "price_list_dates": dates,
                "current_rows": rows.height,
                "unique_codes": rows.filter(pl.col("code").is_not_null())["code"].n_unique(),
            }
        )

    # Barcode notes: per distinct raw value, and unusable rows by reason.
    note_values: Counter = Counter()
    for notes in barcode_map["barcode_notes"].to_list():
        note_values.update(notes or ["ok"])
    unusable_reasons = Counter(n[-1] for n in unusable["barcode_notes"].to_list())

    kinds = Counter(products["kind"].to_list())
    searchable = products.filter(pl.col("kind").is_in(SEARCHABLE_KINDS))
    n_search = searchable.height
    parsed_sizes = searchable.filter(pl.col("size_unit").is_not_null())
    xcheck = Counter(searchable["xcheck_status"].to_list())
    xreasons = Counter(
        searchable.filter(pl.col("xcheck_status") == "not_checkable")["xcheck_detail"].to_list()
    )
    checkable = xcheck["agree"] + xcheck["disagree"]
    max_calls = MAX_SERPER_CALLS_PER_PRODUCT * n_search

    format_counts: Counter = Counter()
    for p in parsed:
        for key in (
            "store_banner_rows",
            "empty_rows",
            "ragged_rows",
            "brand_placeholder",
            "brand_empty",
            "fields_with_stray_whitespace",
            "fields_unicode_normalized",
            "barcode_leading_apostrophe",
        ):
            format_counts[key] += p.report.counts[key]

    return {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "scope": "Price lists downloaded by hand from the chains' own websites (data.gov.rs "
        "refused the author's network). A sample of chains and stores, not the national dataset.",
        "coverage": coverage,
        "files": [
            {
                "file": p.report.path,
                "chain": p.report.chain,
                "encoding": p.report.encoding,
                "missing_standard_columns": p.report.missing_columns,
            }
            for p in parsed
        ],
        "rows": {
            "data_rows": data_rows,
            "superseded_by_newer_list": n_superseded,
            "by_list_type": dict(sorted(list_types.items())),
            "current_rows": n_current,
            "current_rows_unusable_barcode": unusable.height,
            "current_rows_in_products": n_current - unusable.height,
            "ragged_rows_rejected": ragged.height,
            "format_deviations": dict(sorted(format_counts.items())),
        },
        "barcodes": {
            "distinct_raw_values": barcode_map.height,
            "normalization_notes_by_distinct_value": _ranked(note_values),
            "unusable_rows_by_reason": _ranked(unusable_reasons),
        },
        "products": {
            "unique_codes": products.height,
            "by_kind": {k: kinds.get(k, 0) for k in ("other", "serbian", "in_store", "invalid")},
            "searchable": n_search,
            "in_more_than_one_chain": products.filter(pl.col("chains").list.len() > 1).height,
            "without_brand": products.filter(pl.col("brands").list.len() == 0).height,
        },
        "sizes": {
            "scope": "searchable products (serbian + other)",
            "parsed": parsed_sizes.height,
            "parse_rate": _rate(parsed_sizes.height, n_search),
            "by_unit": _ranked(Counter(parsed_sizes["size_unit"].to_list())),
            "multipacks": parsed_sizes.filter(pl.col("size_count") > 1).height,
            "name_variants_disagree": searchable.filter(pl.col("size_conflict")).height,
        },
        "price_cross_check": {
            "scope": "searchable products; a product disagrees if any chain's list disagrees",
            "tolerance": CROSS_CHECK_TOLERANCE,
            "agree": xcheck["agree"],
            "disagree": xcheck["disagree"],
            "not_checkable": xcheck["not_checkable"],
            "agreement_rate_of_checkable": _rate(xcheck["agree"], checkable),
            "not_checkable_reasons": _ranked(xreasons),
            "agreeing_basis_by_chain_check": _ranked(basis_counter),
        },
        "serper_estimate": {
            "searchable_products": n_search,
            "max_calls_per_product": MAX_SERPER_CALLS_PER_PRODUCT,
            "max_calls": max_calls,
            "price_per_1k_usd": price_per_1k,
            "max_cost_usd": round(max_calls / 1000 * price_per_1k, 4),
            "note": "Upper bound: every searchable product needs both searches. Open Food Facts "
            "hits and early stops lower it.",
        },
    }


def run(settings) -> ProfileResult:
    from barcode_image_matcher.sources import read_sources

    paths = settings.paths
    sources = read_sources(paths.sources_json)
    files = input_files(sources, paths.root)
    missing = [str(p) for _, p in files if not p.exists()]
    if missing:
        raise FileNotFoundError("Registered files not found: " + ", ".join(missing))
    if not files:
        raise FileNotFoundError("No registered price lists; run `bim fetch` first.")
    parsed = [
        read_price_list(path, chain, display_path=path.relative_to(paths.root).as_posix())
        for chain, path in files
    ]
    result = build(parsed, price_per_1k=settings.serper_price_per_1k)
    paths.interim.mkdir(parents=True, exist_ok=True)
    result.products.write_parquet(paths.interim / "products.parquet")
    result.rejected.write_parquet(paths.interim / "rejected_rows.parquet")
    paths.reports.mkdir(parents=True, exist_ok=True)
    (paths.reports / "profile.json").write_text(
        json.dumps(result.profile, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return result
