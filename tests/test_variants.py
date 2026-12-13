"""Variant concepts: real product names and result titles, plus the words that must not match."""

import pytest

from barcode_image_matcher.variants import VariantCheck, compare_variants, variant_concepts


@pytest.mark.parametrize(
    ("text", "ignore", "expected"),
    [
        ("Nektar jabuka Family Nectar 1l", ("Family",), {"flavour:apple"}),
        ("Ratluk sa ukusom vanile MK18 500g", ("Mister Choc",), {"flavour:vanilla"}),
        ("Adriatikos beli sir (OM 500g)/MK6 550g", ("Pilos",), {"colour:white"}),
        ("WC osvezivac Domestos Limun 2X50g", ("Domestos",), {"flavour:lemon"}),
        ("Bombone Tic Tac Mint 54g", ("Tic Tac",), {"flavour:mint"}),
        ("Ovsena kasa cokolada Boom Box 60g", ("Boom Box",), {"flavour:chocolate"}),
        ("Biskvit Makaruns borovnica Le Tarti 60g", (), {"flavour:blueberry"}),
        ("Preliv za pse jagnjet.zele Moksi 4x100g", ("Moksi",), {"meat:lamb"}),
        (
            "Kupka Felce Azzurra beli mosus 650ml",
            ("Felce Azzurra",),
            {"colour:white", "scent:musk"},
        ),
        ("Hrana za macke Gourmet govedina 4x85g", ("Gourmet",), {"meat:beef"}),
        ("Sladoled štapić jagoda krisp MK9 6x100ml", ("Bon Gelati",), {"flavour:strawberry"}),
        ("Vino belo Malvazija Istarska Pilato0,75l", (), {"colour:white"}),
        ("Pileća viršla MK10 1kg", (), {"meat:chicken"}),
        ("Omeksivac Lenor Gold Orchid 2x1,2l/118pr", ("Lenor",), {"scent:orchid"}),
        ("Pivo bezalkoholno Bertold 0,5l", ("Bertold",), {"diet:alcohol_free"}),
        ("Vino crvenoTriada Budimir 0.75l", ("Budimir",), {"colour:red"}),
        ("Tuna steak MK10 250g", ("Ocean Sea",), {"meat:tuna"}),
        ("Vino crv.Caber.Sauv. L. Eschenauer 0.75l", (), {"colour:red"}),
        (
            "Vocni pire bio jab/slj/jag/vis.NP 90g",
            ("Nature's Promise",),
            {"flavour:apple", "flavour:plum", "flavour:strawberry", "flavour:cherry"},
        ),
        (
            "Ovsena kasa jagoda i cia Fun&Fit 60g",
            ("Fun&Fit",),
            {"flavour:strawberry", "flavour:chia"},
        ),
        ("Burbon Vanila ar.secer 5+1gratis (6x10g)", ("Dr Oetker",), {"flavour:vanilla"}),
        ("Osv.vaz.Air Wick FM lavend.refill 250ml", ("Air Wick",), {"scent:lavender"}),
        ("Pasta sos bosiljak NP BIO 340g", (), {"flavour:basil"}),
        (
            "Slad.stapic pist/mal/lesn/cok D&C 8x50ml",
            ("Dream&Co",),
            {"flavour:pistachio", "flavour:raspberry", "flavour:hazelnut", "flavour:chocolate"},
        ),
        ("Musli Coko-cacao Fun&Fit 1kg", ("Fun&Fit",), {"flavour:chocolate", "flavour:cocoa"}),
        ("Flipsi Takovo Car na dar kakao 250g", ("Takovo",), {"flavour:cocoa"}),
        ("Jogurt 2,8% MK20 180g", ("Pilos",), {"percent:2.8"}),
        ("Mleko trajno 2%mm Zdravo 1L", ("Zdravo",), {"percent:2"}),
        ("Pils 4,9% MK3 6x0,33l", (), {"percent:4.9"}),
        ("Kefir 2,8%, 500g MK8 0,5kg", (), {"percent:2.8"}),
        ("Cuvee belo vino 12% MK6 1l", (), {"colour:white", "percent:12"}),
        ("Spricer Rose 0.5l", ("Rubin",), {"colour:rose"}),
        ("Kozm. kese za sm. sa mir. ruža MK48 40kom.", ("Purio",), {"scent:rose"}),
        (
            "Kolaci uk.Medenjaka cok.sljiva Jaffa 69g",
            ("Jaffa",),
            {"flavour:chocolate", "flavour:plum"},
        ),
        ("Bezglutenske koktel stanglice NP 130g", (), {"diet:gluten_free"}),
        ("High Protein Griz. SK1 200g", ("Milbona",), {"diet:protein"}),
        (
            "Integralni keks limun cia Maxi 150g",
            ("Maxi",),
            {"diet:wholegrain", "flavour:lemon", "flavour:chia"},
        ),
        (
            "Integ.keks pomorandza&cija seme Maxi150g",
            ("Maxi",),
            {"diet:wholegrain", "flavour:orange", "flavour:chia"},
        ),
        ("Vegan nuggets sendvic 250g", (), {"diet:vegan"}),
        (
            "Ml. dez. na bazi sira kik./kak MK32 40g",
            ("Pilos",),
            {"flavour:peanut", "flavour:cocoa"},
        ),
        (
            "Hrana/pse gov/pil/cur/povr/sosLBP12x100g",
            ("Lovepet",),
            {"meat:beef", "meat:chicken", "meat:turkey"},
        ),
        ("Jetrena pašteta MK27 75g", ("Baroni",), {"meat:liver"}),
        ("Pašteta sa šunkom MK48 130g", ("Baroni",), {"meat:ham"}),
        ("Tunj.u ekstra dev.maslin.ulju 4x65g", ("Rio Mare",), {"meat:tuna"}),
        ("Kesice riba Whiskas 4x85g", ("Whiskas",), {"meat:fish"}),
        ("Svez sos za pastu od pecuraka 130g", ("Excellent",), {"flavour:mushroom"}),
        (
            "Ovs.granola sum.voc.kok.bad.Boom Box300g",
            ("Boom Box",),
            {"flavour:coconut", "flavour:almond"},
        ),
        ("Pasta sos bosiljak NP BIO 340g", (), {"flavour:basil"}),
        ("Pilos Adriatikos бели сир 500g", ("Pilos",), {"colour:white"}),
        ("Јагода и малина јогурт", (), {"flavour:strawberry", "flavour:raspberry"}),
        ("Coca Cola Zero Sugar 0,5l", ("Coca Cola",), {"diet:zero"}),
        ("Heineken 0.0 0,33l", ("Heineken",), {"diet:alcohol_free"}),
        ("Pivo 0,0% Jelen", ("Jelen",), {"diet:alcohol_free"}),
        ("Mleko bez laktoze 1l", (), {"diet:lactose_free"}),
        ("Jogurt bez šećera i bez glutena", (), {"diet:sugar_free", "diet:gluten_free"}),
        ("Kafa decaf 100g", (), {"diet:decaf"}),
        ("Lactose free milk, sugar free", (), {"diet:lactose_free", "diet:sugar_free"}),
        ("Pepsi Light 1l", (), {"diet:light"}),
        ("Caj od lista koprive filt.vrecice 20x1g", (), {"flavour:nettle"}),
        ("Caj Rtanjski filter vrecice 20x1g", (), {"flavour:savory"}),
        ("Čaj kamilica 20 kesica", (), {"flavour:chamomile"}),
        ("Pepermint čaj", (), {"flavour:mint"}),
        ("Čaj od hibiskusa", (), {"flavour:hibiscus"}),
        ("Sirup od zove 0,5l", (), {"flavour:elderflower"}),
        ("Čaj od lipe", (), {"flavour:linden"}),
        ("Čaj od šipka", (), {"flavour:rosehip"}),
        ("Čaj žalfija", (), {"flavour:sage"}),
        ("Majčina dušica čaj", (), {"flavour:thyme"}),
        ("Zeleni čaj sa jasminom", (), {"colour:green", "flavour:green_tea", "scent:jasmine"}),
        ("Black tea Earl Grey", (), {"colour:black", "flavour:black_tea"}),
        ("Voćni čaj šumsko voće", (), {"flavour:fruit_tea"}),
        ("Matcha rooibos", (), {"flavour:matcha", "flavour:rooibos"}),
        ("Sok od jabuke sa pulpom 1l", (), {"flavour:apple", "diet:with_pulp"}),
        ("Orange juice with pulp", (), {"flavour:orange", "diet:with_pulp"}),
    ],
)
def test_variant_concepts(text, ignore, expected):
    assert variant_concepts(text, ignore) == expected


