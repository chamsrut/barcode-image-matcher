"""Checks on image candidates. So far: the clear match that ends a product's search early.

A candidate clearly matches when its text (the result title, or Open Food Facts' name, brands
and quantity) names one of the product's brands as whole words and states the same pack size:
same unit and count, amount within 1 %. A title's last part doesn't count when it names the site
the result came from ("... | Maxi" on maxi.rs), because shop names can be brands too. Products
without a brand or a parsed size never match clearly, so their search runs through every source.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from barcode_image_matcher.pricelists import header_key
from barcode_image_matcher.sizes import PackSize, parse_size

SIZE_TOLERANCE = 0.01
_SEPARATOR = re.compile(r"\s+[|–—-]\s+")


def size_matches(expected: PackSize, text: str) -> bool:
    found = parse_size(text)
    return (
        found is not None
        and found.unit == expected.unit
        and found.count == expected.count
        and abs(found.amount - expected.amount) <= SIZE_TOLERANCE * expected.amount
    )


def brand_matches(brands: Sequence[str], text: str) -> bool:
    """One of ``brands`` appears as whole words; one-letter brands are too ambiguous."""
    words = f" {header_key(text)} "
    return any(len(key := header_key(b)) >= 2 and f" {key} " in words for b in brands)


def is_clear_match(brands: Sequence[str], size: PackSize | None, text: str) -> bool:
    return size is not None and brand_matches(brands, text) and size_matches(size, text)


def without_site_name(title: str, domain: str | None) -> str:
    """``title`` without its last part if that names the site, as "| Maxi" does on maxi.rs.

    A brand's own shop loses real evidence this way ("... | Bio Špajz" on biospajz.rs). For the
    early stop that costs at most one more search, but scoring shouldn't reuse it as a penalty.
    """
    separators = list(_SEPARATOR.finditer(title))
    if not domain or not separators:
        return title
    last = separators[-1]
    tail = header_key(title[last.end() :]).replace(" ", "")
    labels = (header_key(label).replace(" ", "") for label in domain.split(".")[:-1])
    if any(len(label) >= 3 and label != "www" and tail.startswith(label) for label in labels):
        return title[: last.start()]
    return title
