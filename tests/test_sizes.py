"""Seed tests for pack-size parsing. Add real product names from the data; don't weaken these."""

import pytest

from barcode_image_matcher.sizes import PackSize, find_sizes, parse_size, remove_sizes

CASES = [
    # (product name, unit hint, count, amount, unit)
    ("NUTELLA 400G", None, 1, 400, "g"),
    ("Čokolada mlečna 100 g", None, 1, 100, "g"),
    ("KAFA MLEVENA 200GR", None, 1, 200, "g"),
    ("Kafa 0,2kg", None, 1, 200, "g"),
    ("JOGURT 1,5KG", None, 1, 1500, "g"),
    ("MLEKO 2,8%MM 1L", None, 1, 1000, "ml"),  # the percentage is not a size
    ("Mleko 3,2% mm 0.5l", None, 1, 500, "ml"),
    ("Pavlaka 20% mm 180 g", None, 1, 180, "g"),
    ("PIVO LIMENKA 0,5L", None, 1, 500, "ml"),
    ("PIVO 6x0,5L", None, 6, 500, "ml"),  # multipack
    ("Milka čokolada 2x100g", None, 2, 100, "g"),
    ("SOK OD JABUKE 4 X 0,2 L", None, 4, 200, "ml"),
    ("VODA NEGAZIRANA 1.5 L", None, 1, 1500, "ml"),
    ("Šampon za kosu 400ml", None, 1, 400, "ml"),
    ("7DAYS KROASAN 60G", None, 1, 60, "g"),  # digit inside the brand name
    ("JAJA M 10 KOM", None, 1, 10, "pcs"),
    ("МЛЕКО 2,8% 1Л", None, 1, 1000, "ml"),  # Cyrillic
]


# Real names from the Lidl and Maxi price lists (December 2026), expected values checked by hand
# against the name and, where the chain gives one, its pack quantity or unit price.
REAL_CASES = [
    # Lidl: the declared pack size comes last; bracketed drained weight (OM) is not it.
    ("Ajvar blagi (OM 690g) MK12 720ml", "kg", 1, 720, "ml"),
    # Lidl: bracketed multipack in g, declared multipack in ml.
    ("Mini mix Eis Classic(12x36g) MK12 12x50ml", "kg", 12, 50, "ml"),
    # Maxi: total and its breakdown agree, so the more detailed multipack wins.
    ("Puding choco-loco Vindija 500g (4x125g)", "kg", 4, 125, "g"),
    # Lidl kitchen roll: "2x85l." is 2 rolls of 85 sheets, not 85 litres.
    ("Kuh.ub.Jumbo,dv.2x85l.MK10 170listić", "listić", 1, 170, "pcs"),
    # Maxi: the gratis extra is not the pack size (Maxi's quantity: 0.95 kg).
    ("Za VP Vegeta 950g+150g gratis", "kg", 1, 950, "g"),
    # Maxi truncates names to 40 characters, gluing the size to the previous word.
    ("Kas.bio voc.zit-kru.jab.spel Hipp190g", "kg", 1, 190, "g"),
    ("Vino crveno Merlot Domaine de la B.0,75l", "l", 1, 750, "ml"),
    ("Pasta Parodontax G+S & Breath Wh.75ml", "l", 1, 75, "ml"),
    # Lidl: alcohol percentage, then a multipack in litres.
    ("Biljni liker 35% Vol. MK20 4x0,02l", "l", 4, 20, "ml"),
    # Maxi writes pieces per pack as "N/1".
    ("Escajg u boji 12/1 Texell TIE-SC308", "kom", 1, 12, "pcs"),
    # ... but a weight beats a piece count (5 packets, 350 g in total).
    ("Supa inst.nudl.ukus pil.Indomie 5/1 350g", "kg", 1, 350, "g"),
    # Volume beats a count of washes.
    ("Tecni deterdzent Ariel MS 3,6l/80 pranja", "l", 1, 3600, "ml"),
    # Lidl uses the German "Stk." for pieces.
    ("Ananas bez krune, komad 1Stk.", "kom.", 1, 1, "pcs"),
    # Lidl: a truncated "1,5k" before the real "1,5kg".
    ("Krompir crveni za salate, 1,5k 1,5kg", "kg", 1, 1500, "g"),
    # Maxi: "5+1 gratis" is not a size, the bracketed weight is secondary.
    ("Slad.kapri multi 5+1 gratis 420ml(360g)", "l", 1, 420, "ml"),
]

