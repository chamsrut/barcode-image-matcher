"""Product categories read from names, for drawing the evaluation sample.

The price lists have no category column, so the category comes from the product name. Each
category has cues: word stems or short phrases, matched on the normalized name (lower case, no
diacritics, punctuation as spaces). The cue that starts earliest wins, because names lead with
the product type (``Maramice za čišćenje naočara`` are wipes, not glasses); at the same position
the longer cue wins (``pasta za zube`` over ``pasta``). Brands help in two ways: a brand that only
makes out-of-scope goods in these lists excludes the product whatever the name says, and a
single-category brand (Colgate, Whiskas) sets the category, but never brings back a product a name
cue excludes. What a product is for beats the head noun: ``Supa za mačke`` is pet food, and
``Vlažne maramice za automobil`` are car care, which is out of scope. Without any cue, a product
with a weight or volume counts as groceries; anything else stays unknown and is left out of the
sample.

In scope: groceries, drinks, household, paper, personal care, baby and pet products. Out of
scope: tobacco, toys, decorations and other non-food (stationery, books, clothing, electronics,
kitchenware, garden, car, furniture, vouchers, health products). The rules were written from the
names in the Lidl and Maxi lists of December 2026; they are a sampling filter, not a taxonomy.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from barcode_image_matcher.pricelists import header_key

IN_SCOPE = ("groceries", "drinks", "household", "paper", "personal_care", "baby", "pet")
EXCLUDED = ("tobacco", "toys", "decorations", "non_food")
DEFAULT_CUE = "weight or volume, no other cue"

# Regex fragments on the normalized name; each is anchored at a word start, so a bare stem
# also matches its inflections ("pelen" for pelene, pelena).
_CUES: dict[str, tuple[str, ...]] = {
    "tobacco": (
        "cigar", "duvan", "tobacco", "iqos", "heets", "terea", "veev", "vuse", r"virto\b",
        r"zyn\b", r"velo\b", "nikotin", "upaljac", r"sticks\b.*\bevo\b", "marlboro", "winston",
        r"camel\b", "davidoff", "chesterfield", "parliament", "pall mall", "lucky strike",
        "rothmans", "dunhill",
    ),
    "toys": (
        "igrack", "igracak", r"lego\b", "gravitrax", "lutk", "barbie", "puzzl", "slagalic",
        r"plis\b", "plisan",
        "maisto", "hot wheels", "fisher price", "play doh", "playmobil", r"igra\b", r"igre\b",
        "interaktivn", "bazen", "ljuljask", "tobogan", "trotinet", "bicikl", r"lopt[aeu]\b",
        "balon", "autic", r"vozic\b", r"dino\b", "dinosaur", "peppa", "paw patrol", "gabby",
        "animagic", "steffi", r"k pop\b", "super wings", "tobot", "kids hits", "plastelin",
        r"doll\b", "kostim", "zvecka", r"slime\b", "mattel", "hasbro", "spin master", "kamion",
        "helikopter", r"dron\b", "robot", "pistolj",
    ),
    "decorations": (
        r"ng\b", "novogod", "bozic", "ukras", "dekor", "decor", "jelk", "lampic", "svetlec",
        "irvas", "venac", "vencic", "svec", "girland", "figur", "aranzman", "grancic", "stiker",
        "xmas", "christmas", "deda mraz", "sljokic", "snesk",
        "andjel", "cestitk", r"party\b", "rodjendan", r"rodj\b", "duvaljk", "duvalic", "konfet",
        r"cvet\b", "cvece", "sukulent", "orhidej", "poklon kes",
    ),
    "non_food": (
        # stationery, books and press
        "olovk", "svesk", "kovert", "spajalic", "flomaster", "marker", "signir", "hemijsk", "gumic",
        r"blok\b", "lepak", r"lepka\b", "makaz", "selotejp", "fascikl", "fotokopir", r"a4\b",
        r"a5\b", "bojic", r"temper[ae]", "geometrijsk", "pernic", "ranac", "torb", "skolsk",
        r"kreda\b", "lenjir", "kalkulator", r"traka\b", "knjig", "casopis", "novin", "slikovnic",
        "aktiviti", "enciklopedij", "bojank", "nalepnic",
        # clothing, textiles and accessories
        "carap", r"car (zen|mus|dec)", "sokn", "dokolenic", "hulahop", "helanke", "majic",
        "pantalon", "papuc", "nazuvic", "boksersk", "pidzam", "jakn", r"kapa\b", r"cebe\b",
        "prekrivac", "jastuk", "posteljin", "peskir", "bademantil", "naocar", "kisobran", "nakit",
        "narukvic", r"sat\b", r"kais\b", "novcanik", "kofer", "ceger", "rukavic", "patik", "cipel",
        "cizm",
        # electronics, appliances and tools
        "sijalic", "baterij", "slusalic", "punjac", r"kabl\b", "usisivac", r"fen\b", "aparat",
        "mikser", "toster", "blender", "fritez", "pegl", "kuvalo", "led panel", "mobiln", "telefon",
        "zvucnik", "busilic", "testera", "kompresor", "srafciger", "odvijac", "klesta", "cekic",
        r"lampa\b", "ventilator", "grejalic", "termometar", "produzn", "uticnic", "adapter",
        r"presa\b",
        # kitchenware and tableware
        r"casa\b", r"case\b", "casic", "solj", "tanjir", "cinij", "tiganj", r"serp[ae]\b",
        r"posud[aeu]\b", r"noz\b", "nozev", "kasik", "viljusk", "tacn", "bokal", r"tegla\b",
        r"daska\b", "modla", "pekac", "kalup", r"rende\b", "cediljk", "dzezv", "prostirk",
        "podmetac", "stolnjak", "stoljnjak", "pribor", "posluzav", "korp", "kutij", "kontejner",
        "termos", r"vaza\b", "ramk", "ogledal", "zvono", "slamc", r"papirn\w* (cas|tanjir)",
        "kutlac", "prsten", r"dezertn\w* tanjir", "kanister", "vangl", "gajbic", "stakleni lonc",
        r"plasticn\w* (cas|tanjir|pribor|kasik|viljusk)", r"putn\w* flasic", "drzac",
        "piknik friz",
        # garden, car and DIY
        "saksij", "djubriv", "supstrat", "zemlja za", "bastensk", "suncobran", "komposter", "cumur",
        r"briket\w* za (rostilj|kamin|grejanje)", "ugalj", "(boja|farba) za (zid|drvo|metal)",
        "silikon", "jelensk", "filter za vodu", "dizalic",
        "silkon", "wd 40", "antifriz", "odledjivac", "kokpit", "motorn", r"auto\b", "automobil",
        r"za kola\b", r"za auto\b", "vetrobran", "pranje vetr", "brisac", "jelkic",
        "cistac (dizn|dizel|klim|motor|benzin)", r"(za )?ciscenj\w* (auta|automobil|kola)",
        "kolica", r"anti ?magl", "ljustac", "sekac", "seckalic", "ulozak za filter", "filter pump",
        # furniture and storage
        "lezaljk", r"sator\b", "stolic", r"sto\b", r"polic[ae]\b", "vesalic", "stalak", "dusek",
        "tepih",
        # vouchers and health products
        "gift kartic", "vaucer", "zeton", "kartic", "hansaplast", "flaster", "zavoj", "omega 3",
        "multivit", "suplement", "dodatak ishrani", r"vitamin\b", "probiotik", "magnezijum",
    ),
    "pet": (
        r"za (pse|psa|pasa|kuc|mac|ptic|papagaj|glodar|ribic|ljubimc|zec|hrcak)", r"pse\b",
        r"psa\b", r"macke\b", r"macka\b", r"mace\b", "macj", "posip", "pesak za mac", "whiskas",
        "pedigree", "sheba", r"felix\b", "friskies", "purina", r"gourmet\b", "vitakraft",
        "lovepet", "love by pet", "posl za", "tuf tuf", "mila s world", "max s world", "bellosan",
        "coshida", "kitekat", "perfect fit", "royal canin",
    ),
    "baby": (
        "pelen", "za beb", r"bebi\b", r"bebe\b", r"baby\b", r"hipp\b", "nutrino", "aptamil",
        "bebivita", r"humana\b", "milupa", "cucl", "flasic", "dudic", "glodalic", "kasic",
        "pampers", "huggies", "babylove", "juvitana", "frutek", "gerber", "chicco", r"nip\b",
        "becollino", "za najmladj", "lupilu",
    ),
    "paper": (
        r"toal\w* pap", r"t papir\b", "wc papir", "ubrus", "salvet", "maramic", r"vla\w* mar\b",
        r"vla\w* biorazgr", r"vl mar\b", "vl toalet", r"kuhinjsk\w* (papir|ubrus|rol)",
    ),
    "personal_care": (
        "sampon", r"samp\b", "regenerator", "balzam", "balsam", "body butter", "gel za tus",
        "gel tus", "tusiranj", "kupk",
        r"pena\b", "pena za", "sapun", r"krema\b", r"kreme\b", "losion", "dezodorans", r"dezod\b",
        r"deo\b", "antipersp", "roll on", "pasta za zube", r"z pas\b", "zubna pasta",
        r"cetkic\w* (za )?zub", "konac za zub",
        "zubni konac", "tecnost za (ispiranje )?usta", "tecnost ispiranj", r"ispiranj\w* usta",
        "vodica za usta", "brijac", "brijanj", "ulos", "ulozak", "tampon", r"maska\b", "micelar",
        "parfem", "toaletna voda", "boja za kosu", "farba (za )?kos", "lak za (kosu|nokte)",
        r"stapic\w* za us", r"vata\b", "vatiran", "kondom", "puder", "maskar", "karmin", "sminka",
        "kozmetik", "gel za (kosu|lice|intim|brij)", "vosak za kosu", "sprej za kosu", "depilac",
        "after shave", "suncanj", r"spf\b", "nivea", "gillette", "colgate", "sensodyne",
        "parodontax", "listerine", r"oral b\b", "palmolive", "ziaja", "garnier", "loreal", "syoss",
        "pantene", "elseve", r"dove\b", "rexona", "libresse", r"always\b", "wilkinson", "labello",
        "ulje za (kosu|telo|lice|masaz|bebe)", "mleko za (telo|lice|ciscenje|suncanje|skidanje)",
        "krema za",
    ),
    "household": (
        "deterdzent", r"det\b", "tecni det", "omeksivac", r"prasak\b", "sredstv", r"sred\b",
        "sjaj za obuc",
        "sr za", "laminat",
        "cistac", "za ciscenje", r"wc\b", "osvezivac", "osv prost", r"mirisn\w* (stapic|kesic)",
        r"glade\b", "air wick", "ambi pur", "sundjer", r"krp[ae]\b", "krpic", r"mop\b", "metl",
        "dzoger", "vileda", "swiffer", r"kes[ae] (za )?(smece|djubre|zamrzivac|led|pecenje)",
        r"kese sm\b", "folij", "papir za pecenje", "tablete za (sud|mas|ves|pranje)",
        "kapsule za (pranje|ves)", r"spec so\b", "odmascivac", "odstranjivac (kamenca|fleka|mrlja)",
        "izbeljiv", "vanish", "persil", r"ariel\b", "perwoll", r"lenor\b", r"silan\b", r"fairy\b",
        r"jar\b", "somat", r"finish\b", "domestos", r"cif\b", "mr proper", "frosch", "merix",
        "dr beckmann", r"bref\b", r"duck\b", r"savo\b", "insekt", r"raid\b", r"autan\b",
        "apsorber", "odvlazivac", "boja za ves",
        "(krema|tecnost|sprej|sundjer|cetka|vosak) za cipele",
        "dezinf", "alkoseptol", "sibic", "zica za (sud|ribanje)", "celofan",
        "rukavice (gumene|latex|nitril|za ciscenje|za domac)",
    ),
    "drinks": (
        r"voda\b", r"vode\b", r"min\w* vod", r"mineraln\w* vod", r"sok\b", "sokovi", "nektar",
        "napitak",
        r"nap\b", r"pice\b", "pivo", r"piva\b", r"vino\b", r"vina\b", "rakij", "liker", "whisk",
        "vermouth", "sauvignon", "merlot", "chardonnay", "cabernet", r"pinot\b", "rizling",
        "vranac", "prokupac", "tamjanika", "muskat", "muscat",
        "viski", "vodk", r"gin\b", r"dzin\b", r"rum\b", "brendi", "konjak", "prosecco", "penusav",
        "sampanj", "sajder", "cider", "vermut", "pelinkovac", "stomaklij", "coca cola", r"cola\b",
        "pepsi", r"fanta\b", "sprite", "cockta", "schweppes", "mirinda", "guarana",
        r"energ\w* (nap|pic)", "energetsk", "red bull", "ledeni caj", "led caj", "ice tea",
        "smoothie", "bezalkohol", "gazira", "gaz pice", "tonik", "sirup", "ice coff", "limunad",
        "jagermeister", "tekil", "aperitiv", "radler", r"juice\b", "kombuch", "votk", r"pils\b",
    ),
    "groceries": (
        "keks", r"kafa\b", r"kafe\b", "espresso", "cappuc", "capuc", "cokolad", r"coko\b",
        r"cok\b", "choco", "sladoled", r"slad\b", "bombon", "bonbon", r"sir\b", r"sira\b", "sirn",
        "sireni", r"caj\b", "cajn", r"pasta\b", "cips", "chips", "pastet", "jogurt", r"krem\b",
        "hleb", "mleko", "mlecn", "kikiriki", "zacin", "majonez", r"sup[aeu]\b", "pilec", "pilet",
        "kecap", "biskvit", "testenin", "pirin", "paradajz", r"ulje\b", r"sos\b", "paprik",
        "tortilj", "musli", "brasno", "kroasan", "pizz", "stapic", "napolitan", r"tun[ae]\b",
        "tunj", "namaz", "flips", r"slag\b", "dodatak", "ovsen", r"kasa\b", "krompir", "biber",
        "kukuruz", "kakao", "sendvic", "kisel", r"so\b", "dzem", "secer", "senf", "lizalic",
        "dvopek", "pavlak", "ajvar", "kefir", "tort", "salat", r"tost\b", "maslac", "spaget",
        "semenk", "kulen", "kobasic", "desert", "dezert", r"riba\b", "ribl", "preliv", "kokic",
        r"med\b", r"jaja\b", r"jaje\b", "puding", "puter", "margarin", "maslin", "badem", "lesnik",
        "orah", "grozdj", "vocn", "povrc", "sunk", "slanin", "panceta", "prsut", "virsl", "salam",
        "curet", "curec", "junec", "junet", "svinj", "goved", r"meso\b", "mesn", r"filet?\b",
        "brusket", "kreker", r"gris\b", r"griz\b", "pahuljic", "zitar", "granol", r"bar\b",
        "protein", "smrz", r"smr\b", "njok", "pesto", "hum+us", r"kore\b", "burek", r"pit[ae]\b",
        "kolac", "kifl", "perec", "grick", "smoki", "zvak", "draze", "vafl", "vafel", "obrok",
        "pasulj", "sociv", "grasak", "boranij", "cvekl", "kupus", r"luk\b", "sampinjon", "pecurk",
        "krastav", r"slatko\b", "kompot", "banan", "jabuk", "pomorandz", r"nar\b", "ananas",
        "mandarin", "pecivo", "prasak za pecivo", "kvasac", "cimet", "instant", r"inst\b", "nudl",
        "rezanc", "makaron", "lazanj", r"riz\b", "rizot", "sirce", "dresing", r"pire\b",
        "pomfrit", "pljeskavic", "cevap", "batak", "krilc", "jetr", "sardin", "skus", "losos",
        "oslic", "lignj", r"testo\b", "lisnat", "gibanic", "strudl", "krofn", "donut", "mafin",
        "kornet", "karamel", "nugat", "praline", "halva", "ratluk", r"urme\b", "smokv", "jagod",
        "visnj", "malin", "kajsij", "sljiv", "kruska", r"novogodisnj\w* paketic", "slatkis",
        "kocke za sup", "kokosij", r"zele\b", "kinoa", "heljd", "palent", "proja", "duvan cvarc",
        "aroma rum",
    ),
}  # fmt: skip

# Brands whose products in these lists are all out of scope (checked against every product of
# each brand in the December 2026 files).
_EXCLUDED_BRANDS = {
    **dict.fromkeys(
        (
            "intex", "mattel", "hasbro", "lego", "barbie", "hot wheels", "fisher price", "maisto",
            "spin master", "imc toys", "clementoni", "ravensburger", "mga", "sluban", "burago",
            "rastar", "marhionette", "moose enterprise", "eurom denis", "pan graf",
        ),
        "toys",
    ),
    **dict.fromkeys(("mica", "ny", "amscan", "procos", "bel cards"), "decorations"),
    **dict.fromkeys(
        (
            "marlboro", "winston", "camel", "davidoff", "pall mall", "l m", "lucky strike",
            "sobranie", "dunhill", "rothmans", "iqos",
        ),
        "tobacco",
    ),
    **dict.fromkeys(
        (
            "aquaphor", "gerbi", "innamore", "golden lady", "socks bmd", "global press", "stabilo",
            "maped", "gataric international", "tip top", "donau", "comix", "vox", "grundig",
            "xiaomi", "remington", "philips", "tesla", "varta", "tesa", "loctite", "ferm",
            "fackelmann", "lorme", "luminarc", "pasabahce", "bormioli rocco", "texell", "metalac",
            "alpina", "vivo", "samurai", "stiletto", "titania", "landmann", "drina",
            "drina plastika", "dunlop", "premia", "michelin", "armor all", "sonax", "ma fra",
            "autopractic", "biopon", "gardino", "substral",
        ),
        "non_food",
    ),
}  # fmt: skip

# Brands that make one in-scope category; a brand key also covers its sub-brands
# ("garnier" covers "Garnier Color Sensation").
_IN_SCOPE_BRANDS = {
    **dict.fromkeys(
        (
            "colgate", "aquafresh", "elmex", "sensodyne", "parodontax", "paradontax", "oral b",
            "signal", "nivea", "dove", "old spice", "rexona", "fa", "palmolive", "gillette",
            "wilkinson", "durex", "garnier", "loreal", "palette", "syoss", "pantene", "ziaja",
            "dentalux", "cien", "always", "libresse", "taft", "borotalco", "ecolatier", "labello",
        ),
        "personal_care",
    ),
    **dict.fromkeys(
        (
            "whiskas", "pedigree", "friskies", "felix", "sheba", "gourmet", "purina", "vitakraft",
            "kitekat", "mila s world", "max s world", "coshida", "lovepet", "love by pet",
            "bellosan", "tuf tuf", "proof",
        ),
        "pet",
    ),
    **dict.fromkeys(
        (
            "pampers", "hipp", "bebivita", "aptamil", "juvitana", "frutek", "gerber", "babylove",
            "lupilu", "chicco", "nip", "nutrino", "nan",
        ),
        "baby",
    ),
    **dict.fromkeys(
        (
            "ariel", "persil", "perwoll", "lenor", "silan", "fairy", "jar", "finish", "somat",
            "domestos", "cif", "mr proper", "frosch", "merix", "bref", "duck", "savo", "glade",
            "air wick", "vileda", "swiffer", "w5", "formil", "purio", "top star", "clean home",
            "home kitchen", "aromata", "dr beckmann", "vanish", "rubel", "medix", "areon",
        ),
        "household",
    ),
    **dict.fromkeys(("zewa", "perfex", "floralys", "regina", "paloma", "familia"), "paper"),
}  # fmt: skip

# What a product is for; beats the head noun ("Supa za mačke", "Osveživač za kola"). Not the
# bare word "baby": "Krompir baby" are small potatoes.
_FOR_WHOM = {
    "pet": re.compile(
        r"\b(?:za (?:pse|psa|pasa|kuc|mac|ptic|papagaj|glodar|ribic|ljubimc|zec|hrcak)"
        r"|pse\b|psa\b|macke\b|macka\b|mace\b|macj)"
    ),
    "baby": re.compile(r"\bza beb"),
    "non_food": re.compile(r"\b(?:automobil|feln|za (?:auto|kola|gume)\b)"),  # car care
}

# One alternation per category, longer fragments first so a phrase beats its own first word.
_PATTERNS = {
    category: re.compile(r"\b(?:" + "|".join(sorted(cues, key=len, reverse=True)) + ")")
    for category, cues in _CUES.items()
}
_ORDER = {category: i for i, category in enumerate(_CUES)}


@dataclass(frozen=True)
class Category:
    category: str | None  # one of IN_SCOPE or EXCLUDED, or None if unknown
    cue: str | None  # the text that decided it


def _in_scope_brand(brand: str) -> str | None:
    key = header_key(brand)
    for known, category in _IN_SCOPE_BRANDS.items():
        if key == known or key.startswith(known + " "):
            return category
    return None


def _earliest_cue(text: str) -> Category | None:
    best: tuple[int, int, int, str, str] | None = None
    for category, pattern in _PATTERNS.items():
        m = pattern.search(text)
        if m:
            key = (m.start(), -(m.end() - m.start()), _ORDER[category], category, m.group(0))
            best = key if best is None or key < best else best
    return Category(best[3], best[4]) if best else None


def classify(
    name: str | None,
    size_unit: str | None = None,
    code: str | None = None,
    brands: Sequence[str] = (),
) -> Category:
    """Category of a product from its name, parsed size unit, barcode and brands."""
    if code and code[:3] in ("978", "979"):  # GS1 "Bookland": ISBN barcodes
        return Category("non_food", "ISBN barcode")
    for brand in brands:
        if header_key(brand) in _EXCLUDED_BRANDS:
            return Category(_EXCLUDED_BRANDS[header_key(brand)], f"brand {brand}")
    text = header_key(name or "")
    cue = _earliest_cue(text)
    if cue is not None and cue.category in EXCLUDED:
        return cue
    for category, pattern in _FOR_WHOM.items():
        m = pattern.search(text)
        if m:
            return Category(category, m.group(0))
    for brand in brands:
        category = _in_scope_brand(brand)
        if category:
            return Category(category, f"brand {brand}")
    if cue is not None:
        return cue
    if size_unit in ("g", "ml"):
        return Category("groceries", DEFAULT_CUE)
    return Category(None, None)
