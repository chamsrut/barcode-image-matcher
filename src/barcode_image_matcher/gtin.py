"""Barcode (GTIN) normalization, check-digit validation and classification."""

from __future__ import annotations

import re
from typing import Literal

GtinKind = Literal["invalid", "in_store", "serbian", "other"]

_ASCII_DIGITS = re.compile(r"[0-9]+")
_FLOAT_ARTEFACT = re.compile(r"([0-9]+)\.0+")


def normalize_gtin(raw: object) -> str | None:
    """Return the barcode as an 8- or 13-digit string, or None if it can't be trusted.

    - surrounding whitespace and a trailing ``.0`` (spreadsheet float artefact) are removed;
    - 13 digits are kept, 12 (UPC-A) are left-padded to 13, 14 with a leading 0 lose it;
    - 8 digits (EAN-8) are kept;
    - scientific notation, other lengths and anything that isn't plain digits give None.
    """
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    artefact = _FLOAT_ARTEFACT.fullmatch(text)
    if artefact:
        text = artefact.group(1)
    if not _ASCII_DIGITS.fullmatch(text):
        return None
    if len(text) == 14 and text.startswith("0"):
        text = text[1:]
    elif len(text) == 12:
        text = "0" + text
    if len(text) in (8, 13):
        return text
    return None


def is_valid_gtin(code: str) -> bool:
    """True if ``code`` is an 8-, 12-, 13- or 14-digit string with a correct GS1 check digit."""
    if not isinstance(code, str) or len(code) not in (8, 12, 13, 14):
        return False
    if not _ASCII_DIGITS.fullmatch(code):
        return False
    *body, check = (int(c) for c in code)
    # Weights alternate 3, 1, 3, ... starting from the digit next to the check digit.
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def is_in_store_code(code: str) -> bool:
    """13-digit codes starting with 2, 02 or 04: variable-measure or store-internal numbers."""
    return len(code) == 13 and (code.startswith("2") or code[:2] in ("02", "04"))


def classify_gtin(code: str | None) -> GtinKind:
    """Classify a normalized code: invalid | in_store | serbian (GS1 prefix 860) | other."""
    if not code or not is_valid_gtin(code):
        return "invalid"
    if is_in_store_code(code):
        return "in_store"
    if code.startswith("860"):
        return "serbian"
    return "other"