REAL_NO_SIZE = [
    ("Zyn cool mint 3mg mini", "kom"),  # nicotine strength, not a pack size
    ("Milka SK22 90g,95g,100g", "kg"),  # Lidl: one code for several variants, no single size
    ("Domace junece grudi MK", "kg"),  # sold by weight
    ("Wenyi vatrogasni kamion 1:16", "kom"),  # model scale
    ("Igracka Auto Mattel HW mini u ass.1/72", "kom"),  # assortment, not "N/1"
]


@pytest.mark.parametrize(("name", "hint", "count", "amount", "unit"), CASES + REAL_CASES)
def test_parse_size(name, hint, count, amount, unit):
    size = parse_size(name, hint)
    assert size is not None, name
    assert size.count == count
    assert size.amount == pytest.approx(amount)
    assert size.unit == unit


@pytest.mark.parametrize(("name", "hint"), [("BANANE", "kg"), ("Hleb beli", None), *REAL_NO_SIZE])
def test_no_size_in_name(name, hint):
    assert parse_size(name, hint) is None


def test_total():
    assert PackSize(count=6, amount=500, unit="ml").total == pytest.approx(3000)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Cockta limeta 0.5l PET", "Cockta limeta PET"),
        ("Pivo Jelen can 4x0.5l pack", "Pivo Jelen can pack"),
        ("Ajvar blagi (OM 690g) MK12 720ml", "Ajvar blagi (OM ) MK12"),
        ("Escajg u boji 12/1 Texell TIE-SC308", "Escajg u boji Texell TIE-SC308"),
        ("Sir Edam 45% Maxi slajs 300g", "Sir Edam 45% Maxi slajs"),  # percentages stay
        ("Instant kafa 3u1 MK24 18g", "Instant kafa 3u1 MK24"),
        ("Hleb beli", "Hleb beli"),
    ],
)
def test_remove_sizes(name, expected):
    assert remove_sizes(name) == expected


@pytest.mark.parametrize(
    ("size", "text"),
    [
        (PackSize(1, 400, "g"), "400 g"),
        (PackSize(6, 500, "ml"), "6x500 ml"),
        (PackSize(1, 12.5, "g"), "12.5 g"),
        (PackSize(1, 10, "pcs"), "10 pcs"),
    ],
)
def test_str(size, text):
    assert str(size) == text


def test_sizes_print_without_exponents():
    # "Dizalica Dunlop 1500kg" printed as 1.5e+06 g, which read back as 6 g.
    size = PackSize(1, 1_500_000.0, "g")
    assert str(size) == "1500000 g"
    assert parse_size(str(size)) == size


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Vegeta 950g+150g gratis", [PackSize(1, 950.0, "g"), PackSize(1, 150.0, "g")]),
        ("Pirinac Thai 500g 4x125g", [PackSize(1, 500.0, "g"), PackSize(4, 125.0, "g")]),
        ("6x0,5L", [PackSize(6, 500.0, "ml")]),  # the inner 0,5 L is not repeated
        ("Pivo 6 x 0,33 l", [PackSize(6, 330.0, "ml")]),
        ("2,8% mleko 1l", [PackSize(1, 1000.0, "ml")]),
        ("Nutella 400g", [PackSize(1, 400.0, "g")]),
        ("no size", []),
        ("", []),
    ],
)
def test_find_sizes(text, expected):
    assert find_sizes(text) == expected


def test_find_sizes_reads_a_piece_count():
    found = find_sizes("Escajg 12/1")
    assert found == [parse_size("Escajg 12/1")]
    assert found[0].unit == "pcs"
    assert found[0].total == 12


def test_find_sizes_includes_the_size_parse_size_returns():
    for text in ("Vegeta 950g+150g gratis", "Pirinac Thai 500g 4x125g", "Mleko 1l"):
        assert parse_size(text) in find_sizes(text)
