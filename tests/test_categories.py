"""Category rules for the evaluation sample: real names from the chains' price lists."""

import pytest

from barcode_image_matcher.categories import IN_SCOPE, classify

# (name, parsed size unit, expected category). Names are real (December 2026 price lists).
CASES = [
    # Excluded: tobacco, toys, decorations, other non-food.
    ("Cigarete Camel Legend 100s Yellow", None, "tobacco"),
    ("Marlboro red big pack", None, "tobacco"),
    ("Sticks Burgundy EVO", None, "tobacco"),
    ("Virto Signature Tobacco", None, "tobacco"),
    ("Zyn cool mint 3mg mini", None, "tobacco"),
    ("Igracka plis Stitch Disney 25cm", None, "toys"),
    ("Lego Friends Heartlake City Conv. Store", None, "toys"),
    ("Barbie Dream Lutka Bestie Brooklyn", None, "toys"),
    ("Bazen lubenica 1.68mx38cm 58448", None, "toys"),
    ("Dino puzzle set diamond 200 parts", None, "toys"),
    ("Ng ukras 11cm Premia", None, "decorations"),
    ("NG jelka (S) 1,5m met.post.0832", None, "decorations"),
    ("Figura Irvas LED 60cm samp.0620", None, "decorations"),
    ("Mini svece mix Glade 70g", "g", "decorations"),
    ("Kesa stampana Deda Mraz", None, "decorations"),
    ("Olovka graf.ECOlution crna BIC blist.4/1", "pcs", "non_food"),
    ("Sveska Spirit A4 MP dikto Neon 52L", "ml", "non_food"),  # 52 sheets, parsed as litres
    ("Knjiga Disney 5-min price o odrastanju", None, "non_food"),
    ("Carapa Light 15 den s.braon 3", None, "non_food"),
    ("Car.zen.Innamore Day 20, bez 2", None, "non_food"),
    ("Slusalice bubice bele Jetion JT-SEP016", None, "non_food"),
    ("Usisivac UV Clean VCH 4", None, "non_food"),
    ("Kokpit sprej Vanila 750ml Michelin", "ml", "non_food"),
    ("Odledjivac bravica 50ml MA", "ml", "non_food"),
    ("Cinija puding 31cl 6/1", "ml", "non_food"),
    ("Set solja Merry Xmas 4/1 350ml ED2602 01", "ml", "non_food"),
    ("Pravougaoni pekac 2,6l", "ml", "non_food"),
    ("Saksija Glam.Maxi 14x15 Mahogany", None, "non_food"),
    ("Maxi gift kartica-8.Mart", None, "non_food"),
    ("Multivita Omega 3 caps.A30", None, "non_food"),
    ("Set za ciscenje automobila 5 komada", "pcs", "non_food"),
    ("PP Aparat u prahu Autopractic 2kg", "g", "non_food"),
    # Model numbers that parse as sizes ("HS502G", "2700L") don't make these groceries.
    ("Presa za kosu HS502G", "g", "non_food"),
    ("Kutlaca Worts Team inox Lorme cs-2700L", "ml", "non_food"),
    ("Dezertni tanjir Tognana Golf 19cm", None, "non_food"),  # a plate, not a dessert
    ("Set prsten za salvete 4/1 Silver 520", "pcs", "non_food"),  # napkin rings
    ("Set cetkica sa paletom 16kom 336", "pcs", None),  # paint brushes, not toothbrushes
    # In scope.
    ("Rakija Sljiva Zaric Kraljica 0,7l", "ml", "drinks"),
    ("Min.voda JanaVit.Refresh menta lim. 0,5l", "ml", "drinks"),
    ("Osv.bezalk.pice Pepsi Zero 4x0,33l CAN", "ml", "drinks"),
    ("Bio nap.na bazi kokosa i pirin. MK8 1l", "ml", "drinks"),
    ("Cimet mleveni staklo Kotanyi 45g", "g", "groceries"),
    ("Fusuli gluten free Barilla 400g", "g", "groceries"),  # no cue: weight, so groceries
    ("Kobasica za pecenje MK", None, "groceries"),  # sold by weight, no size
    ("Cokoladni Deda Mraz Milka 45g", "g", "groceries"),  # chocolate, not a decoration
    ("Coko kuglice Plazma 90g", "g", "groceries"),
    ("Dodatak jelima za rostilj Maxi 40g", "g", "groceries"),
    ("C Prašak za pecivo 6 kom. MK40 72g", "g", "groceries"),  # baking powder, not detergent
    ("Ren C teglica 350g", "g", "groceries"),
    ("Kafa Nesp.Alu Lungo Dark Perla UTZ20caps", None, "groceries"),
    ("Pelene gacice GP (66) 4 Pampers", None, "baby"),
    ("Kasica Nutrino jabuka,bres.banana 100g", "g", "baby"),
    ("Cucla sil P5 4M+,3rupice,Chicco 2kom", "pcs", "baby"),
    ("Toalet papir kajsija kasmir10/1 3sl.Care", "pcs", "paper"),
    ("Salvete Regina Provence dvoslojne 38x38 44/1,Ses", "pcs", "paper"),
    ("Maramice za čišćenje naočara MK16 54kom.", "pcs", "paper"),  # not sunglasses
    ("Pasta za zube Propolis Colgate 75ml", "ml", "personal_care"),
    ("Brijac BIC Sensitive 1", None, "personal_care"),
    ("Farba/kosu ICC 7-1 hlad.sred.pl.Palette", None, "personal_care"),
    ("Ulosci Libresse Ultra Goodnight 8kom", "pcs", "personal_care"),
    ("Četkica za zube Colgate Extra Clean", None, "personal_care"),
    ("Det.za sud.Fairy Lemon 450ml", "ml", "household"),
    ("Prasak Jorgovan 110WL Merix 8,25kg", "g", "household"),
    ("Kese za smece Fino Power 90L 10kom", "ml", "household"),
    ("Krema za cipele braon Casablanca 50ml", "ml", "household"),
    ("Metla Vileda 3action set", None, "household"),
    ("Hr.za macke cl.losos.vekna Sheba 85g", "g", "pet"),
    ("Pot.vl.hra.za od. pse u sosu SK1 415g", "g", "pet"),
    ("Granule za pse Junior Friskies 2,4kg", "g", "pet"),
    # Unknown: no cue and no weight or volume, so not in the sampling frame.
    ("Matematicki reli", None, None),
]