@pytest.mark.parametrize(
    ("text", "ignore", "expected"),
    [
        ("Jaffa kolač Medenjak 69g", ("Jaffa",), set()),  # a brand word is no orange
        ("Fairy Lemon 900ml", ("Fairy Lemon",), set()),
        ("Red Bull Energy 250ml", ("Red Bull",), set()),
        ("Green Vie Greek style 200g", ("Green Vie",), set()),
        ("Pet limenka 0.33l", (), set()),  # "lim" must not match limenka
        ("Makarone penne 500g", (), set()),  # mak is poppy, makarone is pasta
        ("Biskvit makarons 60g", (), set()),
        ("Mali paket mala porcija", (), set()),  # mal is only the whole word
        ("Single Malt viski 0,7l", (), set()),
        ("Brijac muski Flex5 Bic", (), set()),  # muski is male, not musk
        ("Muškatni oraščić mleveni", (), set()),
        ("Belgijska čokolada", (), {"flavour:chocolate"}),  # not white: bel is a whole word
        ("Pilos jogurt Pilati", (), set()),  # pil is a whole word only
        ("Pilot olovka", (), set()),
        ("Rosa sapun rosemary", (), {"flavour:rosemary"}),  # rose only as a whole word
        ("Ruzmarin sapun", (), {"flavour:rosemary"}),
        ("Crvenilo za usne", (), set()),  # lipstick, not red
        ("Plavuša boja za kosu", (), set()),
        ("Zelenis sveza", (), set()),
        ("Meda lenjir", (), set()),  # honey words are whole words; meda is a teddy bear
        ("Medenjak keks", (), set()),
        ("Light blue lightning", ("Blue",), {"diet:light"}),
        ("Grapefruit sok", (), {"flavour:grapefruit"}),  # grapefruit is not grape
        ("Yellowfin Tuna", (), {"meat:tuna"}),
        ("Jagnjetina u želeu", (), {"meat:lamb"}),  # lamb, not strawberry
        ("Jabuka u kozi pecurke", (), {"flavour:apple", "flavour:mushroom"}),
        (
            "Vlažne maramice Water 99% 72/1",
            (),
            {"percent:99"},
        ),  # kept; compare ignores it for a product without percent
        ("100% sok", (), {"percent:100"}),
        ("Cena 0,00 din", (), set()),
        ("Pilato0,75l", (), set()),
        ("Kokice kukuruz", (), set()),
        ("Narandzasti sapun", (), set()),  # orange colour, not an orange flavour
        ("Proteini 10g na 100g", (), set()),
        ("Zeroxx", (), set()),
        ("Sir kackavalj Meda", (), set()),
        ("Sok od jabuke bez pulpe", (), {"flavour:apple"}),  # no pulp maps to nothing
        ("Pulpa paradajza", (), {"flavour:tomato"}),
        ("Lipa 5 kn lipton", (), {"flavour:linden"}),  # lipa is whole word only
        ("Lipton ice tea", (), set()),
        ("Lipovac ulica", (), {"flavour:linden"}),
        ("Zelenaš sapun zeleni", (), {"colour:green"}),  # zeleni alone stays a colour
        ("Crni luk zeleni luk", (), {"colour:black", "colour:green"}),
        ("Čaj crni zeleni", (), {"colour:black", "colour:green"}),
        ("Zovemo vas", (), set()),
        ("Majčina torta dušica", (), set()),
        ("Sipanje ribe", (), {"meat:fish"}),
        ("Sagem kadulja", (), {"flavour:sage"}),
        ("Rtanjski vrh", (), {"flavour:savory"}),
        ("Kopriva", (), {"flavour:nettle"}),
        ("Kopar", (), set()),
    ],
)
def test_no_false_concepts(text, ignore, expected):
    assert variant_concepts(text, ignore) == expected


