"""``bim sample``: draw the evaluation sample from the profiled products.

The frame is every searchable product (valid barcode, not an in-store code) whose category is in
scope (``categories.IN_SCOPE``: groceries, drinks, household, paper, personal care, baby, pet).
Every product has a fixed place in a seeded order (sha256 of the seed and its barcode), and the
strata take products in that order:

- ``random``: the first products of the frame, a simple random sample of it, so its precision
  estimates the precision on the in-scope products of these price lists;
- hard cases, drawn from the products not already picked: ``hard_size_variant``, one product per
  brand + name that comes in two or more pack sizes (the search easily returns the sibling), and
  ``hard_multipack`` (``4x125g``, ``6x0,5l``), whose single-unit image is a near miss.

Because a product's place depends only on its own barcode, fixing a category rule later changes
only the rows that rule touches; the rest of the sample, and the labels made on it, stay valid.

Placeholder brands (``Brend``, ``RM NIJE DEFINISANA``) are already dropped by the reader, so a
product without a real brand can't be a size variant: the brand is half of the key.

Writes ``reports/sample.csv`` (rows in a second seeded order, so ``--limit`` runs take a mixed
prefix) and ``reports/sample.json`` (rules, pool sizes and counts).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import polars as pl

from barcode_image_matcher.categories import EXCLUDED, IN_SCOPE, classify
from barcode_image_matcher.config import Settings
from barcode_image_matcher.pricelists import header_key, strip_internal_codes
from barcode_image_matcher.profiling import SEARCHABLE_KINDS
from barcode_image_matcher.sizes import PackSize, remove_sizes

SEED = 20261212
N_RANDOM = 100
N_HARD = 50
COLUMNS = [
    "code",
    "stratum",
    "category",
    "category_cue",
    "size_variant",
    "multipack",
    "brand",
    "name",
    "size",
    "variant_sizes",
    "chains",
    "names",
    "brands",
]


@dataclass(frozen=True)
class VariantGroup:
    key: tuple[str, str]  # (brand, base name), both normalized
    sizes: tuple[str, ...]  # every size of the group, smallest first


@dataclass
class Sample:
    rows: pl.DataFrame
    meta: dict[str, Any]


def base_name(name: str, brands: list[str]) -> str:
    """The name without sizes, Lidl codes and brand words, normalized; other numbers stay."""
    text = header_key(remove_sizes(strip_internal_codes(name)))
    for brand in brands:
        key = header_key(brand)
        if key:
            text = re.sub(rf"\b{re.escape(key)}\b", " ", text)
    return " ".join(text.split())


def pack_size(record: dict[str, Any]) -> PackSize | None:
    if record["size_unit"] is None:
        return None
    return PackSize(record["size_count"], record["size_amount"], record["size_unit"])


def size_variants(records: list[dict[str, Any]]) -> dict[str, VariantGroup]:
    """Code -> group, for products whose brand + base name come in two or more pack sizes."""
    groups: dict[tuple[str, str], list[tuple[str, PackSize]]] = defaultdict(list)
    for r in records:
        size = pack_size(r)
        if not r["brands"] or size is None:
            continue
        key = (header_key(r["brands"][0]), base_name(r["name"], r["brands"]))
        if key[1]:
            groups[key].append((r["code"], size))
    found = {}
    for key, members in groups.items():
        sizes = sorted({s for _, s in members}, key=lambda s: (s.unit, s.total, s.count))
        if len(sizes) >= 2:
            group = VariantGroup(key, tuple(str(s) for s in sizes))
            found.update((code, group) for code, _ in members)
    return found


def _rank(seed: int, key: str) -> str:
    """Place of ``key`` in the seeded order; it depends on nothing else."""
    return hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()


def _draw_hard(
    seed: int,
    frame: list[dict[str, Any]],
    variants: dict[str, VariantGroup],
    taken: set[str],
    n_hard: int,
) -> list[tuple[dict[str, Any], str]]:
    """About half size variants (one per group) and half multipacks; a short pool is topped up
    from the other. ``frame`` is in seeded order."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in frame:
        if r["code"] in variants and r["code"] not in taken:
            groups[variants[r["code"]].key].append(r)
    order = sorted(groups, key=lambda key: _rank(seed, " | ".join(key)))
    variant_picks = [groups[key][0] for key in order]
    multipack_picks = [r for r in frame if r["multipack"] and r["code"] not in taken]

    picked: list[tuple[dict[str, Any], str]] = []
    codes = set(taken)

    def take(candidates: list[dict[str, Any]], stratum: str, limit: int) -> None:
        for r in candidates:
            if len(picked) >= limit:
                return
            if r["code"] not in codes:
                codes.add(r["code"])
                picked.append((r, stratum))

    take(variant_picks, "hard_size_variant", n_hard // 2 + n_hard % 2)
    take(multipack_picks, "hard_multipack", n_hard)
    take(variant_picks, "hard_size_variant", n_hard)
    return picked


def build(
    products: pl.DataFrame, n_random: int = N_RANDOM, n_hard: int = N_HARD, seed: int = SEED
) -> Sample:
    records = products.filter(pl.col("kind").is_in(SEARCHABLE_KINDS)).sort("code").to_dicts()
    for r in records:
        category = classify(r["name"], r["size_unit"], r["code"], r["brands"])
        r["category"], r["category_cue"] = category.category, category.cue
        size = pack_size(r)
        r["multipack"] = size is not None and size.count > 1
    variants = size_variants(records)
    frame = [r for r in records if r["category"] in IN_SCOPE]
    frame.sort(key=lambda r: _rank(seed, r["code"]))

    picked = [(r, "random") for r in frame[:n_random]]
    picked += _draw_hard(seed, frame, variants, {r["code"] for r, _ in picked}, n_hard)
    picked.sort(key=lambda pick: _rank(seed, "row order " + pick[0]["code"]))

    rows = []
    for r, stratum in picked:
        size = pack_size(r)
        group = variants.get(r["code"])
        rows.append(
            {
                "code": r["code"],
                "stratum": stratum,
                "category": r["category"],
                "category_cue": r["category_cue"],
                "size_variant": group is not None,
                "multipack": r["multipack"],
                "brand": r["brands"][0] if r["brands"] else "",
                "name": r["name"],
                "size": str(size) if size else "",
                "variant_sizes": " | ".join(group.sizes) if group else "",
                "chains": " | ".join(r["chains"]),
                "names": " | ".join(r["names"]),
                "brands": " | ".join(r["brands"]),
            }
        )
    table = pl.DataFrame(
        rows,
        schema={c: pl.Boolean if c in ("size_variant", "multipack") else pl.Utf8 for c in COLUMNS},
    )

    categories = Counter(r["category"] for r in records)
    in_frame_variants = [r for r in frame if r["code"] in variants]
    meta = {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "seed": seed,
        "requested": {"random": n_random, "hard": n_hard},
        "rules": {
            "frame": "searchable products (valid barcode, not an in-store code) whose category "
            "read from the name is in scope",
            "in_scope_categories": list(IN_SCOPE),
            "seeded_order": "sha256 of the seed and the barcode; a product's place depends on "
            "nothing else, so later category fixes only change the rows they touch",
            "random": "the first products of the frame in the seeded order: a simple random sample",
            "hard_size_variant": "one product per brand + name with two or more pack sizes in "
            "the data, groups in seeded order; products already in the random stratum excluded",
            "hard_multipack": "multipacks (pack count above 1 in the parsed size) in seeded "
            "order; products already picked excluded",
            "order": "rows in a second seeded order, so --limit runs take a mixed prefix",
        },
        "frame": {
            "searchable": len(records),
            "in_scope": len(frame),
            "by_category": {c: categories.get(c, 0) for c in IN_SCOPE},
            "excluded_by_category": {c: categories.get(c, 0) for c in EXCLUDED},
            "unknown_category": categories.get(None, 0),
        },
        "pools": {
            "size_variant_groups": len({variants[r["code"]].key for r in in_frame_variants}),
            "size_variant_products": len(in_frame_variants),
            "multipacks": sum(r["multipack"] for r in frame),
        },
        "sample": {
            "total": table.height,
            "by_stratum": dict(sorted(Counter(table["stratum"].to_list()).items())),
            "hard_cases_any_stratum": table.filter(
                pl.col("size_variant") | pl.col("multipack")
            ).height,
            "by_category": dict(sorted(Counter(table["category"].to_list()).items())),
        },
    }
    return Sample(table, meta)


def run(settings: Settings) -> Sample:
    paths = settings.paths
    source = paths.interim / "products.parquet"
    if not source.exists():
        raise FileNotFoundError(f"{source.relative_to(paths.root)} not found; run `bim profile`.")
    sample = build(pl.read_parquet(source))
    paths.reports.mkdir(parents=True, exist_ok=True)
    sample.rows.write_csv(paths.reports / "sample.csv")
    meta = {"products_file": source.relative_to(paths.root).as_posix(), **sample.meta}
    (paths.reports / "sample.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return sample