# Fixes found by reading the drawn sample and each frequent brand's mix of categories.
CASES += [
    ("Takovo Baltic votka 40% Vol. MK6 1000ml", "ml", "drinks"),
    ("Pils 4,9% MK3 6x0,33l", "ml", "drinks"),
    ("Jelenska krpa za ciscenje automobila", None, "non_food"),
    ("Duvan cvarci Zlatiborac 0,150kg", "g", "groceries"),  # a kind of crackling
    ("Seme bundeve suvopeceno slano 130g", "g", "groceries"),  # pumpkin seeds, not garden
    ("Mocart kugle bela cokolada Lambertz 200g", "g", "groceries"),
    ("Sprej Merry Berry Glade 300ml", "ml", "household"),
    ("Rukavice gumene M velicina CH", None, "household"),
    ("Toal.papir Zewa Deluxe camomile 3sl 16/1", "pcs", "paper"),
    ("T.papir Deluxe Pure white Zewa 3sl 16/1", "pcs", "paper"),
    ("Konac za zube SK15 1kom.", "pcs", "personal_care"),
    # Who it is for beats the head noun: pet food named after the dish.
    ("Supa za mačke 4x50gr (Best)/MK12 4x50g", "g", "pet"),
    ("Komad. ribe u sos.za mač.12x85/MK3 12x85g", "g", "pet"),
    ("Penusavi sok Dino party Disney 0,75l", "ml", "drinks"),  # licensed drink, not a toy
    # Out-of-scope products that got through the earlier rules ("40kg" is a load limit).
    ("Rucna sklopiva kolica 40kg", "g", "non_food"),
    ("Mineralno djubrivo tekuce Asef 1000ml", "ml", "non_food"),
    ("Sprej anti-maglin MA Nano Formula 250ml", "ml", "non_food"),
    ("Ulozak za filter pumpu tip A 29000", None, "non_food"),
    ("Ljustac za povrce keramicki 14cm 233", None, "non_food"),
    # In scope, but labelled by the default or the wrong cue before.
    ("Emsal laminat 1l", "ml", "household"),
    ("Sr.za cisc.poda Planinsko jutro Maxi 1l", "ml", "household"),
    ("Konjski balsam Fitogal zagrevanje 100ml", "ml", "personal_care"),
    ("Novozelandski Sauvignon MK6 0,75l", "ml", "drinks"),
    ("Vermouth Perlino Bianco 1l", "ml", "drinks"),
    # Car care is out of scope wherever the name says so; "baby" alone is a size, not a buyer.
    ("Vl.maramice za unutrasnjost automobila", None, "non_food"),
    ("Cistac Felni Super Strong 750ml MA", "ml", "non_food"),
    ("Krompir baby 1.5kg domaci", "g", "groceries"),
    ("Smrznuti Baby mix Gustona 450g", "g", "groceries"),
    # Containers and garden goods that the weight-or-volume default took for groceries.
    ("Kanister za vodu sklopivi 10l 547", "ml", "non_food"),
    ("Dizalica Dunlop 1500kg", "g", "non_food"),  # a car jack, not 1.5 t of food
    ("Vangla Krok 3l", "ml", "non_food"),
    ("Rasklopiva gajbica extra 32l,48x35x24cm", "ml", "non_food"),
    ("Stakleni loncic Perla 1,5l", "ml", "non_food"),
    ("Cumur za rostilj Maxi 3kg", "g", "non_food"),
    ("Komposter 300L sivi Y54400860", "ml", "non_food"),
    ("Aroma rum Dr Oetker 38ml", "ml", "groceries"),  # baking flavour
    ("Body butter Propanten 110ml", "ml", "personal_care"),
    ("Sjaj za obucu braon Erdal 65ml", "ml", "household"),
    ("Gravitrax dodatak XL", None, "toys"),  # a marble run, not a food additive
    ("Tempere10x12ml karton Optima", "ml", "non_food"),  # paints
]


