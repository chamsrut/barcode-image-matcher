"""bim sample: strata, rules and reproducibility of the evaluation sample."""

import csv
import json

import polars as pl
import pytest
from typer.testing import CliRunner

from barcode_image_matcher import sampling
from barcode_image_matcher.cli import app
from barcode_image_matcher.sizes import parse_size

SCHEMA = {
    "code": pl.Utf8,
    "kind": pl.Utf8,
    "name": pl.Utf8,
    "names": pl.List(pl.Utf8),
    "brands": pl.List(pl.Utf8),
    "chains": pl.List(pl.Utf8),
    "size_count": pl.Int64,
    "size_amount": pl.Float64,
    "size_unit": pl.Utf8,
}


def products(rows):
    """A products table like data/interim/products.parquet: (code, name, brands[, kind])."""
    records = []
    for code, name, brands, *kind in rows:
        size = parse_size(name)
        records.append(
            {
                "code": code,
                "kind": kind[0] if kind else "other",
                "name": name,
                "names": [name],
                "brands": list(brands),
                "chains": ["maxi"],
                "size_count": size.count if size else None,
                "size_amount": size.amount if size else None,
                "size_unit": size.unit if size else None,
            }
        )
    return pl.DataFrame(records, schema=SCHEMA)


SIBLINGS = [
    ("1000000000001", "Cockta limeta 0.5l PET", ["Cockta"]),
    ("1000000000002", "Cockta limeta 1.5l PET", ["Cockta"]),
]
MULTIPACK = ("1000000000003", "Pivo Jelen can 4x0.5l pack", ["Jelen"])
# Pools big enough that four random picks can't empty them.
MORE_SIBLINGS = [
    (f"50000000000{g}{s}", f"Nektar {fruit} {size}", ["Happy Day"])
    for g, fruit in enumerate(["jabuka", "visnja", "breskva"])
    for s, size in enumerate(["0,2l", "1l"])
]
MORE_MULTIPACKS = [(f"600000000000{i}", f"Puding {i} 4x125g", ["Vindija"]) for i in range(4)]
OUT_OF_SCOPE = [
    ("1000000000004", "Cigarete Marlboro (crveni)", ["Marlboro"]),
    ("1000000000005", "Lego Friends Heartlake City", []),
    ("9788660357047", "Otkrivam stvaram i smisljam sa 5 godina", []),  # ISBN
]
NOT_SEARCHABLE = [
    ("2000000000008", "Svinjski vrat 1kg", [], "in_store"),
    ("1000000000009", "Mleko 1l", ["Imlek"], "invalid"),
]
# Same name in two sizes but no brand: not a size variant (the brand is half of the key).
BRANDLESS_PAIR = [
    ("1000000000010", "Hleb tamni 500g", []),
    ("1000000000011", "Hleb tamni 300g", []),
]
SINGLES = [(f"30000000000{i:02d}", f"Sok jabuka {i} 1l", ["Fructal"]) for i in range(10)]


@pytest.mark.parametrize(
    ("name", "brands", "expected"),
    [
        ("Cockta limeta 0.5l PET", ["Cockta"], "limeta pet"),
        ("Smrznuta boranija žuta MK10 1kg", ["Freshona"], "smrznuta boranija zuta"),
        ("Sir Edam 45% Maxi slajs 300g", ["Maxi"], "sir edam 45 slajs"),  # fat % stays
        ("Instant kafa 3u1 MK24 18g", ["Bellarom"], "instant kafa 3u1"),
        ("Bio Kinoa/MK10 400g", [], "bio kinoa"),
    ],
)
def test_base_name(name, brands, expected):
    assert sampling.base_name(name, brands) == expected


def test_size_variants_need_a_brand_and_two_sizes():
    table = products([*SIBLINGS, MULTIPACK, *BRANDLESS_PAIR])
    variants = sampling.size_variants(table.to_dicts())
    assert set(variants) == {"1000000000001", "1000000000002"}
    assert variants["1000000000001"].sizes == ("500 ml", "1500 ml")


