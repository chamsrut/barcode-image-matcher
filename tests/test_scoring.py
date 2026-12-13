"""Clear-match checks that end a product's search early."""

import itertools
import json
from dataclasses import replace

import pytest

from barcode_image_matcher.config import ScoringConfig
from barcode_image_matcher.scoring import (
    DECISIONS,
    REJECTION_CODES,
    Decision,
    ProductInfo,
    ScoredCandidate,
    barcode_evidence,
    brand_matches,
    check_size,
    decide,
    domain_tier,
    image_name_text,
    is_clear_match,
    name_overlap,
    product_flags,
    rank,
    score_candidate,
    size_matches,
    without_site_name,
)
from barcode_image_matcher.sizes import PackSize, find_sizes, parse_size
from barcode_image_matcher.sources import Candidate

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


# --- Scoring of candidates, ranking and the decision ---------------------------------------------

CFG = ScoringConfig()
CODE = "8600123456789"
_PARSED = object()
_image_ids = itertools.count(1)


def prod(*names, brands=(), size=_PARSED, code=CODE):
    """A product as the sample would give it; the size comes from the main name unless given."""
    if size is _PARSED:
        size = parse_size(names[0])
    return ProductInfo(code=code, names=tuple(names), brands=tuple(brands), size=size)


def cand(
    title,
    domain="www.maxi.rs",
    *,
    source="serper_text",
    rank=1,
    dims=(600, 600),
    page_url=None,
    image_url=None,
):
    width, height = dims if dims else (None, None)
    return Candidate(
        source=source,
        rank=rank,
        title=title,
        image_url=image_url or f"https://img.example/{next(_image_ids)}.jpg",
        page_url=page_url,
        domain=domain,
        width=width,
        height=height,
    )


def score(product, title, domain="www.maxi.rs", **kwargs):
    return score_candidate(product, cand(title, domain, **kwargs), CFG)


def run(product, *candidates):
    return decide(product, rank(product, candidates, CFG), CFG)


def scored(status, reasons=(), *, path=None, title="x"):
    return ScoredCandidate(
        candidate=cand(title),
        status=status,
        score=1.0,
        reasons=tuple(reasons),
        tier="other",
        path=path,
    )


PLAZMA = prod("Plazma keks 400g", brands=("Plazma",))
NEKTAR = prod("Nektar jabuka Family 1l", brands=("Family",))
JELEN_SIX = prod("Jelen pivo 6x0,5l", brands=("Jelen",))
COLA_AMBIGUOUS = prod(
    "Coca Cola Regular MK12 0.5l",
    "Coca-Cola 1l",
    brands=("Coca Cola",),
    size=PackSize(1, 500.0, "ml"),
)
RED_BULL = prod("Red Bull 0,355ml", brands=("Red Bull",))
NO_BRAND = prod("Keks lenjka 400g")
NO_SIZE_NO_BRAND = prod("Banane")


def test_decisions_constant():
    assert DECISIONS == ("matched", "uncertain", "unmatched")


# 1 and 2: pack size and multipacks


@pytest.mark.parametrize(
    ("expected", "text", "result"),
    [
        (G400, "Plazma keks 400g", "size_match"),
        (G400, "Plazma keks 0,4 kg", "size_match"),
        (G400, "Plazma keks 403g", "size_match"),  # inside the 1% tolerance
        (G400, "Plazma keks 405g", "size_mismatch"),
        (G400, "Plazma keks 300g", "size_mismatch"),
        (G400, "Plazma keks", "size_missing"),
        (G400, "Plazma keks 400 ml", "size_missing"),  # other unit: no evidence either way
        (LITRE, "Coca-Cola 1 l PET", "size_match"),
        (LITRE, "Coca-Cola 1000 g", "size_missing"),  # g vs ml is not a conflict
        (LITRE, "Coca-Cola 0,5 l", "size_mismatch"),
        (SIX_HALF_LITRES, "Jelen pivo 0,5 l", "pack_count_mismatch"),  # the single can
        (SIX_HALF_LITRES, "Jelen pivo 6 x 0,5 l", "size_match"),
        (SIX_HALF_LITRES, "Jelen pivo 12 x 0,5 l", "pack_count_mismatch"),
        (PackSize(1, 500.0, "ml"), "Jelen pivo 6 x 0,5 l", "pack_count_mismatch"),
        (PackSize(4, 125.0, "g"), "Jogurt 500 g", "size_same_total"),
        (PackSize(4, 125.0, "g"), "Jogurt 4x125g", "size_match"),
        (PackSize(4, 125.0, "g"), "Jogurt 125g", "pack_count_mismatch"),
        (PackSize(2, 100.0, "g"), "Hleb 200 g", "size_same_total"),
        (PackSize(1, 200.0, "g"), "Hleb 2x100g", "size_same_total"),
        (PackSize(2, 50.0, "g"), "Bombone 3x50g", "pack_count_mismatch"),
        (PackSize(2, 50.0, "g"), "Bombone 2x60g", "size_mismatch"),
        (PackSize(6, 330.0, "ml"), "Jelen 6 x 330 ml", "size_match"),
        (PackSize(6, 330.0, "ml"), "Jelen 6x0,33l", "size_match"),
        (PackSize(4, 85.0, "g"), "Whiskas losos 85g", "pack_count_mismatch"),
    ],
)
def test_check_size(expected, text, result):
    assert check_size(expected, text, CFG) == result


@pytest.mark.parametrize(
    ("product", "title", "present"),
    [
        (PLAZMA, "Plazma keks 300g", ("size_mismatch", "brand_match", "tier_retailer")),
        (JELEN_SIX, "Jelen pivo 0,5 l", ("pack_count_mismatch", "brand_match")),
        (
            prod("Jelen pivo 0,5l", brands=("Jelen",)),
            "Jelen pivo 6 x 0,5 l",
            ("pack_count_mismatch",),
        ),
        (
            prod("Whiskas losos 4x85g", brands=("Whiskas",)),
            "Whiskas losos 85g",
            ("pack_count_mismatch",),
        ),
        (
            prod("Crna kafa Grand 200g", brands=("Grand",)),
            "Grand crna kafa 3x200g",
            ("pack_count_mismatch",),
        ),
    ],
)
def test_a_size_conflict_rejects_even_with_brand_and_retailer(product, title, present):
    result = score(product, title)
    assert result.status == "rejected"
    assert result.path is None
    assert set(present) <= set(result.reasons)


def test_same_total_is_neither_a_conflict_nor_strong():
    jogurt = prod("Jogurt Moja kravica 4x125g", brands=("Moja kravica",))
    result = score(jogurt, "Moja kravica jogurt 500 g")
    assert "size_same_total" in result.reasons
    assert result.status == "plausible"
    assert result.path is None


@pytest.mark.parametrize(
    ("product", "title"),
    [
        (PLAZMA, "Plazma keks 400g"),
        (PLAZMA, "Plazma keks 0,4 kg"),
        (PLAZMA, "Plazma keks 400g | Maxi"),  # the site's own name is dropped first
        (JELEN_SIX, "Jelen pivo 6 x 0,5 l"),
        (prod("Zajecarsko pivo 6x0,33l", brands=("Zajecarsko",)), "Zajecarsko pivo 6 x 330 ml"),
    ],
)
def test_brand_size_name_on_a_retailer_is_strong(product, title):
    result = score(product, title)
    assert result.status == "strong"
    assert result.path == "brand_size_variant"
    assert {"tier_retailer", "brand_match", "size_match", "name_overlap_high"} <= set(
        result.reasons
    )


def test_a_size_in_another_unit_is_missing_not_a_conflict():
    result = score(NEKTAR, "Nektar jabuka Family 1000 g")
    assert "size_missing" in result.reasons
    assert result.status == "plausible"


# 3: wrong variant

JOGURT_JAGODA = prod("Jogurt Imlek jagoda 1l", brands=("Imlek",))
JOGURT_PLAIN = prod("Jogurt Imlek 1l", brands=("Imlek",))
JOGURT_28 = prod("Jogurt Imlek 2,8% 1l", brands=("Imlek",))
COLA = prod("Coca Cola 0,5l", brands=("Coca Cola",))


@pytest.mark.parametrize(
    ("product", "title"),
    [
        (JOGURT_JAGODA, "Imlek jogurt malina 1l"),  # right brand, size and shop, wrong flavour
        (COLA, "Coca-Cola Zero 0,5l"),  # a marked variant is a different product
        (JOGURT_28, "Imlek jogurt 0,9% 1l"),
        (prod("Vino Plantaze belo 0,75l", brands=("Plantaze",)), "Vino Plantaze crveno 0,75l"),
        (prod("Whiskas piletina 85g", brands=("Whiskas",)), "Whiskas govedina 85g"),
        (prod("Pivo Heineken 0,5l", brands=("Heineken",)), "Heineken bezalkoholno pivo 0,5l"),
    ],
)
def test_a_wrong_variant_is_rejected(product, title):
    result = score(product, title)
    assert result.status == "rejected"
    assert "variant_conflict" in result.reasons
    assert "brand_match" in result.reasons
    assert "tier_retailer" in result.reasons


@pytest.mark.parametrize(
    ("product", "title", "reason", "status"),
    [
        (JOGURT_JAGODA, "Imlek jogurt jagoda 1l", "variant_match", "strong"),
        (JOGURT_JAGODA, "Imlek jogurt 1l", "variant_missing", "plausible"),
        (JOGURT_PLAIN, "Imlek jogurt jagoda 1l", "variant_extra", "plausible"),
        (JOGURT_28, "Imlek jogurt 2,8% 1l", "variant_match", "strong"),
        (JOGURT_28, "Imlek jogurt 1l", "variant_missing", "plausible"),
        (
            prod("Mleko Imlek bez laktoze 1l", brands=("Imlek",)),
            "Imlek mleko 1l",
            "variant_missing",
            "plausible",
        ),
    ],
)
def test_variant_reasons_decide_between_strong_and_plausible(product, title, reason, status):
    result = score(product, title)
    assert reason in result.reasons
    assert result.status == status


@pytest.mark.parametrize(
    ("product", "title"),
    [
        (prod("Pivo Jelen 0,5l", brands=("Jelen",)), "Jelen pivo 4,9% 0,5l"),
        (JOGURT_PLAIN, "Imlek jogurt 3,2% 1l"),
    ],
)
def test_a_percent_in_the_title_is_ignored_when_the_product_names_none(product, title):
    # Alcohol percentages say nothing about the variant, and a product without a percent in its
    # name gives nothing to compare a fat percentage with.
    result = score(product, title)
    assert not [r for r in result.reasons if r.startswith("variant_")]
    assert result.status == "strong"