@pytest.mark.parametrize(("name", "unit", "expected"), CASES)
def test_classify(name, unit, expected):
    assert classify(name, unit).category == expected, classify(name, unit)


@pytest.mark.parametrize(
    ("name", "unit", "brands", "expected"),
    [
        # Brands that only make out-of-scope goods in these lists exclude whatever the name says.
        ("Set ulozaka Akvafor 4xA5 ( 4x350L )", "ml", ["Aquaphor"], "non_food"),
        ("Ulozak Maxfor V100-25 filter za vodu", None, ["Aquaphor"], "non_food"),
        ("Grickalica mala Titania 1052/1", None, ["Titania"], "non_food"),  # nail clippers
        ("Cistac lisca za bazen 29050", None, ["Intex"], "toys"),
        # Single-category brands fix the label among in-scope categories ...
        ("Pasta Colgate charcoal bipack 2x75ml", "ml", ["Colgate"], "personal_care"),
        ("Mleko/telo Nivea 400ml+Kr.Nivea Soft gr.", "ml", ["Nivea"], "personal_care"),
        ("Stik Old Spice Epic Legend 50ml", "ml", ["Old Spice"], "personal_care"),
        ("Briketi govedina Whiskas 1,4kg", "g", ["Whiskas"], "pet"),  # kibble, not charcoal
        ("Cetkica Elmex Ultra Soft 1/1", "pcs", ["Elmex"], "personal_care"),
        ("Farba Color Sens 8.12 opal m", None, ["Garnier Color Sensation"], "personal_care"),
        ("Stapici Areon Sunny Home 85ml", "ml", ["Areon"], "household"),
        ("Mlecna kasa griz i banana Nutrino 200g", "g", ["Nutrino"], "baby"),
        ("Mleko NAN optipro 2 HM-O 6M 800g", "g", ["Nan"], "baby"),
        # Mer makes dish soap and hand soap, so the name decides.
        ("Sapun deciji Mer 6*87g Multipack", "g", ["Mer"], "personal_care"),
        ("Bref Color Auto Active Flower 2x50g", "g", ["Bref"], "household"),  # a line, not a car
        # ... but never bring back a product that a name cue or its purpose excludes.
        ("Osveživač za kola SK1 6ml", "ml", ["W5"], "non_food"),
        ("Poklon set zenska torba Dove Nourish", None, ["Dove"], "non_food"),
        ("Mirisna sveca Apple Pie Glade 129g", "g", ["Glade"], "decorations"),
    ],
)
def test_classify_with_brands(name, unit, brands, expected):
    result = classify(name, unit, brands=brands)
    assert result.category == expected, result


def test_isbn_barcodes_are_books():
    result = classify("Otkrivam stvaram i smisljam sa 5 godina", None, code="9788660357047")
    assert result.category == "non_food"
    assert result.cue == "ISBN barcode"


def test_brand_decisions_name_the_brand():
    result = classify("Set ulozaka Akvafor 4xA5 ( 4x350L )", "ml", brands=["Aquaphor"])
    assert result.cue == "brand Aquaphor"


def test_the_earliest_cue_wins_and_is_reported():
    # "pasta za zube" (personal care) starts where "pasta" (groceries) does and is longer.
    result = classify("Pasta za zube Propolis Colgate 75ml", "ml")
    assert result.cue == "pasta za zube"
    # The head noun comes first: wipes for glasses, not glasses.
    assert classify("Maramice za čišćenje naočara", "pcs").cue == "maramic"


def test_default_for_weight_or_volume_is_reported():
    result = classify("Fusuli gluten free Barilla 400g", "g")
    assert (result.category, result.cue) == ("groceries", "weight or volume, no other cue")


def test_in_scope_categories():
    assert set(IN_SCOPE) == {
        "groceries",
        "drinks",
        "household",
        "paper",
        "personal_care",
        "baby",
        "pet",
    }
    assert classify("", None).category is None