def test_build_draws_strata_from_in_scope_searchable_products_only():
    in_scope = [*SIBLINGS, *MORE_SIBLINGS, MULTIPACK, *MORE_MULTIPACKS, *BRANDLESS_PAIR, *SINGLES]
    table = products([*in_scope, *OUT_OF_SCOPE, *NOT_SEARCHABLE])
    sample = sampling.build(table, n_random=4, n_hard=2, seed=7)
    rows = sample.rows.to_dicts()
    codes = [r["code"] for r in rows]

    assert len(codes) == len(set(codes)) == 6
    excluded = {c for c, *_ in OUT_OF_SCOPE + NOT_SEARCHABLE}
    assert not excluded & set(codes)
    strata = [r["stratum"] for r in rows]
    assert strata.count("random") == 4
    hard = [r for r in rows if r["stratum"] != "random"]
    assert {r["stratum"] for r in hard} == {"hard_size_variant", "hard_multipack"}
    assert all(r["size_variant"] or r["multipack"] for r in hard)
    meta = sample.meta
    assert meta["frame"]["in_scope"] == len(in_scope)
    assert meta["frame"]["excluded_by_category"]["tobacco"] == 1
    assert meta["pools"] == {"size_variant_groups": 4, "size_variant_products": 8, "multipacks": 5}


def test_build_is_reproducible_and_seeded():
    table = products([*SIBLINGS, MULTIPACK, *BRANDLESS_PAIR, *SINGLES])
    first = sampling.build(table, n_random=5, n_hard=2, seed=1).rows
    assert sampling.build(table, n_random=5, n_hard=2, seed=1).rows.equals(first)
    # Row order doesn't depend on the order of the products table.
    shuffled = table.sample(fraction=1.0, shuffle=True, seed=3)
    assert sampling.build(shuffled, n_random=5, n_hard=2, seed=1).rows.equals(first)
    assert not sampling.build(table, n_random=5, n_hard=2, seed=2).rows.equals(first)


def test_dropping_a_product_changes_only_its_own_row():
    # Category fixes drop products from the frame; the rest of the sample and its labels stay.
    rows = [*SIBLINGS, *MORE_SIBLINGS, MULTIPACK, *MORE_MULTIPACKS, *SINGLES]
    full = sampling.build(products(rows), n_random=5, n_hard=2, seed=1).rows
    picked = set(full["code"])
    outside = next(r for r in SINGLES if r[0] not in picked)
    rest = [r for r in rows if r is not outside]
    assert sampling.build(products(rest), n_random=5, n_hard=2, seed=1).rows.equals(full)
    dropped = next(r for r in SINGLES if r[0] in picked)
    rest = [r for r in rows if r is not dropped]
    after = set(sampling.build(products(rest), n_random=5, n_hard=2, seed=1).rows["code"])
    assert picked - after == {dropped[0]}
    assert len(after - picked) == 1


def test_small_pools_give_what_they_have():
    table = products([*SIBLINGS, MULTIPACK])
    sample = sampling.build(table, n_random=0, n_hard=10, seed=1)
    assert sample.rows.height == 2  # one per size-variant group, plus the multipack
    assert sample.meta["sample"]["by_stratum"] == {"hard_multipack": 1, "hard_size_variant": 1}


@pytest.fixture
def project(tmp_path, monkeypatch):
    rows = [*SIBLINGS, MULTIPACK, *SINGLES]
    rows += [(f"40000000{i:05d}", f"Keks {i} 100g", ["Plazma"]) for i in range(150)]
    interim = tmp_path / "data" / "interim"
    interim.mkdir(parents=True)
    products(rows).write_parquet(interim / "products.parquet")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_cli_writes_sample_csv_and_json(project):
    result = CliRunner().invoke(app, ["sample"])
    assert result.exit_code == 0, result.output
    with (project / "reports" / "sample.csv").open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    meta = json.loads((project / "reports" / "sample.json").read_text(encoding="utf-8"))
    assert meta["seed"] == sampling.SEED
    assert meta["sample"]["by_stratum"]["random"] == sampling.N_RANDOM
    assert len(rows) == meta["sample"]["total"]
    assert rows[0]["code"].isdigit() and len(rows[0]["code"]) == 13
    assert str(project) not in json.dumps(meta)  # no absolute paths in committed reports


def test_cli_without_products_explains(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["sample"])
    assert result.exit_code == 1
    assert "bim profile" in result.output
