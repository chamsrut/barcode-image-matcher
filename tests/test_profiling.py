"""bim profile: cross-check rules and an end-to-end run on small synthetic files."""

import json
from collections import Counter

import pytest

from barcode_image_matcher import profiling
from barcode_image_matcher.gtin import is_valid_gtin
from barcode_image_matcher.pricelists import read_price_list
from barcode_image_matcher.profiling import build, cross_check
from barcode_image_matcher.sizes import PackSize

G250, G14, ML500 = PackSize(1, 250, "g"), PackSize(1, 14, "g"), PackSize(1, 500, "ml")


@pytest.mark.parametrize(
    ("size", "ref", "implied", "from_qty", "expected"),
    [
        (G250, "g", 549.99 / 2199.96, False, ("agree", "per kg/l")),
        (G14, "g", 86.99 / 621.36, False, ("agree", "per 100 g/ml")),  # Lidl small items
        (ML500, "l", 0.5, False, ("agree", "per kg/l")),
        (PackSize(1, 600, "g"), "kg", 0.6, True, ("agree", "pack quantity")),  # Maxi
        (PackSize(6, 500, "ml"), "l", 3.0, False, ("agree", "per kg/l")),  # multipack total
        (PackSize(1, 10, "pcs"), "kom", 10, False, ("agree", "per piece")),
        (PackSize(1, 400, "g"), "kg", 0.5, False, ("disagree", "per kg/l")),
        (PackSize(1, 400, "g"), "kg", 0.04, False, ("disagree", "per kg/l")),  # no 100 g basis
        (PackSize(1, 1000, "ml"), "kom", 1.0, False, ("not_checkable", "unit mismatch")),
        (None, "kg", 0.5, False, ("not_checkable", "no size in name")),
        (G250, "g", None, False, ("not_checkable", "no unit price")),
        (G250, "m", 0.5, False, ("not_checkable", "unsupported reference unit")),
        (G250, None, 0.5, False, ("not_checkable", "unsupported reference unit")),
        # Priced per sales unit: "1 kom" says nothing about the pieces inside the pack.
        (PackSize(1, 100, "pcs"), "kom", 1.0, True, ("not_checkable", "priced per pack")),
        (PackSize(1, 20, "pcs"), "kom", 1.0, False, ("not_checkable", "priced per pack")),
        (PackSize(1, 1, "pcs"), "kom", 1.0, True, ("agree", "pack quantity")),
        # Maxi rounds its quantity to 0.001 kg: 12.5 g is listed as .013.
        (PackSize(1, 12.5, "g"), "kg", 0.013, True, ("agree", "pack quantity")),
        (PackSize(1, 70, "g"), "kg", 0.076, True, ("disagree", "pack quantity")),
    ],
)
def test_cross_check(size, ref, implied, from_qty, expected):
    assert cross_check(size, ref, implied, from_qty) == expected


LIDL = """Broj prodavnice;Naziv proizvoda;Robna marka;Barkod proizvoda;Jedinica mere;\
Datum cenovnika;Redovna cena;Cena po jedinici mere;Snižena cena;Datum početka sniženja;\
Datum kraja sniženja;Stopa PDV
====== FILIJALA: 101  Grad A - Ulica 1 , Ulica 1 , Grad A ======;;;';;;;;;;;
101;Coca Cola Regular MK12 0.5l;Coca-Cola;'0000054491472;l;11-12-2026;84,99;169,98;;;;20
101;Kafa mlevena MK3 200g;Brend;'8600001234569;kg;11-12-2026;299,99;1499,95;;;;20
101;Ananas, komad 1Stk.;Brend;'0000000000000;kom.;11-12-2026;339,99;339,99;;;;10
====== FILIJALA: 102  Grad B - Ulica 2 , Ulica 2 , Grad B ======;;;';;;;;;;;
102;Kafa mlevena MK3 200g;Brend;'8600001234569;kg;11-12-2026;299,99;1499,95;;;;20
102;Svinjski vrat MK5 ca. 1 kg;Brend;'2782903000000;kg;11-12-2026;899,99;899,99;;;;10
"""