def test_percent_normalization():
    assert variant_concepts("Jogurt 2,80%") == {"percent:2.8"}
    assert variant_concepts("Mleko 0,9 %") == {"percent:0.9"}
    assert variant_concepts("Mleko 2.0%") == {"percent:2"}
    assert variant_concepts("Mleko 0% masti") == {"percent:0"}


def check(names, text, brands=()):
    return compare_variants(names, text, brands)


def test_matched_and_missing_and_conflicting():
    result = check(["Jogurt breskva malina chia Balans+,150g"], "Jogurt breskva 150g", ("Balans+",))
    assert result == VariantCheck(
        matched=frozenset({"flavour:peach"}),
        missing=frozenset({"flavour:raspberry", "flavour:chia"}),
        conflicting=frozenset(),
        extra=frozenset(),
    )
    result = check(["Ovsena kasa jagoda 60g"], "Ovsena kasa malina 60g")
    assert result.conflicting == {"flavour:raspberry"}
    assert result.missing == {"flavour:strawberry"}
    assert not result.matched


def test_extra_only_where_product_names_nothing():
    result = check(["Sapun tecni 1l"], "Sapun tecni lavanda 1l")
    assert result.extra == {"scent:lavender"}
    assert not result.conflicting
    result = check(["Sapun tecni lavanda 1l"], "Sapun tecni ruza 1l")
    assert result.conflicting == {"scent:rose"}
    assert result.missing == {"scent:lavender"}
    assert not result.extra