# 4: barcode


@pytest.mark.parametrize(
    ("code", "title", "page_url", "expected"),
    [
        ("8600102164734", "Nektar Family 8600102164734", None, "barcode_in_title"),
        ("8600102164734", "Proizvodi oznaceni s '8600102164734'", None, "barcode_in_title"),
        ("8600102164734", "Nektar Family", "https://shop.rs/8600102164734", "barcode_in_link"),
        (
            "8600102164734",
            "Jabuka",
            "https://world.openfoodfacts.org/product/8600102164734/jabuka",
            "barcode_in_link",
        ),
        ("8600102164734", "8600102164734", "https://shop.rs/8600102164734", "barcode_in_title"),
        ("8600102164734", "Nektar Family", None, None),
        ("8600102164734", "Nektar Family 8600102164735", None, None),
        ("8600102164734", "Nektar 18600102164734", None, None),  # longer digit run before
        ("8600102164734", "Nektar 86001021647341", None, None),  # longer digit run after
        ("8600102164734", "Nektar", "https://shop.rs/p/98600102164734.html", None),
        ("8600102164734", "Nektar 600102164734", None, None),  # not a 12-digit spelling of it
        ("0012345678905", "UPC 012345678905", None, "barcode_in_title"),  # 12-digit UPC-A form
        ("0012345678905", "Item 012345678905X", None, "barcode_in_title"),
        ("0012345678905", "Item 9012345678905", None, None),
        ("54491472", "Coca-Cola 0000054491472", None, "barcode_in_title"),  # EAN-8 padded by Lidl
        ("54491472", "Coca-Cola 0,33l 54491472", None, "barcode_in_title"),
        ("54491472", "Coca-Cola", "https://shop.rs/0000054491472", "barcode_in_link"),
        ("54491472", "Coca-Cola 154491472", None, None),
    ],
)
def test_barcode_evidence(code, title, page_url, expected):
    assert barcode_evidence(code, cand(title, page_url=page_url)) == expected


def test_a_barcode_in_the_title_is_strong_without_brand_or_size():
    result = score(
        NEKTAR,
        "Supermarketi Plitvice. Proizvodi oznaceni s '8600123456789'",
        "www.example-market.rs",
    )
    assert {"barcode_in_title", "tier_other", "brand_missing", "size_missing"} <= set(
        result.reasons
    )
    assert result.status == "strong"
    assert result.path == "barcode"


def test_an_open_food_facts_candidate_is_strong_through_its_link():
    off = cand(
        "Jabuka",
        "openfoodfacts.org",
        source="off",
        dims=None,
        page_url=f"https://world.openfoodfacts.org/product/{CODE}",
    )
    result = score_candidate(NEKTAR, off, CFG)
    assert {"tier_database", "barcode_in_link", "image_size_unknown"} <= set(result.reasons)
    assert result.status == "strong"
    assert result.path == "barcode"


def test_a_barcode_does_not_save_a_candidate_that_contradicts_the_record():
    result = score(NEKTAR, f"Nektar Family jabuka {CODE} 0,2l", "www.example-market.rs")
    assert "barcode_in_title" in result.reasons
    assert "size_mismatch" in result.reasons
    assert result.status == "rejected"
    assert result.path is None


def test_a_barcode_does_not_save_a_wrong_variant():
    result = score(JOGURT_JAGODA, f"Jogurt malina 1l {CODE}", "www.example-market.rs")
    assert "variant_conflict" in result.reasons
    assert result.status == "rejected"


def test_an_ean8_that_is_a_part_number_is_not_evidence():
    product = prod("Plazma keks 400g", brands=("Plazma",), code="20966614")
    result = score(product, "Volvo Rubber Hose 20966614", "www.ebay.com")
    assert "barcode_uncorroborated" in result.reasons
    assert "barcode_in_title" not in result.reasons
    assert result.status == "rejected"
    assert "no_evidence" in result.reasons


def test_an_ean8_with_the_brand_in_the_title_counts():
    cola = prod("Coca Cola 0,33l", brands=("Coca Cola",), code="54491472")
    result = score(cola, "Coca-Cola 0,33l 54491472", "www.example-market.rs")
    assert {"barcode_in_title", "brand_match"} <= set(result.reasons)
    assert "barcode_uncorroborated" not in result.reasons
    assert result.path == "barcode"


def test_an_ean8_with_matching_name_words_counts():
    krpa = prod("Krpa mikrofiber kuhinjska", code="12345670")
    result = score(krpa, "Kuhinjska krpa mikrofiber 12345670", "www.shop.rs")
    assert "barcode_in_title" in result.reasons
    assert result.status == "strong"
    assert result.path == "barcode"


# 5: domain tiers


@pytest.mark.parametrize(
    ("domain", "brands", "tier"),
    [
        ("www.maxi.rs", (), "retailer"),
        ("maxi.rs", (), "retailer"),
        ("shop.maxi.rs", (), "retailer"),
        ("www.lidl.rs", (), "retailer"),
        ("notmaxi.rs", (), "other"),  # a suffix must start at a label boundary
        ("cenoteka.rs", (), "aggregator"),
        ("www.javljamo.rs", (), "aggregator"),
        ("world.openfoodfacts.org", (), "database"),
        ("rs.openfoodfacts.org", (), "database"),
        ("openfoodfacts.org", (), "database"),
        ("www.instagram.com", (), "blocked"),
        ("pinterest.com", (), "blocked"),
        ("nevena.rs", ("Nevena",), "brand"),
        ("www.kotanyi.com", ("Kotanyi",), "brand"),
        ("oldspice.com", ("Old Spice",), "brand"),
        ("jana.rs", ("Jana",), "brand"),  # exactly 4 characters is enough
        ("fox.rs", ("Fox",), "other"),  # brands under 4 characters never make a brand site
        ("nevena.rs", ("Plazma",), "other"),
        ("nevena.rs", (), "other"),
        ("maxi.rs", ("Maxi",), "retailer"),  # the lists come before the brand check
        ("instagram.com", ("Instagram",), "blocked"),
        ("shop-example.rs", (), "other"),
        (None, ("Nevena",), "other"),
        ("", ("Nevena",), "other"),
    ],
)
def test_domain_tier(domain, brands, tier):
    assert domain_tier(domain, brands, CFG) == tier


# 6: image metadata


@pytest.mark.parametrize(
    ("dims", "status", "reason"),
    [
        ((100, 600), "rejected", "image_too_small"),
        ((600, 149), "rejected", "image_too_small"),
        ((200, 1000), "rejected", "image_extreme_aspect"),
        ((1000, 200), "rejected", "image_extreme_aspect"),
        ((150, 150), "strong", "image_medium"),
        ((300, 450), "strong", "image_medium"),
        ((500, 500), "strong", "image_large"),
        ((900, 1200), "strong", "image_large"),
        (None, "strong", "image_size_unknown"),  # unknown is neutral
    ],
)
def test_image_metadata(dims, status, reason):
    result = score(PLAZMA, "Plazma keks 400g", dims=dims)
    assert reason in result.reasons
    assert result.status == status


def test_unknown_dimensions_do_not_outrank_known_good_ones():
    known = score(PLAZMA, "Plazma keks 400g", dims=(600, 600))
    unknown = score(PLAZMA, "Plazma keks 400g", dims=None)
    assert known.score > unknown.score


def test_a_tiny_image_is_rejected_even_with_a_barcode():
    result = score(NEKTAR, f"Nektar Family {CODE} 1l", dims=(100, 100))
    assert "barcode_in_title" in result.reasons
    assert result.status == "rejected"


# Tiers and evidence in score_candidate


@pytest.mark.parametrize(
    ("domain", "tier_reason", "status"),
    [
        ("www.maxi.rs", "tier_retailer", "strong"),
        ("cenoteka.rs", "tier_aggregator", "strong"),
        ("plazma.rs", "tier_brand", "strong"),
        ("www.randomshop.rs", "tier_other", "plausible"),  # same evidence, untrusted site
        ("www.instagram.com", "tier_blocked", "rejected"),
    ],
)
def test_tier_decides_whether_brand_and_size_are_enough(domain, tier_reason, status):
    result = score(PLAZMA, "Plazma keks 400g", domain)
    assert tier_reason in result.reasons
    assert result.status == status
    assert result.reasons[0] == tier_reason  # the tier is the first check


@pytest.mark.parametrize(
    ("product", "title", "status", "present"),
    [
        (PLAZMA, "Plazma 400g", "plausible", ("brand_match", "size_match", "name_overlap_low")),
        (PLAZMA, "Keks 400g", "plausible", ("brand_missing", "name_overlap_high")),
        (PLAZMA, "Gume Michelin 400g", "rejected", ("brand_missing", "size_match", "no_evidence")),
        (NEKTAR, "Nektar jabuka Family", "plausible", ("size_missing", "variant_match")),
        (
            COLA,
            "Coca-Cola 0,5l",
            "strong",
            ("brand_match", "size_match"),
        ),  # a name of only brand and size has no overlap to check
    ],
)
def test_brand_size_and_name_evidence(product, title, status, present):
    result = score(product, title)
    assert result.status == status
    assert set(present) <= set(result.reasons)


def test_the_shops_name_in_the_title_is_not_a_brand_match():
    maxi_label = prod("Mirodjija Kotanyi 11g", brands=("Maxi",))
    result = score(maxi_label, "Kotanyi | Mirodjija Kotanyi 11g | Maxi", "www.maxi.rs")
    assert "brand_missing" in result.reasons
    assert "brand_match" not in result.reasons


# 7: product flags


@pytest.mark.parametrize(
    ("product", "flags"),
    [
        (PLAZMA, ()),
        (COLA_AMBIGUOUS, ("product_size_ambiguous",)),
        (prod("Plazma keks 400g", "Plazma Keks 0,4kg", brands=("Plazma",)), ()),
        (prod("Plazma keks 400g", "Plazma keks 403g", brands=("Plazma",)), ()),  # within tolerance
        (prod("Plazma keks 400g", "Plazma keks", brands=("Plazma",)), ()),  # one name has no size
        (
            prod("Jelen pivo 6x0,5l", "Jelen pivo 0,5l", brands=("Jelen",)),
            ("product_size_ambiguous",),
        ),
        (prod("Jelen pivo 0,5l", "Jelen pivo 0,5 L", brands=("Jelen",)), ()),
        (prod("Banane", brands=("Voce",)), ("product_size_unknown",)),
        (RED_BULL, ("product_size_implausible",)),
        (
            ProductInfo(CODE, ("Cip 1kg",), ("X",), PackSize(1, 100_000.0, "g")),
            ("product_size_implausible",),
        ),
        (NO_BRAND, ("product_brand_unknown",)),
        (NO_SIZE_NO_BRAND, ("product_size_unknown", "product_brand_unknown")),
        (
            prod("Red Bull 0,355ml"),
            ("product_size_implausible", "product_brand_unknown"),
        ),
        (
            prod("Coca Cola Regular 0.5l", "Coca-Cola 1l", size=PackSize(1, 500.0, "ml")),
            ("product_size_ambiguous", "product_brand_unknown"),
        ),
    ],
)
def test_product_flags(product, flags):
    assert product_flags(product, CFG) == flags