MAXI = """﻿NAZIV PROIZVODA;ROBNA MARKA;BARKOD PROIZVODA;JEDINICA MERE;PRODAJNA CENA;\
CENA PO JEDINICI MERE;SNIZENA CENA;DATUM POCETKA PROMOCIJE;DATUM KRAJA PROMOCIJE;VRSTA CENOVNIKA
Coca-Cola 0,5l;;54491472;.5;88.49 rsd;176.98 rsd/lit;;;;VAŽEĆI_CENOVNIK
Cokolada 100g;Milka;4006381333931;.3;199.99 rsd;666.63 rsd/kg;;;;VAŽEĆI_CENOVNIK
Domace junece grudi MK;Maxi mesara;2822149;1;1099.99 rsd;1099.99 rsd/kg;;;;VAŽEĆI_CENOVNIK
"""


@pytest.fixture
def parsed(tmp_path):
    lidl = tmp_path / "lidl.csv"
    lidl.write_bytes(LIDL.encode("cp1250"))
    maxi = tmp_path / "MEGA_MAXI_01_ULICA_GRAD_20261212.csv"
    maxi.write_bytes(MAXI.encode("utf-8"))
    return [read_price_list(lidl, "lidl"), read_price_list(maxi, "maxi")]


def test_build_end_to_end(parsed):
    result = build(parsed, price_per_1k=1.0)
    products = {p["code"]: p for p in result.products.to_dicts()}

    # Lidl's zero-padded EAN-8 and Maxi's plain EAN-8 are one product.
    cola = products["54491472"]
    assert cola["chains"] == ["lidl", "maxi"]
    assert cola["kind"] == "other"
    assert cola["size_unit"] == "ml" and cola["size_total"] == pytest.approx(500)
    assert cola["xcheck_status"] == "agree"

    kafa = products["8600001234569"]
    assert kafa["kind"] == "serbian"
    assert kafa["n_stores"] == 2 and kafa["n_rows"] == 2
    assert kafa["brands"] == []  # "Brend" is a placeholder
    assert kafa["xcheck_status"] == "agree"  # 299,99 / 1499,95 = 0.2 kg

    milka = products["4006381333931"]
    assert milka["xcheck_status"] == "disagree"  # name says 100 g, Maxi's quantity says 0.3 kg
    assert milka["xcheck_detail"] == "pack quantity"

    assert products["2782903000000"]["kind"] == "in_store"

    rejected = result.rejected.to_dicts()
    assert sorted(r["reason"] for r in rejected) == ["barcode: all_zeros", "barcode: length_7"]

    p = result.profile
    assert p["rows"]["data_rows"] == 8
    assert p["rows"]["current_rows"] == 8
    assert p["rows"]["current_rows_unusable_barcode"] == 2
    assert p["products"]["unique_codes"] == 4
    assert p["products"]["by_kind"] == {"other": 2, "serbian": 1, "in_store": 1, "invalid": 0}
    assert p["products"]["in_more_than_one_chain"] == 1
    coverage = {c["chain"]: c for c in p["coverage"]}
    assert coverage["lidl"]["stores"] == 2
    assert coverage["maxi"]["stores"] == 1
    assert coverage["maxi"]["price_list_dates"] == ["2026-12-12"]
    # The in-store product agrees too (1 kg at 899,99 per kg) but is out of scope.
    assert products["2782903000000"]["xcheck_status"] == "agree"
    assert p["price_cross_check"]["agreeing_basis_by_chain_check"] == {
        "per kg/l": 2,
        "pack quantity": 1,
    }
    assert p["serper_estimate"]["searchable_products"] == 3
    assert p["serper_estimate"]["max_calls"] == 6
    assert p["serper_estimate"]["max_cost_usd"] == pytest.approx(0.006)


