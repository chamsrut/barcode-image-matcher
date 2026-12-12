"""Clear-match checks that end a product's search early."""

import pytest

from barcode_image_matcher.scoring import (
    brand_matches,
    is_clear_match,
    size_matches,
    without_site_name,
)
from barcode_image_matcher.sizes import PackSize

G400 = PackSize(1, 400.0, "g")
LITRE = PackSize(1, 1000.0, "ml")
SIX_HALF_LITRES = PackSize(6, 500.0, "ml")


@pytest.mark.parametrize(
    ("size", "text", "expected"),
    [
        (G400, "Plazma keks 400g - Maxi online", True),
        (G400, "Plazma keks 0,4 kg", True),
        (G400, "Plazma keks 300g", False),
        (G400, "Plazma keks", False),
        (LITRE, "Coca-Cola 1 l PET", True),
        (LITRE, "Coca-Cola 1000 g", False),
        (SIX_HALF_LITRES, "Jelen pivo 6 x 0,5 l", True),
        (SIX_HALF_LITRES, "Jelen pivo 0,5 l", False),  # the single can: the classic near miss
        (PackSize(1, 18.5, "g"), "Cappuccino 18.5g", True),
    ],
)
def test_size_matches(size, text, expected):
    assert size_matches(size, text) is expected


@pytest.mark.parametrize(
    ("brands", "text", "expected"),
    [
        (["Plazma"], "Bambi PLAZMA keks 300g", True),
        (["Plazma"], "Бамби Плазма кекс", True),
        (["Old Spice"], "Old Spice Whitewater deo stick", True),
        (["Fun&Fit"], "Corn flakes Fun & Fit 500 g", True),
        (["Coca Cola"], "Coca-Cola Zero 0.5l", True),
        (["Jana"], "Janatex peskiri", False),  # whole words only
        (["Maxi", "Premia"], "Premia smrznuta pastrmka", True),  # any brand variant counts
        (["C"], "C vitamin 500 mg", False),  # one-letter brands are too ambiguous
        ([], "anything", False),
    ],
)
def test_brand_matches(brands, text, expected):
    assert brand_matches(brands, text) is expected


def test_clear_match_needs_brand_and_size():
    assert is_clear_match(["Plazma"], G400, "Plazma keks 400g")
    assert not is_clear_match(["Plazma"], G400, "Plazma keks 300g")
    assert not is_clear_match(["Plazma"], G400, "Keks 400g")
    assert not is_clear_match(["Plazma"], None, "Plazma keks 400g")  # no size to check against
    assert not is_clear_match([], G400, "Plazma keks 400g")


@pytest.mark.parametrize(
    ("title", "domain", "expected"),
    [
        (
            "Kotanyi | Mirodjija Kotanyi 11g | Maxi",
            "www.maxi.rs",
            "Kotanyi | Mirodjija Kotanyi 11g",
        ),
        (
            "Dečiji sapun NEVENA plavi 78g - Cene i Akcije | Cenoteka",
            "cenoteka.rs",
            "Dečiji sapun NEVENA plavi 78g - Cene i Akcije",
        ),
        (
            "Voćni Nektar 1 l - cena u 36 prodavnica |  Javljamo.rs",
            "javljamo.rs",
            "Voćni Nektar 1 l - cena u 36 prodavnica",
        ),
        ("NEVENA BABY SAPUN 75GR | Mil Pop", "www.mil-pop.com", "NEVENA BABY SAPUN 75GR"),
        ("Mlevena paprika 100g | Lidl Srbija", "www.lidl.rs", "Mlevena paprika 100g"),
        # Kept: the last part names something else, there is no separator, or no domain.
        ("Keks Plazma 300g | Bambi", "www.maxi.rs", "Keks Plazma 300g | Bambi"),
        ("Coca-Cola 0,5l", "www.coca-cola.rs", "Coca-Cola 0,5l"),
        ("Plazma 300g | Maxi", None, "Plazma 300g | Maxi"),
    ],
)
def test_without_site_name(title, domain, expected):
    assert without_site_name(title, domain) == expected


def test_a_site_named_like_the_brand_is_not_a_brand_match():
    # Seen in the sample: a Kotanyi product on maxi.rs "matched" Maxi's own label.
    title, eleven_grams = "Kotanyi | Mirodjija Kotanyi 11g | Maxi", PackSize(1, 11.0, "g")
    assert is_clear_match(("Maxi",), eleven_grams, title)
    assert not is_clear_match(("Maxi",), eleven_grams, without_site_name(title, "www.maxi.rs"))