@pytest.mark.parametrize(
    ("product", "title"),
    [
        (COLA_AMBIGUOUS, "Coca-Cola 1l"),
        (COLA_AMBIGUOUS, "Coca-Cola 0,33l"),
        (RED_BULL, "Red Bull energetski napitak 250ml"),
        (prod("Banane", brands=("Voce",)), "Voce banane 1kg"),
    ],
)
def test_a_flagged_size_is_not_used_for_size_checks(product, title):
    result = score(product, title)
    assert not [r for r in result.reasons if r.startswith("size_") or r == "pack_count_mismatch"]
    assert result.status != "rejected"
    assert result.path != "brand_size_variant"


# 8: name overlap


@pytest.mark.parametrize(
    ("names", "brands", "text", "expected"),
    [
        (("Ovs.granola sum.voc.",), (), "Ovsena granola sa sumskim vocem 300g", 1.0),
        (("Vanila puding 40g",), (), "Puding od vanile", 1.0),  # inflection: vanila / vanile
        (("Plazma keks 400g",), ("Plazma",), "keks", 1.0),
        (("Plazma keks 400g",), ("Plazma",), "Plazma", 0.0),  # brand words are not name words
        (("Jogurt jagoda 1l",), (), "Jogurt malina 1l", 0.5),
        (("Jogurt jagoda 1l",), (), "Gume Michelin", 0.0),
        (("Cokolada mlecna 100g", "Milka alpsko mleko"), (), "Milka alpsko mleko tabla", 1.0),
        (("Kuhinjska krpa MK12 1kom",), (), "Krpa kuhinjska", 1.0),  # internal codes and sizes drop
        (("400g",), (), "Plazma keks 400g", None),
        (("Plazma 400g",), ("Plazma",), "Plazma keks", None),
        (("Za sa 12",), (), "Plazma keks", None),
    ],
)
def test_name_overlap(names, brands, text, expected):
    result = name_overlap(prod(*names, brands=brands), text, CFG)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)


# 9: decide


def test_matched_through_the_barcode():
    off = cand(
        "Jabuka",
        "openfoodfacts.org",
        source="off",
        dims=None,
        page_url=f"https://world.openfoodfacts.org/product/{CODE}",
    )
    decision = run(NEKTAR, off)
    assert isinstance(decision, Decision)
    assert (decision.decision, decision.reason) == ("matched", "barcode")
    assert decision.chosen is not None
    assert decision.chosen.status == "strong"


def test_matched_through_brand_size_and_variant():
    decision = run(PLAZMA, cand("Plazma keks 400g"))
    assert (decision.decision, decision.reason) == ("matched", "brand_size_variant")
    assert decision.chosen.candidate.title == "Plazma keks 400g"


def test_the_same_evidence_on_an_untrusted_site_is_only_uncertain():
    decision = run(PLAZMA, cand("Plazma keks 400g", "www.randomshop.rs"))
    assert (decision.decision, decision.reason) == ("uncertain", "tier_other")
    assert decision.chosen is not None


def test_a_missing_variant_makes_the_product_uncertain():
    decision = run(JOGURT_JAGODA, cand("Imlek jogurt 1l"))
    assert (decision.decision, decision.reason) == ("uncertain", "variant_missing")


def test_same_total_multipack_is_uncertain():
    jogurt = prod("Jogurt Moja kravica 4x125g", brands=("Moja kravica",))
    decision = run(jogurt, cand("Moja kravica jogurt 500 g"))
    assert (decision.decision, decision.reason) == ("uncertain", "size_same_total")


def test_a_strong_candidate_for_an_ambiguous_product_is_only_uncertain():
    decision = run(COLA_AMBIGUOUS, cand(f"Coca-Cola 0,5l {CODE}"))
    assert decision.chosen.status == "strong"
    assert (decision.decision, decision.reason) == ("uncertain", "product_size_ambiguous")
    assert "product_size_ambiguous" in decision.reasons


def test_a_product_without_size_is_never_matched_on_brand_and_name():
    product = prod("Plazma keks", brands=("Plazma",))
    decision = run(product, cand("Plazma keks 400g"))
    assert (decision.decision, decision.reason) == ("uncertain", "product_size_unknown")


def test_an_implausible_size_leaves_a_plausible_candidate_uncertain():
    decision = run(RED_BULL, cand("Red Bull energetski napitak 250ml"))
    assert (decision.decision, decision.reason) == ("uncertain", "product_size_implausible")


def test_a_product_without_brand_is_uncertain_even_with_name_and_size():
    decision = run(NO_BRAND, cand("Plazma keks lenjka 400g"))
    assert (decision.decision, decision.reason) == ("uncertain", "product_brand_unknown")


def test_a_barcode_match_stays_matched_when_the_size_is_unknown_and_flags_are_listed():
    decision = run(NO_SIZE_NO_BRAND, cand(f"Banane {CODE}", "www.example-market.rs"))
    assert (decision.decision, decision.reason) == ("matched", "barcode")
    assert set(decision.reasons) >= {"product_size_unknown", "product_brand_unknown"}


@pytest.mark.parametrize(
    ("product", "reasons", "expected"),
    [
        (PLAZMA, ("tier_other",), "tier_other"),
        (PLAZMA, ("tier_retailer",), "weak_evidence"),
        (PLAZMA, ("barcode_uncorroborated", "name_overlap_low"), "name_overlap_low"),
        (PLAZMA, ("name_overlap_low", "brand_missing"), "brand_missing"),
        (PLAZMA, ("brand_missing", "size_missing"), "size_missing"),
        (PLAZMA, ("size_missing", "size_same_total"), "size_same_total"),
        (PLAZMA, ("size_same_total", "variant_extra"), "variant_extra"),
        (PLAZMA, ("variant_extra", "variant_missing"), "variant_missing"),
        (NO_BRAND, ("variant_missing",), "product_brand_unknown"),
        (NO_SIZE_NO_BRAND, ("variant_missing",), "product_size_unknown"),
        (RED_BULL, ("variant_missing",), "product_size_implausible"),
        (COLA_AMBIGUOUS, ("product_size_unknown", "variant_missing"), "product_size_ambiguous"),
    ],
)
def test_uncertain_reason_follows_the_priority_list(product, reasons, expected):
    decision = decide(product, [scored("plausible", reasons)], CFG)
    assert decision.decision == "uncertain"
    assert decision.reason == expected


def test_the_best_non_rejected_candidate_in_ranked_order_is_chosen():
    rejected = scored("rejected", ("size_mismatch",), title="rejected")
    plausible = scored("plausible", ("tier_other",), title="plausible")
    strong = scored("strong", ("brand_match",), path="brand_size_variant", title="strong")
    decision = decide(PLAZMA, [rejected, plausible, strong], CFG)
    assert decision.chosen is plausible
    assert decision.decision == "uncertain"


def test_decision_reasons_start_with_flags_and_have_no_duplicates():
    best = scored(
        "plausible", ("product_brand_unknown", "tier_other", "tier_other", "size_missing")
    )
    decision = decide(NO_BRAND, [best], CFG)
    assert decision.reasons[0] == "product_brand_unknown"
    assert len(decision.reasons) == len(set(decision.reasons))
    assert {"tier_other", "size_missing"} <= set(decision.reasons)


def test_matched_decision_lists_product_flags_and_candidate_reasons():
    decision = decide(NO_BRAND, [scored("strong", ("barcode_in_title",), path="barcode")], CFG)
    assert decision.decision == "matched"
    assert decision.reasons == ("product_brand_unknown", "barcode_in_title")


def test_no_candidates_is_unmatched():
    decision = decide(PLAZMA, [], CFG)
    assert (decision.decision, decision.reason) == ("unmatched", "no_candidates")
    assert decision.chosen is None


def test_only_conflicting_candidates_leave_the_product_unmatched():
    decision = run(PLAZMA, cand("Plazma keks 300g"), cand("Plazma keks 600g"))
    assert (decision.decision, decision.reason) == ("unmatched", "only_conflicting")
    assert decision.chosen is None
    assert "size_mismatch" in decision.reasons
    assert list(decision.reasons) == sorted(set(decision.reasons))  # PLAZMA has no flags


def test_a_conflict_among_rejections_names_the_conflict():
    decision = run(PLAZMA, cand("Gume Michelin 400g"), cand("Plazma keks 300g"))
    assert (decision.decision, decision.reason) == ("unmatched", "only_conflicting")


def test_a_wrong_variant_alone_counts_as_a_conflict():
    decision = run(JOGURT_JAGODA, cand("Imlek jogurt malina 1l"))
    assert (decision.decision, decision.reason) == ("unmatched", "only_conflicting")
    assert "variant_conflict" in decision.reasons


def test_candidates_without_any_evidence_are_no_evidence():
    decision = run(
        PLAZMA, cand("Gume Michelin 400g"), cand("Servis guma 400g", "www.randomshop.rs")
    )
    assert (decision.decision, decision.reason) == ("unmatched", "no_evidence")
    assert decision.chosen is None


def test_a_tiny_image_with_no_evidence_is_no_evidence():
    decision = run(PLAZMA, cand("Gume Michelin 400g", dims=(100, 100)))
    assert (decision.decision, decision.reason) == ("unmatched", "no_evidence")
    assert {"image_too_small", "no_evidence"} <= set(decision.reasons)


@pytest.mark.parametrize(
    ("title", "domain", "dims", "rejection"),
    [
        ("Plazma keks 400g", "www.maxi.rs", (100, 100), "image_too_small"),
        ("Plazma keks 400g", "www.maxi.rs", (200, 1000), "image_extreme_aspect"),
        ("Plazma keks 400g", "www.instagram.com", (600, 600), "tier_blocked"),
    ],
)
def test_a_candidate_with_evidence_dropped_for_domain_or_image_is_only_unusable(
    title, domain, dims, rejection
):
    decision = run(PLAZMA, cand(title, domain, dims=dims))
    assert (decision.decision, decision.reason) == ("unmatched", "only_unusable")
    assert decision.chosen is None
    assert rejection in decision.reasons