def test_ranked_breaks_ties_by_name():
    counts = Counter({"b": 1, "c": 2, "a": 1})
    assert list(profiling._ranked(counts).items()) == [("c", 2), ("a", 1), ("b", 1)]


def ean13(first12):
    return next(first12 + d for d in "0123456789" if is_valid_gtin(first12 + d))


@pytest.fixture
def tied(tmp_path):
    """Price lists full of ties, one row per Lidl store each. Keks products have two names,
    Napolitanke products two units. Each Cokolada product agrees with Lidl's and Maxi's lists on
    different bases, so the detail reported depends on which chain comes first. A few rows have
    no usable barcode and end up among the rejected rows."""
    keks = [ean13(f"86000020{i:04}") for i in range(30)]
    napolitanke = [ean13(f"86000040{i:04}") for i in range(30)]
    cokolada = [ean13(f"86000030{i:04}") for i in range(30)]
    banner = "====== FILIJALA: {0}  Grad - Ulica {0} , Ulica {0} , Grad ======;;;';;;;;;;;"
    row = "{};{};Brend;'{};{};11-12-2026;{};{};;;;20"
    lidl = [LIDL.splitlines()[0], banner.format(101)]
    lidl += [
        row.format(101, f"Keks {i} 300g", c, "kg", "99,99", "333,30") for i, c in enumerate(keks)
    ]
    lidl += [
        row.format(101, f"Napolitanke {i} 300g", c, "kg", "99,99", "333,30")
        for i, c in enumerate(napolitanke)
    ]
    lidl += [
        row.format(101, f"Cokolada {i} 100g", c, "kg", "99,99", "999,90")
        for i, c in enumerate(cokolada)
    ]
    lidl += [
        row.format(101, f"Ananas {i}, komad", "0000000000000", "kom.", "339,99", "339,99")
        for i in range(5)
    ]
    lidl += [banner.format(102)]
    lidl += [row.format(102, f"Keks {i}", c, "kom.", "99,99", "99,99") for i, c in enumerate(keks)]
    lidl += [
        row.format(102, f"Napolitanke {i} 300g", c, "kom.", "99,99", "99,99")
        for i, c in enumerate(napolitanke)
    ]
    maxi = [MAXI.splitlines()[0]]
    maxi += [
        f"Cokolada {i} 100g;Milka;{c};.1;99.99 rsd;999.90 rsd/kg;;;;VAŽEĆI_CENOVNIK"
        for i, c in enumerate(cokolada)
    ]
    lidl_path = tmp_path / "lidl.csv"
    lidl_path.write_bytes(("\n".join(lidl) + "\n").encode("cp1250"))
    maxi_path = tmp_path / "MEGA_MAXI_01_ULICA_GRAD_20261212.csv"
    maxi_path.write_bytes(("\n".join(maxi) + "\n").encode("utf-8"))
    return [(lidl_path, "lidl"), (maxi_path, "maxi")]


def test_two_runs_of_the_profile_are_identical(tied):
    first, second = (
        build([read_price_list(path, chain) for path, chain in tied], price_per_1k=1.0)
        for _ in range(2)
    )
    # The fixture must really be full of ties, or this test proves nothing.
    products = first.products.to_dicts()
    assert sum(len(p["names"]) == 2 for p in products) == 30
    details = [set(map(tuple, json.loads(p["xcheck_by_chain"]).values())) for p in products]
    assert sum(len(d) == 2 for d in details) == 30
    assert first.rejected.height == 5
    # A tie goes to the first value in sort order: "kg" before "kom", so 0.65 kg against 300 g.
    napolitanke = {
        (p["xcheck_status"], p["xcheck_detail"])
        for p in products
        if p["name"].startswith("Napolitanke")
    }
    assert napolitanke == {("disagree", "per kg/l")}

    assert first.products.equals(second.products)
    assert first.rejected.equals(second.rejected)
    first.profile.pop("generated_at")
    second.profile.pop("generated_at")
    assert json.dumps(first.profile) == json.dumps(second.profile)
