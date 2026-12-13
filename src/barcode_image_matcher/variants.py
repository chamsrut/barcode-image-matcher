"""Variant words: does a search result show the same flavour, scent or kind as the product?

A barcode names one variant (strawberry, not raspberry; zero, not regular), and the images
of the other variants look nearly the same. This module turns text into *concepts* such as
``flavour:strawberry``, ``colour:red``, ``diet:zero`` or ``percent:2.8`` and compares the
concepts of the product with those of a candidate title.

Matching runs on ``header_key`` text (lower case, no diacritics, Cyrillic transliterated,
punctuation turned into spaces), word by word. In the vocabulary table below, an entry is

- a whole word (``jag``: chain abbreviation of jagoda; ``mak`` is poppy, ``makarone`` is not),
- a word stem ending in ``*``, matching every word that starts with it (``jagod*`` covers
  jagoda, jagode, jagodom), or
- a phrase of such words that must be consecutive (``bez laktoz*``).

An entry starting with ``-`` is a veto: a word it matches never counts for that concept
(``crvenilo`` is lipstick, not red). Abbreviations are always whole words, and a word is left
out when it is ambiguous (``mal`` is a whole word only; ``mus``, ``lim``, ``pil*`` are not
in the table at all). Brand words are removed before matching, so the brand "Jaffa" gives no
orange and "Red Bull" gives no red.

Percentages are read from the raw text (``2,8%``, ``2%mm``, ``0,9 %``), including ``100%`` and
``99%`` (juice, wipes): they name the product's variant, but a title's high percent is
ignored when the product names none. ``0,0`` and ``0.0%`` mean alcohol free.

``compare_variants`` applies these rules to the union P of the product's concepts and the
text's concepts T, per dimension:

- percent: P and T both set and disjoint, the T values conflict; P set and T empty, P is
  missing; P empty, T is ignored (alcohol percentages in titles are no conflict).
- diet (marked: each concept is its own question): T not in P conflicts (a "zero" title for a
  regular cola is the wrong product); P not in T is missing.
- other dimensions: P set, T not in P conflicts and P not in T is missing; P empty, T is extra.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from barcode_image_matcher.pricelists import header_key

# dimension -> concept -> entries (see the module docstring for the entry syntax)
_VOCABULARY: dict[str, dict[str, tuple[str, ...]]] = {
    "flavour": {
        "strawberry": ("jagod*", "jag", "strawberr*", "erdbeer*"),
        "raspberry": ("malin*", "mal", "raspberr*", "himbeer*"),
        "blueberry": ("borovnic*", "blueberr*", "heidelbeer*"),
        "blackberry": ("kupin*", "blackberr*"),
        "currant": ("ribizl*", "currant*"),
        "cherry": ("visnj*", "vis", "tresnj*", "cherr*", "kirsch*"),
        "plum": ("sljiv*", "slj", "plum*", "pflaume*"),
        "apple": ("jabuk*", "jabuc*", "jab", "apple*", "apfel*"),
        "pear": ("krusk*", "pear", "pears"),
        "peach": ("breskv*", "peach*", "pfirsich*"),
        "apricot": ("kajsij*", "kajsi", "marelic*", "apricot*"),
        "lemon": ("limun*", "limon*", "lemon*", "zitron*"),
        "lime": ("limet*", "lime"),
        "orange": ("narandz*", "pomorandz*", "pomorand*", "apelsin*", "orange*", "-narandzast*"),
        "mandarin": ("mandarin*",),
        "grapefruit": ("grejp*", "grapefruit*"),
        "banana": ("banan*",),
        "pineapple": ("ananas*", "pineapple*"),
        "mango": ("mango*",),
        "kiwi": ("kivi*", "kiwi*"),
        "grape": ("grozd*", "grozj*", "grape", "grapes"),
        "watermelon": ("lubenic*", "watermelon*"),
        "melon": ("dinj*", "melon*"),
        "coconut": ("kokos*", "kok", "coconut*"),
        "chocolate": ("coko*", "cok", "choc*", "schoko*", "cioccolat*"),
        "cocoa": ("kakao*", "kak", "cacao*", "cocoa*"),
        "vanilla": ("vanil*",),
        "caramel": ("karamel*", "caramel*"),
        "honey": ("med", "medom", "medni", "medna", "medno", "medu", "honey*", "honig*"),
        "hazelnut": ("lesnik*", "lesnjak*", "lesn", "hazelnut*", "haselnuss*", "nocciol*"),
        "almond": ("badem*", "bad", "almond*", "mandel*"),
        "peanut": ("kikiriki*", "kik", "peanut*", "arasid*"),
        "pistachio": ("pistac*", "pistach*", "pist"),
        "walnut": ("orah*", "walnut*"),
        "sesame": ("susam*", "sesame*"),
        "poppy": ("mak", "maku", "poppy"),
        "chia": ("chia*", "cia", "cija"),
        "mint": (
            "mint*",
            "menth*",
            "mentol*",
            "menta",
            "pepermint*",
            "peppermint*",
            "nana",
            "nane",
        ),
        "cinnamon": ("cimet*", "cinnam*"),
        "ginger": ("djumbir*", "dumbir*", "ginger*"),
        "chamomile": ("kamil*", "chamomil*"),
        "nettle": ("kopriv*", "nettle*"),
        "hibiscus": ("hibiskus*", "hibiscus*"),
        "elderflower": ("zova", "zove", "elderflower*"),
        "linden": ("lipa", "lipe", "lipov*", "linden"),
        "rosehip": ("sipak*", "sipk*", "rosehip*"),
        "sage": ("zalfij*", "kadulj*", "sage"),
        "thyme": ("majcin* dusic*", "timijan*", "thyme"),
        "savory": ("rtanjsk*", "rtanj"),
        "matcha": ("matcha",),
        "rooibos": ("rooibos*",),
        "green_tea": ("zelen* caj*", "green tea*"),
        "black_tea": ("crn* caj*", "black tea*"),
        "fruit_tea": ("vocn* caj*", "fruit tea*"),
        "basil": ("bosilj*", "basil*"),
        "dill": ("mirodj*", "dill"),
        "oregano": ("origano", "oregano"),
        "rosemary": ("ruzmarin*", "rosemary"),
        "paprika": ("paprik*",),
        "chili": ("cili", "chili*", "chilli*"),
        "garlic": ("cesn*", "garlic*", "knoblauch*"),
        "tomato": ("paradajz*", "paradaj*", "tomato*", "pomodor*"),
        "mushroom": ("pecurk*", "pecurak*", "gljiv*", "mushroom*", "sampinjon*", "champignon*"),
        "yuzu": ("yuzu", "juzu"),
        "citrus": ("citrus*", "agrum*"),
    },
    "meat": {
        "chicken": ("pilet*", "pilec*", "pil", "chicken*", "huhn*"),
        "beef": ("govedin*", "govedj*", "gov", "beef*", "rindfleisch*"),
        "veal": ("junet*", "junec*", "telet*", "telec*", "veal"),
        "pork": ("svinjet*", "svinjsk*", "svinj*", "pork*", "schwein*"),
        "turkey": ("curet*", "curec*", "curk*", "cur", "turkey*"),
        "lamb": ("jagnj*", "janjet*", "janjec*", "lamb*"),
        "ham": ("sunk*", "ham"),
        "prosciutto": ("prsut*", "prosciutto"),
        "bacon": ("slanin*", "bekon*", "bacon*"),
        "liver": ("jetr*", "liver*", "leber*"),
        "fish": ("riba", "ribe", "ribi", "ribu", "ribom", "ribl*", "fish", "fisch*"),
        "tuna": ("tuna*", "tunj*"),
        "salmon": ("losos*", "salmon*", "lachs*"),
        "sardine": ("sardin*",),
        "mackerel": ("skus*", "mackerel*"),
        "anchovy": ("incun*", "anchov*"),
        "shrimp": ("kozic*", "skamp*", "shrimp*", "prawn*"),
    },
    "scent": {
        "lavender": ("lavend*", "lavand*"),
        "rose": ("ruza*",),
        "musk": ("musk", "muschio", "mosus", "musc"),
        "orchid": ("orhid*", "orchid*"),
        "magnolia": ("magnolij*", "magnolia*"),
        "jasmine": ("jasmin*",),
        "freesia": ("frezij*", "freesia*"),
        "lotus": ("lotos*", "lotus*"),
        "sandalwood": ("sandal*",),
        "aloe": ("aloe",),
        "eucalyptus": ("eukalipt*", "eucalypt*"),
    },
    "colour": {
        "white": (
            "bel",
            "bela",
            "belo",
            "beli",
            "bele",
            "belog",
            "belom",
            "belim",
            "bijel*",
            "white",
            "bianco",
            "bianca",
            "blanc",
            "weiss",
        ),  # fmt: skip
        "red": ("crven*", "crv", "red", "rosso", "rouge", "-crvenil*"),
        "rose": ("rose", "roze", "roza", "rozi", "pink"),
        "blue": ("plav*", "blue", "azzurr*", "-plavus*"),
        "black": ("crn", "crni", "crna", "crne", "crnog", "crnom", "black", "nero"),
        "green": ("zelen*", "green", "-zelenis*"),
        "yellow": ("zut*", "yellow"),
        "brown": ("smedj*", "braon", "brown"),
    },
    "diet": {
        "zero": ("zero",),
        "light": ("light", "lite", "lajt"),
        "lactose_free": ("bez laktoz*", "bezlaktoz*", "lactose free", "lactosefree"),
        "sugar_free": ("bez secer*", "bezsecer*", "sugar free", "sugarfree"),
        "alcohol_free": (
            "bezalkohol*",
            "bez alkohol*",
            "nealkohol*",
            "alkoholfrei",
            "alcohol free",
            "alcoholfree",
            "non alcoholic",
        ),  # fmt: skip
        "decaf": ("decaf*", "bez kofein*", "bezkofein*"),
        "gluten_free": ("bezgluten*", "bez gluten*", "gluten free", "glutenfree", "glutenfrei"),
        "fat_free": ("bez masti", "fat free", "fatfree"),
        "vegan": ("vegan*",),
        "with_pulp": ("sa pulp*", "s pulp*", "with pulp*"),
        "protein": ("protein", "proteinsk*"),
        "wholegrain": (
            "integral*",
            "integ",
            "wholegrain",
            "wholemeal",
            "whole grain",
            "vollkorn*",
            "celog zrna",
            "celozrn*",
        ),  # fmt: skip
    },
    "assortment": {
        "mixed": ("mesan*", "mix", "mixed", "miks"),
    },
}

_PERCENT = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*%")
_ALCOHOL_FREE = re.compile(r"(?<![\d.,])0[.,]0(?!\d)|(?<![\d.,])0[.,]0+\s*%")


def _word_matches(entry: str, word: str) -> bool:
    return word.startswith(entry[:-1]) if entry.endswith("*") else word == entry


# Index of the table by the first word of each pattern: whole words and stems map to
# (concept id, the rest of the pattern), so a text word is looked up instead of scanned.
_WHOLE: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
_STEMS: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
_VETOES: dict[str, tuple[str, ...]] = {}
for _dimension_name, _concepts in _VOCABULARY.items():
    for _concept, _entries in _concepts.items():
        _id = f"{_dimension_name}:{_concept}"
        _VETOES[_id] = tuple(e[1:] for e in _entries if e.startswith("-"))
        for _entry in _entries:
            if _entry.startswith("-"):
                continue
            _first, *_rest = _entry.split()
            _index = _STEMS if _first.endswith("*") else _WHOLE
            _index.setdefault(_first.rstrip("*"), []).append((_id, tuple(_rest)))
_LONGEST_STEM = max(map(len, _STEMS))


def _percent_concepts(text: str) -> set[str]:
    found = set()
    for raw in _PERCENT.findall(text):
        value = Decimal(raw.replace(",", "."))
        if value == 0 and re.search("[.,]", raw):
            continue
        found.add(f"percent:{value.normalize():f}")
    return found


def variant_concepts(text: str, ignore: Sequence[str] = ()) -> frozenset[str]:
    """Concept ids named in text, e.g. {"flavour:strawberry", "diet:zero", "percent:2.8"}.

    ``ignore`` are brand names: their words are removed first.
    """
    return _concepts(text, tuple(ignore))


@lru_cache(maxsize=4096)
def _concepts(text: str, ignore: tuple[str, ...]) -> frozenset[str]:
    skip = {word for brand in ignore for word in header_key(brand).split()}
    words = [w for w in header_key(text).split() if w not in skip]
    found = _percent_concepts(text)
    if _ALCOHOL_FREE.search(text):
        found.add("diet:alcohol_free")
    for i, word in enumerate(words):
        candidates = list(_WHOLE.get(word, ()))
        for length in range(1, min(len(word), _LONGEST_STEM) + 1):
            candidates += _STEMS.get(word[:length], ())
        for concept_id, rest in candidates:
            if concept_id in found:
                continue
            following = words[i + 1 : i + 1 + len(rest)]
            if len(following) == len(rest) and all(map(_word_matches, rest, following)):
                if not any(_word_matches(veto, word) for veto in _VETOES[concept_id]):
                    found.add(concept_id)
    return frozenset(found)


@dataclass(frozen=True)
class VariantCheck:
    matched: frozenset[str]  # product concepts the text also names
    missing: frozenset[str]  # product concepts the text doesn't name
    conflicting: frozenset[str]  # text concepts that contradict the product
    extra: frozenset[str]  # text concepts in an unmarked dimension where the product names none


def _dimension(concepts: frozenset[str], dimension: str) -> frozenset[str]:
    return frozenset(c for c in concepts if c.startswith(f"{dimension}:"))


def compare_variants(names: Sequence[str], text: str, brands: Sequence[str] = ()) -> VariantCheck:
    """Compare the concepts of every product name with those of a result text."""
    product = frozenset().union(*(variant_concepts(n, brands) for n in names))
    found = variant_concepts(text, brands)
    conflicting: set[str] = set()
    missing: set[str] = set()
    extra: set[str] = set()
    for dimension in _VOCABULARY.keys() | {"percent"}:
        p, t = _dimension(product, dimension), _dimension(found, dimension)
        if dimension == "percent":
            if p and t and p.isdisjoint(t):
                conflicting |= t
            elif p and not t:
                missing |= p
        elif dimension == "diet" or p:
            conflicting |= t - p
            missing |= p - t
        else:
            extra |= t
    return VariantCheck(
        product & found, frozenset(missing), frozenset(conflicting), frozenset(extra)
    )