def test_one_candidate_with_evidence_makes_it_only_unusable_not_no_evidence():
    decision = run(PLAZMA, cand("Gume Michelin 400g"), cand("Plazma keks 400g", dims=(100, 100)))
    assert (decision.decision, decision.reason) == ("unmatched", "only_unusable")


def test_a_conflict_beats_only_unusable():
    decision = run(PLAZMA, cand("Plazma keks 400g", dims=(100, 100)), cand("Plazma keks 300g"))
    assert (decision.decision, decision.reason) == ("unmatched", "only_conflicting")


def test_a_name_of_only_brand_and_size_can_be_matched():
    decision = run(COLA, cand("Coca-Cola 0,5l"))
    assert (decision.decision, decision.reason) == ("matched", "brand_size_variant")


def test_a_decision_is_always_one_of_the_three():
    for candidates in ([], [cand("Plazma keks 400g")], [cand("Plazma keks 300g")]):
        assert run(PLAZMA, *candidates).decision in DECISIONS


# 10: rank


def test_rank_puts_strong_then_plausible_then_rejected():
    rejected = cand("Plazma keks 300g")
    plausible = cand("Plazma keks 400g", "www.randomshop.rs")
    strong = cand("Plazma keks 400g")
    ranked = rank(PLAZMA, [rejected, plausible, strong], CFG)
    assert [s.status for s in ranked] == ["strong", "plausible", "rejected"]
    assert [s.candidate for s in ranked] == [strong, plausible, rejected]


def test_rank_orders_by_score_within_a_status():
    barcode = cand(f"Plazma keks 400g {CODE}", "www.randomshop.rs")
    plain = cand("Plazma keks 400g", "www.randomshop.rs")
    ranked = rank(PLAZMA, [plain, barcode], CFG)
    assert ranked[0].candidate is barcode  # strong through the barcode beats plausible
    assert ranked[0].status == "strong"


@pytest.mark.parametrize("flip", [False, True])
def test_rank_keeps_a_conflicting_copy_of_a_shared_image(flip):
    # Changed from "keeps the better copy": a picture that one page's text contradicts is
    # suspect for the other page too (spec2 S5).
    url = "https://img.example/shared.jpg"
    wrong = cand("Plazma keks 300g", image_url=url)
    right = cand("Plazma keks 400g", image_url=url)
    ranked = rank(PLAZMA, [right, wrong] if flip else [wrong, right], CFG)
    assert len(ranked) == 1
    assert ranked[0].candidate is wrong
    assert ranked[0].status == "rejected"


@pytest.mark.parametrize("flip", [False, True])
def test_rank_keeps_the_better_copy_of_a_shared_image_without_conflict(flip):
    url = "https://img.example/shared.jpg"
    blocked = cand("Plazma keks 400g", "www.instagram.com", image_url=url)
    right = cand("Plazma keks 400g", image_url=url)
    ranked = rank(PLAZMA, [right, blocked] if flip else [blocked, right], CFG)
    assert len(ranked) == 1
    assert ranked[0].candidate is right
    assert ranked[0].status == "strong"


@pytest.mark.parametrize("flip", [False, True])
def test_a_shared_image_with_a_wrong_variant_copy_leaves_the_product_only_conflicting(flip):
    url = "https://img.example/shared.jpg"
    wrong = cand("Imlek jogurt malina 1l", image_url=url)
    right = cand("Imlek jogurt jagoda 1l", image_url=url)
    decision = run(JOGURT_JAGODA, *([right, wrong] if flip else [wrong, right]))
    assert (decision.decision, decision.reason) == ("unmatched", "only_conflicting")


def test_rank_breaks_score_ties_by_source_order():
    kwargs = {"dims": None, "domain": "www.randomshop.rs"}
    by_text = cand("Plazma keks 400g", source="serper_text", **kwargs)
    by_barcode = cand("Plazma keks 400g", source="serper_barcode", **kwargs)
    by_off = cand("Plazma keks 400g", source="off", **kwargs)
    ranked = rank(PLAZMA, [by_text, by_barcode, by_off], CFG)
    assert len({s.score for s in ranked}) == 1
    assert [s.candidate.source for s in ranked] == ["off", "serper_barcode", "serper_text"]


def test_rank_prefers_the_earlier_result_of_the_same_source():
    second = cand("Plazma keks 400g", rank=2)
    first = cand("Plazma keks 400g", rank=1)
    ranked = rank(PLAZMA, [second, first], CFG)
    assert [s.candidate.rank for s in ranked] == [1, 2]


def test_rank_of_nothing_is_empty():
    assert rank(PLAZMA, [], CFG) == []


# 11: serialization


def test_as_dict_is_json_ready():
    result = score(PLAZMA, "Plazma keks 400g", page_url="https://www.maxi.rs/p/1")
    data = result.as_dict()
    json.dumps(data)
    assert data["status"] == "strong"
    assert data["path"] == "brand_size_variant"
    assert data["tier"] == "retailer"
    assert data["score"] == round(result.score, 2)
    assert list(data["reasons"]) == list(result.reasons)
    for field in ("source", "rank", "title", "image_url", "page_url", "domain", "width", "height"):
        assert data[field] == getattr(result.candidate, field)


def test_as_dict_of_a_rejected_candidate_with_unknown_fields():
    off = cand("Jabuka", "openfoodfacts.org", source="off", dims=None)
    data = score_candidate(PLAZMA, off, CFG).as_dict()
    assert data["path"] is None
    assert data["width"] is None
    json.dumps(data, ensure_ascii=False)


# Other products' barcodes and pictures that are no packshot

GTIN = "5900951301834"
WAFEL = prod("Wafel Grande 100g", brands=("Grande",), code=GTIN)
WAFEL_TITLE = f"Grande wafel 100g {GTIN}"
OFF_PACKSHOT = (
    "https://images.openfoodfacts.org/images/products/590/095/130/1834/front_sr.8.400.jpg"
)


@pytest.mark.parametrize(
    ("page_url", "image_url"),
    [
        (f"https://cenik.rs/p/{GTIN}", "https://cenik.rs/img/p/5900951301926.webp"),
        ("https://cenik.rs/p/5900951301926", "https://cenik.rs/img/slika.webp"),
        (None, "https://cenik.rs/img/5900951301926.jpg"),
        (
            f"https://cenik.rs/p/{GTIN}",
            "https://images.openfoodfacts.org/images/products/590/095/130/1926/front_sr.8.400.jpg",
        ),
    ],
)
def test_another_products_barcode_in_a_url_rejects_the_candidate(page_url, image_url):
    result = score(WAFEL, WAFEL_TITLE, "www.maxi.rs", page_url=page_url, image_url=image_url)
    assert "other_barcode" in result.reasons
    assert {"barcode_in_title", "brand_match", "size_match"} <= set(result.reasons)
    assert result.status == "rejected"
    assert result.path is None


@pytest.mark.parametrize(
    ("page_url", "image_url"),
    [
        (f"https://cenik.rs/p/{GTIN}", f"https://cenik.rs/img/p/{GTIN}.webp"),
        (f"https://cenik.rs/p/{GTIN}", OFF_PACKSHOT),
        (
            f"https://cenik.rs/p/{GTIN}",
            "https://cenik.rs/img/p/5900951301927.webp",
        ),  # bad check digit
        (
            f"https://cenik.rs/p/{GTIN}",
            "https://cenik.rs/img/p/59009513018340.webp",
        ),  # same code + 0
        (f"https://cenik.rs/p/{GTIN}?id=1234567", "https://cenik.rs/img/p/20261212.webp"),
    ],
)
def test_own_or_invalid_numbers_in_a_url_are_no_other_barcode(page_url, image_url):
    result = score(WAFEL, WAFEL_TITLE, "www.maxi.rs", page_url=page_url, image_url=image_url)
    assert "other_barcode" not in result.reasons
    assert result.status == "strong"


def test_only_candidates_naming_another_barcode_leave_the_product_only_conflicting():
    wrong = cand(
        WAFEL_TITLE,
        "www.maxi.rs",
        page_url=f"https://cenik.rs/p/{GTIN}",
        image_url="https://cenik.rs/img/p/5900951301926.webp",
    )
    decision = run(WAFEL, wrong)
    assert (decision.decision, decision.reason) == ("unmatched", "only_conflicting")
    assert "other_barcode" in decision.reasons


@pytest.mark.parametrize(
    "image_url",
    [
        "https://images.openfoodfacts.org/images/products/590/095/130/1834/nutrition_en.5.400.jpg",
        "https://images.openfoodfacts.org/images/products/590/095/130/1834/ingredients_sr.3.400.jpg",
        "https://images.openfoodfacts.org/images/products/590/095/130/1834/packaging_sr.4.400.jpg",
        "https://shop.rs/images/uskoro-fotografija-proizvoda.jpg",
        "https://shop.rs/media/og-image.png",
        "https://shop.rs/og/wafel-grande.png",
    ],
)
def test_an_image_that_is_no_packshot_is_rejected(image_url):
    result = score(WAFEL, WAFEL_TITLE, "www.maxi.rs", image_url=image_url)
    assert "image_not_packshot" in result.reasons
    assert result.status == "rejected"
    assert result.path is None


def test_an_open_food_facts_front_image_is_fine():
    result = score(WAFEL, WAFEL_TITLE, "www.maxi.rs", image_url=OFF_PACKSHOT)
    assert "image_not_packshot" not in result.reasons
    assert result.status == "strong"


def test_only_non_packshots_with_evidence_are_only_unusable():
    nutrition = cand(
        WAFEL_TITLE,
        "www.maxi.rs",
        image_url="https://images.openfoodfacts.org/images/products/590/095/130/1834/nutrition_en.5.400.jpg",
    )
    placeholder = cand(
        WAFEL_TITLE, "www.maxi.rs", image_url="https://shop.rs/uskoro-fotografija-proizvoda.jpg"
    )
    decision = run(WAFEL, nutrition, placeholder)
    assert (decision.decision, decision.reason) == ("unmatched", "only_unusable")
    assert "image_not_packshot" in decision.reasons


# Image file names that name another product or pack size


