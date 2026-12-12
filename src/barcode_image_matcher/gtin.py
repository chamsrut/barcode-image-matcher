"""Barcode (GTIN) normalization, check-digit validation and classification."""

from __future__ import annotations

import re
from typing import Literal

GtinKind = Literal["invalid", "in_store", "serbian", "other"]

_ASCII_DIGITS = re.compile(r"[0-9]+")
_FLOAT_ARTEFACT = re.compile(r"([0-9]+)\.0+")


def normalize_gtin(raw: object) -> str | None:
    """Return the barcode as an 8- or 13-digit string, or None if it can't be trusted.

    - surrounding whitespace, a leading apostrophe (spreadsheet text marker) and a trailing
      ``.0`` (spreadsheet float artefact) are removed;
    - 13 digits are kept, 12 (UPC-A) are left-padded to 13, 11 (UPC-A that lost its leading
      zero when stored as a number) are left-padded to 13, 14 with a leading 0 lose it;
    - an EAN-8 written in a 13-digit field (``00000`` + 8 digits) goes back to its 8 digits,
      so the same product dedupes across chains; 8 digits are kept;
    - all zeros (a placeholder), scientific notation, other lengths and anything that isn't
      plain digits give None.
    """
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip().removeprefix("'")
    artefact = _FLOAT_ARTEFACT.fullmatch(text)
    if artefact:
        text = artefact.group(1)
    if not _ASCII_DIGITS.fullmatch(text) or not text.strip("0"):
        return None
    if len(text) == 14 and text.startswith("0"):
        text = text[1:]
    elif len(text) in (11, 12):
        text = text.zfill(13)
    if len(text) == 13 and text.startswith("00000"):
        text = text[5:]
    if len(text) in (8, 13):
        return text
    return None


def is_valid_gtin(code: str) -> bool:
    """True if ``code`` is an 8-, 12-, 13- or 14-digit string with a correct GS1 check digit."""
    if not isinstance(code, str) or len(code) not in (8, 12, 13, 14):
        return False
    if not _ASCII_DIGITS.fullmatch(code) or not code.strip("0"):
        return False
    *body, check = (int(c) for c in code)
    # Weights alternate 3, 1, 3, ... starting from the digit next to the check digit.
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def is_in_store_code(code: str) -> bool:
    """13-digit codes starting with 2, 02 or 04: variable-measure or store-internal numbers."""
    return len(code) == 13 and (code.startswith("2") or code[:2] in ("02", "04"))


def classify_gtin(code: str | None) -> GtinKind:
    """Classify a normalized code: invalid | in_store | serbian (GS1 prefix 860) | other.

    In-store codes are recognised by prefix before the check digit is tested: variable-measure
    templates often have the weight digits zeroed, so their check digit is meaningless.
    """
    if not code or not _ASCII_DIGITS.fullmatch(code):
        return "invalid"
    if is_in_store_code(code):
        return "in_store"
    if not is_valid_gtin(code):
        return "invalid"
    if code.startswith("860"):
        return "serbian"
    return "other"
