"""Seed tests for pack-size parsing. Add real product names from the data; don't weaken these."""

import pytest

from barcode_image_matcher.sizes import PackSize, parse_size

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


@pytest.mark.parametrize(("name", "hint", "count", "amount", "unit"), CASES)
def test_parse_size(name, hint, count, amount, unit):
    size = parse_size(name, hint)
    assert size is not None, name
    assert size.count == count
    assert size.amount == pytest.approx(amount)
    assert size.unit == unit


@pytest.mark.parametrize(("name", "hint"), [("BANANE", "kg"), ("Hleb beli", None)])
def test_no_size_in_name(name, hint):
    assert parse_size(name, hint) is None


def test_total():
    assert PackSize(count=6, amount=500, unit="ml").total == pytest.approx(3000)