def shop_image(name):
    return f"https://cenoteka.rs/storage/products/{name}"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("heineken-0-5l-65550d3948694-151x300.jpg", PackSize(1, 500.0, "ml")),
        ("pepsi-2x1-5l-6616f9a65f528-174x300.jpg", PackSize(2, 1500.0, "ml")),
        ("sok-1-25l.png", PackSize(1, 1250.0, "ml")),
        ("kapsule-99-2g-664e5bf3c6c4f.jpg", PackSize(1, 99.2, "g")),
        ("pivo-0-33l.webp", PackSize(1, 330.0, "ml")),
        ("pivo-05l.jpg", PackSize(1, 500.0, "ml")),
        ("vino-075l.jpg", PackSize(1, 750.0, "ml")),
        ("Captains-Gin-07L.jpg", PackSize(1, 700.0, "ml")),
        ("sir-0200kg.jpg", PackSize(1, 200.0, "g")),
        ("SOK_1L.JPG", PackSize(1, 1000.0, "ml")),
        ("solevita-sok-330ml-cene.jpg", PackSize(1, 330.0, "ml")),
        ("gourmet-gold-govedina-85g-65554aa996f5a-300x300.jpg", PackSize(1, 85.0, "g")),
        ("coca%20cola%200%2C5l.png", PackSize(1, 500.0, "ml")),  # percent-decoded
        ("sok-0-5l.jpg?v=3&w=300", PackSize(1, 500.0, "ml")),  # the query is ignored
        ("sok-12-5kg.jpg", PackSize(1, 12500.0, "g")),
        # Only one or two digits before the separator make a decimal: these are "100% 1 l",
        # flour type T-400 and image ids.
        ("solevita-sok-pomorandza-100-1l-cene.jpg", PackSize(1, 1000.0, "ml")),
        ("brasno-t-400-1kg.jpg", PackSize(1, 1000.0, "g")),
        ("505105318_1l.jpg", PackSize(1, 1000.0, "ml")),
        ("150938-1L.jpg", PackSize(1, 1000.0, "ml")),
    ],
)
def test_image_name_text_reads_sizes(name, expected):
    assert parse_size(image_name_text(shop_image(name))) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://images.openfoodfacts.org/images/products/860/010/216/4734/front_sr.3.400.jpg",
        shop_image("65550d3948694.jpg"),
        shop_image("6af98a932e3b6-151x300.webp"),
        "https://cenoteka.rs/storage/products/",
    ],
)
def test_image_name_text_without_a_size(url):
    assert parse_size(image_name_text(url)) is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://x.rs/a/b/My_Photo-1.JPG", "My Photo 1"),
        ("https://x.rs/p/sok.webp?x=1", "sok"),
        ("https://x.rs/p/keks+plazma.jpeg", "keks plazma"),
        ("https://x.rs/p/keks.plazma.avif", "keks plazma"),
        ("https://x.rs/solevita/front.png#top", "front"),
        ("https://x.rs/p/Keks%20Plazma.gif", "Keks Plazma"),
    ],
)
def test_image_name_text_words(url, expected):
    assert image_name_text(url).split() == expected.split()


@pytest.mark.parametrize(
    ("product", "title", "image"),
    [
        (  # a juice titled right, the picture is a 330 ml pack
            prod("Sok Solevita pomorandza 1l", brands=("Solevita",)),
            "Solevita sok pomorandza 1l",
            "solevita-vocni-sok-pomorandza-sa-pulpom-330ml-cene.jpg",
        ),
        (  # 6 x 0,25 l against a single 0,5 l
            prod("Pivo Heineken 6x0,25l", brands=("Heineken",)),
            "Heineken pivo 6x0,25l",
            "heineken-0-5l-65550d3948694-151x300.jpg",
        ),
        (  # 4 x 85 g against a single pouch
            prod("Gourmet Gold 4x85g", brands=("Gourmet",)),
            "Gourmet Gold 4x85g",
            "gourmet-gold-govedina-85g-65554aa996f5a-300x300.jpg",
        ),
        (  # right size, other flavours
            prod("Jogurt breskva malina chia Balans+ 150g", brands=("Balans+",)),
            "Jogurt breskva malina chia Balans+,150g",
            "jogurt-imlek-balans-vanila-karamel-chia-150g-6af98a932e3b6.jpg",
        ),
        (
            prod("Tunjevina Rio Mare 4x65g", brands=("Rio Mare",)),
            "Rio Mare tunjevina 4x65g",
            "rio-mare-tunjevina-4x80g-65554aa996f5a.jpg",
        ),
    ],
)
def test_an_image_name_that_contradicts_the_record_rejects_the_candidate(product, title, image):
    result = score(product, title, "cenoteka.rs", image_url=shop_image(image))
    assert result.reasons.count("image_name_conflict") == 1
    assert result.status == "rejected"
    assert result.path is None


def test_a_marked_variant_in_the_image_name_conflicts_when_the_size_is_not_used():
    red_bull = prod("Energ.napitak classic Red Bull 0,355ml", brands=("Red Bull",))
    assert "product_size_implausible" in product_flags(red_bull, CFG)
    result = score(
        red_bull,
        "Red Bull energetski napitak classic 250ml",
        "cenoteka.rs",
        image_url=shop_image("red-bull-sugar-free-250ml.jpg"),
    )
    assert "image_name_conflict" in result.reasons
    assert not [r for r in result.reasons if r.startswith("size_")]
    assert result.status == "rejected"


@pytest.mark.parametrize(
    ("product", "title", "image"),
    [
        (
            prod("Pepsi 2x1,5l", brands=("Pepsi",)),
            "Pepsi 2x1,5l",
            "pepsi-2x1-5l-6616f9a65f528-174x300.jpg",
        ),
        (
            prod("Pivo Bertold bezalkoholno 0,5l", brands=("Bertold",)),
            "Bertold bezalkoholno pivo 0,5l",
            "pivo-bertold-bezalkoholno-0-5l-681b2b486882e.jpg",
        ),
        (
            prod("Captains Gin 0,7l", brands=("Captains",)),
            "Captains Gin 0,7l",
            "Captains-Gin-07L.jpg",
        ),
        (prod("Sir Trapist 200g", brands=("Sirela",)), "Sirela sir trapist 200g", "sir-0200kg.jpg"),
        (  # two sizes in the name, one of them is ours
            prod(
                "Kotanyi zacin C 250g+25g gratis", brands=("Kotanyi",), size=PackSize(1, 250.0, "g")
            ),
            "Kotanyi zacin C 250g",
            "zacin-c-250g-25g-gratis-65eb80ba0cea6.jpg",
        ),
        (
            prod("Lenor omeksivac orhideja 2x1,2l", brands=("Lenor",)),
            "Lenor omeksivac orhideja 2x1,2l",
            "lenor-orhideja-2x1-2l-65a3edd0af077.jpg",
        ),
        (
            prod("Nescafe Dolce Gusto espresso Milano 99,2g", brands=("Nescafe",)),
            "Nescafe Dolce Gusto espresso Milano 99,2g",
            "nescafe-dolce-gusto-kapsule-espresso-milano-99-2g-664e5bf3c6c4f.jpg",
        ),
        (  # the same total in grams is no conflict
            prod("Pirinac Riso Scotti Thai 4x125g", brands=("Riso Scotti",)),
            "Riso Scotti pirinac Thai 4x125g",
            "riso-scotti-thai-500g.jpg",
        ),
        (PLAZMA, "Plazma keks 400g", "65550d3948694.jpg"),  # a hash says nothing
        (PLAZMA, "Plazma keks 400g", "plazma-keks-10-kom.jpg"),  # another unit
        (PLAZMA, "Plazma keks 400g", "plazma-keks-250ml.jpg"),
        (PLAZMA, "Plazma keks 400g", "plazma-keks-lenjka.jpg"),  # no size
        (PLAZMA, "Plazma keks 400g", "plazma-keks-0-4kg.jpg"),
        (
            prod("Banane", brands=("Voce",)),
            "Voce banane",
            "voce-banane-1kg.jpg",
        ),  # no size to check
    ],
)
def test_an_image_name_that_fits_the_record_is_no_conflict(product, title, image):
    result = score(product, title, "cenoteka.rs", image_url=shop_image(image))
    assert "image_name_conflict" not in result.reasons
    assert result.status != "rejected"


def test_an_open_food_facts_front_image_has_no_image_name_conflict():
    result = score(WAFEL, WAFEL_TITLE, "www.maxi.rs", image_url=OFF_PACKSHOT)
    assert "image_name_conflict" not in result.reasons
    assert result.status == "strong"


def test_a_barcode_in_the_title_does_not_save_a_contradicting_image_name():
    result = score(
        prod("Pivo Heineken 6x0,25l", brands=("Heineken",)),
        f"Heineken pivo {CODE}",
        "cenoteka.rs",
        image_url=shop_image("heineken-0-5l-65550d3948694-151x300.jpg"),
    )
    assert {"barcode_in_title", "image_name_conflict"} <= set(result.reasons)
    assert result.status == "rejected"


def test_only_candidates_with_a_contradicting_image_name_leave_the_product_only_conflicting():
    heineken = prod("Pivo Heineken 6x0,25l", brands=("Heineken",))
    wrong = cand(
        "Heineken pivo 6x0,25l",
        "cenoteka.rs",
        image_url=shop_image("heineken-0-5l-65550d3948694-151x300.jpg"),
    )
    decision = run(heineken, wrong)
    assert (decision.decision, decision.reason) == ("unmatched", "only_conflicting")
    assert "image_name_conflict" in decision.reasons


def test_a_good_candidate_beats_one_with_a_contradicting_image_name():
    heineken = prod("Pivo Heineken 6x0,25l", brands=("Heineken",))
    wrong = cand(
        "Heineken pivo 6x0,25l",
        "cenoteka.rs",
        image_url=shop_image("heineken-0-5l-65550d3948694.jpg"),
    )
    right = cand(
        "Heineken pivo 6x0,25l", "cenoteka.rs", image_url=shop_image("heineken-6x0-25l-abc.jpg")
    )
    decision = run(heineken, wrong, right)
    assert decision.chosen.candidate is right
    assert decision.decision == "matched"


# --- Round 2 (spec2 S1-S11) ----------------------------------------------------------------------


def with_check_digit(first12):
    """A 13-digit GTIN from its first 12 digits (GS1 check digit)."""
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(first12))
    return first12 + str((10 - total % 10) % 10)


# S1: blocked domains and barcode generators

DANUBIUS = prod(
    "Brasno psenicno T-400 ostro Danubius 1kg", brands=("Danubius",), code="8601300046020"
)
NEDOSTAVKA_TITLE = "Danubius Psenicno brasno T-400 ostro 1kg 8601300046020: цена у ..."