def test_diet_is_marked():
    result = check(["Coca Cola Regular MK12 0.5l"], "Coca-Cola Zero 0.5l", ("Coca Cola",))
    assert result.conflicting == {"diet:zero"}
    assert not result.extra
    result = check(["Coca Cola Zero 0.5l"], "Coca-Cola 0.5l", ("Coca Cola",))
    assert result.missing == {"diet:zero"}
    result = check(["Mleko bez laktoze 1l"], "Mleko bez laktoze 1l")
    assert result.matched == {"diet:lactose_free"}
    assert not (result.missing or result.conflicting)


def test_percent_rules():
    result = check(["Jogurt 2,8% MK20 180g"], "Jogurt 1% 180g")
    assert result.conflicting == {"percent:1"}
    assert not result.missing
    result = check(["Jogurt 2,8% MK20 180g"], "Jogurt 180g")
    assert result.missing == {"percent:2.8"}
    result = check(["Jogurt 2,8%"], "Jogurt 2.8% 180g")
    assert result.matched == {"percent:2.8"}
    assert not (result.missing or result.conflicting)
    result = check(["Vino Chardonnay classic 0.75l"], "Chardonnay 12,5% 0.75l")
    assert not (result.conflicting or result.missing or result.extra)


def test_every_name_counts_and_brands_are_ignored():
    names = ["Jelen Svetlo pivo MK24 0.5l", "Pivo svetlo Jelen limenka 0.5l"]
    assert check(names, "Jelen pivo limenka 0.5l", ("Jelen",)) == VariantCheck(
        frozenset(), frozenset(), frozenset(), frozenset()
    )
    result = check(
        ["Nescafe Classic 250g", "Kafa instant Nescafe decaf 250g"], "Nescafe Classic 250g"
    )
    assert result.missing == {"diet:decaf"}
    result = check(["Det.za sud.Fairy Lemon bundle 2x900ml"], "Fairy Lemon 900ml", ("Fairy",))
    assert result.matched == {"flavour:lemon"}


def test_tea_and_herb_kinds_conflict():
    result = check(["Caj od lista koprive filt.vrecice 20x1g"], "Caj Rtanjski filter vrecice 20x1g")
    assert result.conflicting == {"flavour:savory"}
    assert result.missing == {"flavour:nettle"}
    result = check(["Caj od lista koprive 20x1g"], "Caj filter vrecice 20x1g")
    assert result.missing == {"flavour:nettle"}


def test_pulp_is_marked():
    assert check(["Sok od jabuke 1l"], "Sok od jabuke sa pulpom 1l").conflicting == {
        "diet:with_pulp"
    }
    assert check(["Sok od jabuke sa pulpom 1l"], "Sok od jabuke 1l").missing == {"diet:with_pulp"}


def test_ignore_list_and_tuple_agree():
    text = "Jaffa kolač Medenjak čoko kajsija 69g"
    assert variant_concepts(text, ["Jaffa"]) == variant_concepts(text, ("Jaffa",))


def test_high_percent_is_kept_on_the_product_side():
    product = ["Sok jabuka 100% Next 1l"]
    assert check(product, "Next nektar jabuka 50% 1l", ("Next",)).conflicting == {"percent:50"}
    assert check(product, "Next sok jabuka 1l", ("Next",)).missing == {"percent:100"}
    assert check(product, "Next sok jabuka 100% 1l", ("Next",)).matched >= {"percent:100"}
    assert not check(["Sok jabuka 1l"], "Sok 100% jabuka 1l").conflicting
    assert not check(["Sok jabuka 1l"], "Sok 100% jabuka 1l").extra
    wipes = check(
        ["Vlazne maram.Water 99% 72/1 Nevena"], "Vlazne maramice Nevena 72 kom", ("Nevena",)
    )
    assert wipes.missing == {"percent:99"}


def test_mixed_assortment_is_a_concept():
    for text in ("Vl.hrana mesani.izbor Pedigree", "Hrana mešani izbor", "Keks Mix 400g", "Miks"):
        assert "assortment:mixed" in variant_concepts(text), text


def test_mesan_also_matches_minced_mixed_meat():
    # accepted: "mesano meso" is a mixed meat, so the broad stem 'mesan*' is right here too
    assert "assortment:mixed" in variant_concepts("Mleveno meso mesano 500g")


def test_a_mixed_selection_is_not_the_named_meats():
    result = check(
        ["Vl.hrana mesani.izbor Pedigree 4x100g"],
        "Mars Hrana za Pse Pedigree Adult Piletina i Jagnjetina 400 g – akcija  249,99 din",
        ("Pedigree",),
    )
    assert result.missing == {"assortment:mixed"}
    assert result.extra == {"meat:chicken", "meat:lamb"}
    assert not result.conflicting