def test_a_nedostavka_page_is_blocked_despite_the_right_barcode_in_its_title():
    result = score(
        DANUBIUS,
        NEDOSTAVKA_TITLE,
        "prices.nedostavka.net",
        image_url="https://img.nedostavka.net/67473a191430127912000b1d",
    )
    assert result.tier == "blocked"
    assert result.reasons[0] == "tier_blocked"
    assert "barcode_in_title" in result.reasons
    assert result.status == "rejected"


def test_a_blocked_page_with_evidence_is_only_unusable():
    page = cand(NEDOSTAVKA_TITLE, "prices.nedostavka.net")
    decision = run(DANUBIUS, page)
    assert (decision.decision, decision.reason) == ("unmatched", "only_unusable")


@pytest.mark.parametrize(
    "domain",
    ["prices.nedostavka.net", "daily.nedostavka.net", "nedostavka.net", "www.barcode-list.com"],
)
def test_newly_blocked_domains(domain):
    assert domain_tier(domain, (), CFG) == "blocked"


@pytest.mark.parametrize(
    "image_url",
    [
        "https://cenik.rs/barcodeImage.php?barcode=5900951301834",
        "https://cenik.rs/img/BARCODE-5900951301834.png",
        "https://cenik.rs/Barcode/5900951301834.gif",
    ],
)
def test_an_image_url_naming_a_barcode_is_no_packshot(image_url):
    result = score(WAFEL, WAFEL_TITLE, "www.maxi.rs", image_url=image_url)
    assert "image_not_packshot" in result.reasons
    assert result.status == "rejected"


# S2: image evidence and several pictures on one page

PAGE = "https://cenoteka.rs/p/wafel-grande-100g"
OPAQUE_IMAGES = (
    "https://cenoteka.rs/img/67473a191430127912000b1d",
    "https://cenoteka.rs/img/6af98a932e3b6.jpg",
    "https://cenoteka.rs/img/664e5bf3c6c4f.jpg",
)


def page_candidates(images, title=WAFEL_TITLE):
    return [cand(title, "cenoteka.rs", page_url=PAGE, image_url=url) for url in images]


@pytest.mark.parametrize(
    ("image_url", "expected"),
    [
        (f"https://cenoteka.rs/p/{GTIN}.webp", True),
        (f"https://cenoteka.rs/p/{GTIN}.webp?v=3", True),
        (OFF_PACKSHOT, True),  # the digits of an Open Food Facts image path
        ("https://cenoteka.rs/img/664e5bf3c6c4f.jpg", False),
        ("https://cenoteka.rs/img/59009513018340.jpg", False),  # a longer digit run
        ("https://cenoteka.rs/img/18340.jpg", False),
        ("https://cenoteka.rs/p/5900951301926.webp", False),  # another product's
    ],
)
def test_image_has_barcode(image_url, expected):
    result = score(WAFEL, WAFEL_TITLE, "cenoteka.rs", image_url=image_url)
    assert ("image_has_barcode" in result.reasons) is expected


def test_image_has_barcode_accepts_the_spellings_of_barcode_evidence():
    upc = prod("Wafel Grande 100g", brands=("Grande",), code="0012345678905")
    result = score(upc, "Grande wafel 100g", image_url="https://cenoteka.rs/p/012345678905.jpg")
    assert "image_has_barcode" in result.reasons
    ean8 = prod("Coca Cola 0,33l", brands=("Coca Cola",), code="54491472")
    result = score(ean8, "Coca-Cola 0,33l", image_url="https://cenoteka.rs/p/0000054491472.jpg")
    assert "image_has_barcode" in result.reasons


def test_a_barcode_in_the_image_url_is_barcode_evidence_for_the_barcode_path():
    result = score(
        WAFEL,
        "Neki naslov bez broja",
        "www.example-market.rs",
        image_url=f"https://shop.example/p/{GTIN}.webp",
    )
    assert "image_has_barcode" in result.reasons
    assert result.status == "strong"
    assert result.path == "barcode"


def test_an_ean8_in_the_image_url_needs_the_same_corroboration():
    cola = prod("Coca Cola 0,33l", brands=("Coca Cola",), code="54491472")
    corroborated = score(
        cola,
        "Coca-Cola 0,33l",
        "www.example-market.rs",
        image_url="https://shop.example/p/54491472.webp",
    )
    assert corroborated.path == "barcode"
    part = prod("Plazma keks 400g", brands=("Plazma",), code="20966614")
    bare = score(
        part,
        "Volvo Rubber Hose",
        "www.ebay.com",
        image_url="https://shop.example/p/20966614.webp",
    )
    assert bare.status == "rejected"
    assert bare.path is None
    assert "no_evidence" in bare.reasons


BERTOLD = prod("Pivo Bertold bezalkoholno 0,5l", brands=("Bertold",))


@pytest.mark.parametrize(
    ("product", "image", "expected"),
    [
        (BERTOLD, "pivo-bertold-bezalkoholno-0-5l-681b2b486882e.jpg", True),  # the brand
        (BERTOLD, "BERTOLD-lager.jpg", False),  # "lager" is neither in the title nor the record
        (
            prod("Pivo Zajecarsko svetlo 0,5l"),
            "zajecarsko-pivo-svetlo-0-5l.jpg",
            True,
        ),  # name words
        (BERTOLD, "heineken-lager-0-5l.jpg", False),
        (BERTOLD, "681b2b486882e.jpg", False),
        (BERTOLD, "front_sr.3.400.jpg", False),
    ],
)
def test_image_name_match(product, image, expected):
    result = score(
        product, "Bertold pivo bezalkoholno 0,5l", "cenoteka.rs", image_url=shop_image(image)
    )
    assert ("image_name_match" in result.reasons) is expected


def test_several_opaque_images_on_one_page_are_none_strong_on_the_pages_barcode():
    ranked = rank(WAFEL, page_candidates(OPAQUE_IMAGES), CFG)
    assert len(ranked) == 3
    for scored_candidate in ranked:
        assert "several_images_on_page" in scored_candidate.reasons
        assert scored_candidate.status == "plausible"
        assert scored_candidate.path is None


def test_several_opaque_images_without_a_barcode_title_are_none_strong_either():
    ranked = rank(WAFEL, page_candidates(OPAQUE_IMAGES[:2], "Grande wafel 100g"), CFG)
    assert [s.status for s in ranked] == ["plausible", "plausible"]
    assert all("several_images_on_page" in s.reasons for s in ranked)


@pytest.mark.parametrize(
    "evidence_image",
    [
        f"https://cenoteka.rs/img/{GTIN}.jpg",
        "https://cenoteka.rs/img/grande-wafel-100g-abc123.jpg",
    ],
)
def test_the_image_that_carries_the_evidence_stays_strong_among_several(evidence_image):
    ranked = rank(WAFEL, page_candidates([*OPAQUE_IMAGES[:2], evidence_image]), CFG)
    strong = [s for s in ranked if s.status == "strong"]
    assert [s.candidate.image_url for s in strong] == [evidence_image]
    assert ranked[0] is strong[0]
    assert "several_images_on_page" not in strong[0].reasons
    others = [s for s in ranked if s is not strong[0]]
    assert all("several_images_on_page" in s.reasons for s in others)


def test_a_single_opaque_image_on_a_page_stays_strong():
    ranked = rank(WAFEL, page_candidates(OPAQUE_IMAGES[:1]), CFG)
    assert ranked[0].status == "strong"
    assert "several_images_on_page" not in ranked[0].reasons


def test_candidates_on_different_pages_or_without_a_page_do_not_group():
    pages = [
        cand(WAFEL_TITLE, "cenoteka.rs", page_url=f"{PAGE}-{i}", image_url=url)
        for i, url in enumerate(OPAQUE_IMAGES)
    ]
    nameless = [cand(WAFEL_TITLE, "cenoteka.rs", image_url=url) for url in OPAQUE_IMAGES]
    for candidates in (pages, nameless):
        ranked = rank(WAFEL, candidates, CFG)
        assert all(s.status == "strong" for s in ranked)
        assert not any("several_images_on_page" in s.reasons for s in ranked)


def test_the_same_image_twice_on_a_page_is_one_image():
    twice = page_candidates([OPAQUE_IMAGES[0], OPAQUE_IMAGES[0]])
    ranked = rank(WAFEL, twice, CFG)
    assert len(ranked) == 1
    assert ranked[0].status == "strong"


def test_page_images_is_a_keyword_of_score_candidate():
    opaque = cand(WAFEL_TITLE, "cenoteka.rs", page_url=PAGE, image_url=OPAQUE_IMAGES[0])
    alone = score_candidate(WAFEL, opaque, CFG)
    among = score_candidate(WAFEL, opaque, CFG, page_images=3)
    assert "several_images_on_page" not in alone.reasons
    assert alone.status == "strong"
    assert "several_images_on_page" in among.reasons
    assert among.status == "plausible"
    named = cand(
        WAFEL_TITLE, "cenoteka.rs", page_url=PAGE, image_url=shop_image("grande-wafel-100g.jpg")
    )
    assert score_candidate(WAFEL, named, CFG, page_images=3).status == "strong"


def test_several_images_do_not_rescue_a_rejected_candidate():
    wrong = cand("Grande wafel 300g", "cenoteka.rs", page_url=PAGE, image_url=OPAQUE_IMAGES[0])
    result = score_candidate(WAFEL, wrong, CFG, page_images=2)
    assert result.status == "rejected"


def test_a_page_with_only_opaque_images_leaves_the_product_uncertain():
    decision = run(WAFEL, *page_candidates(OPAQUE_IMAGES))
    assert (decision.decision, decision.reason) == ("uncertain", "several_images_on_page")


@pytest.mark.parametrize(
    ("reasons", "expected"),
    [
        (("several_images_on_page", "size_same_total"), "several_images_on_page"),
        (("several_images_on_page", "size_missing", "tier_other"), "several_images_on_page"),
        (("variant_extra", "several_images_on_page"), "variant_extra"),
        (("variant_missing", "several_images_on_page"), "variant_missing"),
    ],
)
def test_several_images_come_right_after_variant_extra_in_the_priority_list(reasons, expected):
    decision = decide(PLAZMA, [scored("plausible", reasons)], CFG)
    assert decision.reason == expected


# S3: brand sites need the whole label


@pytest.mark.parametrize(
    ("domain", "brands", "tier"),
    [
        ("kotanyi-shop.rs", ("Kotanyi",), "brand"),
        ("shop-kotanyi.rs", ("Kotanyi",), "brand"),
        ("shop.kotanyi.com", ("Kotanyi",), "brand"),
        ("nevena-promo.rs", ("Nevena",), "brand"),
        ("oldspice.com", ("Old Spice",), "brand"),
        ("veganshop.rs", ("Vega",), "other"),
        ("gemma.it", ("Emma",), "other"),
        ("jelena-shop.rs", ("Jelen",), "other"),
        ("efficient-living.com", ("Cien",), "other"),
        ("maximarket.ro", ("Maxi",), "other"),
        ("nevenashop.rs", ("Nevena",), "other"),
        ("kotanyi-shop.rs", ("Kotan",), "other"),
    ],
)
def test_a_brand_site_is_named_exactly_like_the_brand(domain, brands, tier):
    assert domain_tier(domain, brands, CFG) == tier


# S4: a pack count anywhere in the title


@pytest.mark.parametrize(
    ("product", "title"),
    [
        (prod("Pivo Heineken 0,5l", brands=("Heineken",)), "Heineken pivo 6x0,5l limenka 0,5l"),
        (prod("Pivo Heineken 0,5l", brands=("Heineken",)), "Heineken pivo 0,5l 6x0,5l"),
    ],
)
def test_a_multipack_anywhere_in_the_title_rejects_a_single_pack(product, title):
    result = score(product, title)
    assert result.reasons.count("pack_count_mismatch") == 1
    assert result.status == "rejected"


@pytest.mark.parametrize(
    ("product", "title"),
    [
        (
            prod("Pirinac Riso Scotti Thai 500g", brands=("Riso Scotti",)),
            "Riso Scotti pirinac Thai 500g 4x125g",
        ),
        (
            prod("Kotanyi zacin C 250g", brands=("Kotanyi",)),
            "Kotanyi zacin C 250g+25g gratis",
        ),
    ],
)
def test_other_sizes_in_the_title_are_no_pack_count_conflict(product, title):
    result = score(product, title)
    assert "pack_count_mismatch" not in result.reasons
    assert result.status != "rejected"


def test_a_multipack_title_may_also_name_its_units():
    # "limenka 0,5l" describes each can of the six-pack: no conflict for the six-pack.
    result = score(JELEN_SIX, "Jelen pivo 6x0,5l limenka 0,5l")
    assert "size_match" in result.reasons
    assert "pack_count_mismatch" not in result.reasons
    assert result.status != "rejected"


def test_a_pack_count_mismatch_is_reported_once():
    result = score(PLAZMA, "Plazma keks 2x400g 3x400g")
    assert result.reasons.count("pack_count_mismatch") == 1
    heineken = prod("Pivo Heineken 0,5l", brands=("Heineken",))
    result = score(heineken, "Heineken 6x0,5l 12x0,5l 0,5l")
    assert result.reasons.count("pack_count_mismatch") == 1


# S6: image URLs that cannot be fetched


@pytest.mark.parametrize(
    "image_url",
    [
        "x-raw-image:///4f3a9c0b7d",
        "data:image/png;base64,iVBORw0KGgo=",
        "ftp://shop.example/p/wafel.jpg",
        "",
        "   ",
    ],
)
def test_an_image_url_that_is_not_http_is_unusable(image_url):
    candidate = replace(cand(WAFEL_TITLE, "www.maxi.rs"), image_url=image_url)
    result = score_candidate(WAFEL, candidate, CFG)
    assert "image_url_unusable" in result.reasons
    assert "image_url_unusable" == next(r for r in result.reasons if r.startswith("image_"))
    assert result.status == "rejected"
    assert result.path is None


def test_an_unusable_image_url_with_evidence_is_only_unusable():
    candidate = replace(cand(WAFEL_TITLE, "www.maxi.rs"), image_url="x-raw-image:///4f3a9c")
    decision = decide(WAFEL, rank(WAFEL, [candidate], CFG), CFG)
    assert (decision.decision, decision.reason) == ("unmatched", "only_unusable")
    assert "image_url_unusable" in decision.reasons


def test_http_and_https_image_urls_are_usable():
    for scheme in ("http", "https", "HTTPS"):
        result = score(WAFEL, WAFEL_TITLE, "www.maxi.rs", image_url=f"{scheme}://cdn.example/w.jpg")
        assert "image_url_unusable" not in result.reasons


# S7: timestamps in image paths are no barcodes


@pytest.mark.parametrize("prefix", ["140", "169", "195", "199"])
def test_a_timestamp_like_number_is_not_another_barcode(prefix):
    number = with_check_digit(prefix + "530028129")
    assert len(number) == 13
    for field in ("image_url", "page_url"):
        url = f"https://www.maxi.rs/images/products/{number}/front.jpg"
        result = score(WAFEL, WAFEL_TITLE, "www.maxi.rs", **{field: url})
        assert "other_barcode" not in result.reasons


@pytest.mark.parametrize("prefix", ["130", "200", "590", "860", "400"])
def test_a_valid_number_outside_the_unissued_prefixes_is_still_another_barcode(prefix):
    number = with_check_digit(prefix + "530028129")
    url = f"https://www.maxi.rs/images/products/{number}/front.jpg"
    result = score(WAFEL, WAFEL_TITLE, "www.maxi.rs", image_url=url)
    assert "other_barcode" in result.reasons
    assert result.status == "rejected"


# S8: the brand's own site name is evidence there


def test_the_brand_in_the_site_name_counts_on_the_brands_own_site():
    mirodjija = prod("Mirodjija Kotanyi 11g", brands=("Kotanyi",))
    result = score(mirodjija, "Mirodjija 11g | Kotanyi", "kotanyi.com")
    assert result.tier == "brand"
    assert "brand_match" in result.reasons
    assert result.status == "strong"


def test_the_site_name_is_still_no_brand_evidence_elsewhere():
    mirodjija = prod("Mirodjija Kotanyi 11g", brands=("Kotanyi",))
    result = score(mirodjija, "Mirodjija 11g | Kotanyi", "www.maxi.rs")
    assert result.tier == "retailer"
    assert "brand_match" in result.reasons  # the last part is not the site's name: kept as is


def test_the_shops_own_name_is_no_brand_match_outside_brand_sites():
    # The full-title look on brand sites must not bring back the shop name cut on a retailer.
    maxi_label = prod("Mirodjija Kotanyi 11g", brands=("Maxi",))
    result = score(maxi_label, "Kotanyi | Mirodjija Kotanyi 11g | Maxi", "www.maxi.rs")
    assert result.tier == "retailer"
    assert "brand_match" not in result.reasons


# S10: slug decimals have a fraction of one or two digits


@pytest.mark.parametrize(
    ("name", "sizes"),
    [
        ("sok-6-330ml-65550d3948.jpg", [PackSize(1, 330.0, "ml")]),
        ("kafa-12-100g.jpg", [PackSize(1, 100.0, "g")]),
        ("kafa-9-200g.jpg", [PackSize(1, 200.0, "g")]),
        ("heineken-0-5l.jpg", [PackSize(1, 500.0, "ml")]),
        ("sok-1-25l.jpg", [PackSize(1, 1250.0, "ml")]),
        ("pepsi-2x1-5l.jpg", [PackSize(2, 1500.0, "ml")]),
        ("kapsule-99-2g.jpg", [PackSize(1, 99.2, "g")]),
    ],
)
def test_slug_decimals_have_a_fraction_of_one_or_two_digits(name, sizes):
    assert find_sizes(image_name_text(shop_image(name))) == sizes


# S11: the thresholds come from the config


def test_min_name_word_chars_comes_from_the_config():
    keks = prod("Ovs keks")
    assert name_overlap(keks, "keks", CFG) == pytest.approx(0.5)  # "ovs" counts at 3 characters
    assert name_overlap(keks, "keks", replace(CFG, min_name_word_chars=4)) == pytest.approx(1.0)


def test_min_shared_prefix_comes_from_the_config():
    vanila = prod("Puding vanila")
    assert name_overlap(vanila, "Puding vanile", CFG) == pytest.approx(1.0)
    strict = replace(CFG, min_shared_prefix=6)
    assert name_overlap(vanila, "Puding vanile", strict) == pytest.approx(0.5)


def test_min_brand_site_chars_comes_from_the_config():
    assert domain_tier("jana.rs", ("Jana",), CFG) == "brand"
    assert domain_tier("jana.rs", ("Jana",), replace(CFG, min_brand_site_chars=5)) == "other"
    assert domain_tier("fox.rs", ("Fox",), replace(CFG, min_brand_site_chars=3)) == "brand"


# A file name ties the picture to the product only when it adds no word that the page title and
# the product record lack: on a page with several pictures, "nivea-men-creme.jpg" is another
# Nivea product.


@pytest.mark.parametrize(
    ("product", "title", "image"),
    [
        (
            prod("Krema Nivea Soft 200ml", brands=("Nivea",)),
            "Nivea Soft krema 200ml",
            "nivea-men-creme.jpg",
        ),
        (prod("Čips slani MK16 150g"), "Čips slani 150g", "cips-paprika-150g.jpg"),
        (
            prod("Mleko 2,8% 1l Imlek", brands=("Imlek",)),
            "Imlek mleko 2,8% 1l",
            "mleko-moja-kravica.jpg",
        ),
        (
            prod("Vl.hrana riblji izbor Whiskas 4x85g", brands=("Whiskas",)),
            "Whiskas riblji izbor 4x85g",
            "whiskas-izbor-zivine-4x85g.jpg",
        ),
    ],
)
def test_an_image_name_with_a_word_the_title_and_record_lack_is_no_evidence(product, title, image):
    result = score(product, title, "cenoteka.rs", image_url=shop_image(image))
    assert "image_name_match" not in result.reasons


@pytest.mark.parametrize(
    ("title", "image"),
    [
        (
            "Bertold pivo bezalkoholno 0,5l",
            "pivo-bertold-bezalkoholno-0-5l-681b2b486882e-300x300.jpg",
        ),
        ("Bertold pivo bezalkoholno 0,5l", "bertold-bezalkoholno-cena.jpg"),
        ("Bertold bezalkoholno 0,5l", "pivo-bertold-bezalkoholno.jpg"),  # "pivo" is in the record
    ],
)
def test_hashes_thumbnail_sizes_and_record_words_in_an_image_name_are_no_extra_words(title, image):
    result = score(BERTOLD, title, "cenoteka.rs", image_url=shop_image(image))
    assert "image_name_match" in result.reasons


def test_a_carousel_picture_named_like_another_variant_is_not_strong():
    whiskas = prod("Vl.hrana riblji izbor Whiskas 4x85g", brands=("Whiskas",), code=GTIN)
    title = f"Whiskas riblji izbor 4x85g {GTIN}"
    images = [shop_image("whiskas-izbor-zivine-4x85g.jpg"), OPAQUE_IMAGES[0]]
    ranked = rank(whiskas, page_candidates(images, title), CFG)
    assert all(s.status != "strong" for s in ranked)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("mleko-pilos-2-8-mm-1l.jpg", "mleko pilos 2,8% mm 1l"),
        ("jogurt_3_2_mm_1kg.jpg", "jogurt 3,2% mm 1kg"),
    ],
)
def test_image_name_text_reads_a_fat_percent_slug(name, expected):
    assert image_name_text(shop_image(name)) == expected


def test_a_fat_percent_in_the_image_name_conflicts_with_the_record():
    zdravo = prod("Mleko Zdravo 2% 1l", brands=("Zdravo",))
    image = shop_image("mleko-pilos-2-8-mm-1l.jpg")
    result = score(zdravo, "Zdravo mleko 2% 1l", "cenoteka.rs", image_url=image)
    assert "image_name_conflict" in result.reasons
    assert result.status == "rejected"


def test_google_tracking_parameters_do_not_split_a_page():
    pages = [f"{PAGE}?srsltid=AfmBOoq1", f"{PAGE}?srsltid=AfmBOoq2#reviews"]
    candidates = [
        cand(WAFEL_TITLE, "cenoteka.rs", page_url=page, image_url=url)
        for page, url in zip(pages, OPAQUE_IMAGES, strict=False)
    ]
    ranked = rank(WAFEL, candidates, CFG)
    assert all("several_images_on_page" in s.reasons for s in ranked)


def test_other_query_parameters_still_make_different_pages():
    pages = [f"{PAGE}?id=1", f"{PAGE}?id=2"]
    candidates = [
        cand(WAFEL_TITLE, "cenoteka.rs", page_url=page, image_url=url)
        for page, url in zip(pages, OPAQUE_IMAGES, strict=False)
    ]
    ranked = rank(WAFEL, candidates, CFG)
    assert not any("several_images_on_page" in s.reasons for s in ranked)


@pytest.mark.parametrize(
    ("domain", "image_url", "reason"),
    [
        ("www.ean-search.org", f"https://www.ean-search.org/ean13/{GTIN}.png", "tier_blocked"),
        (
            "bwipjs-api.metafloor.com",
            f"https://bwipjs-api.metafloor.com/?bcid=ean13&text={GTIN}",
            "image_not_packshot",
        ),
    ],
)
def test_pictures_of_the_barcode_itself_are_unusable(domain, image_url, reason):
    result = score(WAFEL, WAFEL_TITLE, domain, image_url=image_url)
    assert reason in result.reasons
    assert result.status == "rejected"


def test_a_malformed_page_link_does_not_stop_the_ranking():
    candidates = [
        cand(WAFEL_TITLE, "cenoteka.rs", page_url="http://[bad", image_url=url)
        for url in OPAQUE_IMAGES[:2]
    ]
    ranked = rank(WAFEL, candidates, CFG)
    assert all("several_images_on_page" in s.reasons for s in ranked)


# --- A barcode does not override a title that contradicts the record's variant words -----------

NEVENA = prod("Vlazne baby maram.Water 99% 72/1 Nevena", brands=("Nevena",), code="8600060111641")
PEDIGREE = prod("Vl.hrana mesani.izbor Pedigree 4x100g", brands=("Pedigree",), code="5900951319679")
AIR_WICK = prod(
    "Osv.vaz.Air Wick FM lavend.refill 250ml", brands=("Air Wick",), code="5999109542069"
)
TIKVES = prod("Vino Chardonnay classic 0.75l", brands=("Tikves",), code="8600123456789")
GOLDEN_SUN = prod("Pirinač dugog zrna MK10 1kg", brands=("Golden Sun",), code="4056489508649")
JAGODA_KEKS = prod("Keks jagoda 400g", brands=("Plazma",))
GENERA = prod("Sapun tec.Mus.Bianco dispanzer Genera 1l", brands=("Genera",), code="8600123456796")

NEVENA_PAGE = (
    "NEVENA B.VL.MAR.ROZE 72/1 Baby vlažne maramice | Kvantalux",
    "www.kvantalux.rs",
)
PEDIGREE_PAGE = (
    "Mars Hrana za Pse Pedigree Adult Piletina i Jagnjetina 400 g – akcija  249,99 din",
    "mojakorpa.rs",
)
AIR_WICK_PAGE = ("Air Wick Freshmatic Sandelwood & Vanilla Refill 250ml – Mira Mart", "miramart.rs")


def barcode_cand(product, title, domain, **kwargs):
    return cand(
        title,
        domain,
        image_url=f"https://img.example/{product.code}-{next(_image_ids)}.jpg",
        **kwargs,
    )


@pytest.mark.parametrize(
    "product, page",
    [(NEVENA, NEVENA_PAGE), (PEDIGREE, PEDIGREE_PAGE), (AIR_WICK, AIR_WICK_PAGE)],
)
def test_a_barcode_candidate_missing_and_adding_variants_is_only_plausible(product, page):
    result = score_candidate(product, barcode_cand(product, *page), CFG)
    assert {"image_has_barcode", "variant_missing", "variant_extra"} <= set(result.reasons)
    reasons = result.reasons
    assert reasons[reasons.index("variant_extra") + 1] == "barcode_variant_conflict"
    assert result.status == "plausible"
    assert result.path is None
    assert "barcode_variant_conflict" not in REJECTION_CODES


@pytest.mark.parametrize(
    "product, title, domain",
    [
        (
            TIKVES,
            "Sinagoga Web Market :: Xxx Vino Chardonnay Classic Belo 0.75l (6) Tikves",
            "www.example-market.rs",
        ),  # extra only: the product names no variant
        (
            GOLDEN_SUN,
            "long grain white rice Golden Sun (Lidl) 1 кг",
            "world.openfoodfacts.org",
        ),  # extra only: the product names no variant
        (
            GENERA,
            "Genera tečni sapun Muschio Bianco dopuna 1000 ml | Lilly Drogerie OnLine",
            "www.lilly.rs",
        ),  # extra only: white matched, musk extra, nothing missing
        (JAGODA_KEKS, "Plazma keks 400g", "www.example-market.rs"),  # missing only
    ],
)
def test_a_barcode_candidate_with_extra_or_missing_variants_only_stays_strong(
    product, title, domain
):
    result = score_candidate(product, barcode_cand(product, title, domain), CFG)
    assert "barcode_variant_conflict" not in result.reasons
    assert (result.status, result.path) == ("strong", "barcode")


def test_a_mix_product_against_a_barcode_title_naming_one_variant_is_a_conflict():
    product = prod("Bombone Tic Tac Mix 18g", brands=("Tic Tac",))
    result = score_candidate(
        product, barcode_cand(product, "Tic Tac Mint 18g", "www.example-market.rs"), CFG
    )
    assert {"variant_missing", "variant_extra", "barcode_variant_conflict"} <= set(result.reasons)
    assert (result.status, result.path) == ("plausible", None)


def test_a_mix_in_the_title_when_the_product_names_no_variant_is_only_extra():
    product = prod("Keks 400g", brands=("Plazma",))
    result = score_candidate(
        product, barcode_cand(product, "Plazma keks Mix 400g", "www.example-market.rs"), CFG
    )
    assert "variant_extra" in result.reasons
    assert "variant_missing" not in result.reasons
    assert "barcode_variant_conflict" not in result.reasons
    assert (result.status, result.path) == ("strong", "barcode")


def test_without_barcode_evidence_there_is_no_barcode_variant_conflict():
    result = score(NEVENA, NEVENA_PAGE[0], NEVENA_PAGE[1])
    assert {"variant_missing", "variant_extra"} <= set(result.reasons)
    assert "barcode_variant_conflict" not in result.reasons


def test_a_barcode_variant_conflict_blocks_the_match_even_next_to_a_strong_candidate():
    clean = cand(
        "Supermarketi Plitvice. Proizvodi označeni s '8600060111641'",
        "www.example-market.rs",
        page_url="https://plitvice.example/8600060111641",
    )
    doubtful = barcode_cand(NEVENA, *NEVENA_PAGE)
    ranked = rank(NEVENA, [clean, doubtful], CFG)
    assert ranked[0].status == "strong"
    decision = decide(NEVENA, ranked, CFG)
    assert decision.decision == "uncertain"
    assert decision.reason == "barcode_variant_conflict"
    assert "barcode_variant_conflict" in decision.reasons
    assert decision.chosen is ranked[0]


def test_the_barcode_variant_conflict_comes_before_product_flags():
    product = prod("Vlazne baby maram.Water 99% 72/1", code="8600060111641")
    doubtful = barcode_cand(product, *NEVENA_PAGE)
    decision = run(product, doubtful)
    assert "product_brand_unknown" in decision.reasons
    assert decision.reason == "barcode_variant_conflict"


def test_a_rejected_candidate_with_the_conflict_does_not_demote_the_product():
    clean = cand(
        "Supermarketi Plitvice. Proizvodi označeni s '8600060111641'",
        "www.example-market.rs",
        page_url="https://plitvice.example/8600060111641",
    )
    rejected = barcode_cand(NEVENA, *NEVENA_PAGE, dims=(50, 50))
    scored_rejected = score_candidate(NEVENA, rejected, CFG)
    assert scored_rejected.status == "rejected"
    assert "barcode_variant_conflict" in scored_rejected.reasons
    decision = run(NEVENA, clean, rejected)
    assert (decision.decision, decision.reason) == ("matched", "barcode")


def test_rank_keeps_the_copy_with_a_barcode_variant_conflict_of_one_image():
    url = "https://img.example/shared.jpg"
    clean = cand(
        "Supermarketi Plitvice. Proizvodi označeni s '8600060111641'",
        "www.example-market.rs",
        image_url=url,
    )
    doubtful = cand(*NEVENA_PAGE, image_url=url, page_url="https://kvantalux.example/8600060111641")
    for order in ([clean, doubtful], [doubtful, clean]):
        ranked = rank(NEVENA, order, CFG)
        assert len(ranked) == 1
        assert "barcode_variant_conflict" in ranked[0].reasons


def test_rank_prefers_a_conflict_code_copy_over_a_barcode_variant_conflict_copy():
    url = "https://img.example/shared2.jpg"
    wrong_size = cand(f"Plazma keks 300g {CODE}", "www.example-market.rs", image_url=url)
    doubtful = cand("Plazma keks jagoda", "www.example-market.rs", image_url=url)
    ranked = rank(PLAZMA, [doubtful, wrong_size], CFG)
    assert len(ranked) == 1
    assert "size_mismatch" in ranked[0].reasons
