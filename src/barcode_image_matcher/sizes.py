"""Pack-size parsing from free-text product names.

Names carry the size as text: ``400G``, ``0,2kg``, ``6x0,5L``, ``10 KOM``, ``1Л``. The parser
finds every number + unit token, then picks one:

1. tokens inside parentheses are ignored when there are tokens outside them
   (``Ajvar (OM 690g) 720ml``: drained weight in brackets, pack size outside);
2. weight and volume beat piece counts (``Ariel 5,2kg/80 pranja``);
3. the last remaining token wins (chain names often end with the declared pack size);
4. if a multipack (``4x125g``) anywhere in the name has the same total, it is returned instead,
   because it says more.

Percentages, numbers glued to letters (``7DAYS``, ``MK30``) and units followed by letters
(``85l.MK10``) are not sizes. Units: ``g`` (from g, kg), ``ml`` (from ml, cl, dl, l) and ``pcs``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

# unit spelling (lower case) -> (canonical unit, factor to the canonical unit)
_UNITS: dict[str, tuple[str, int]] = {}
for _spellings, _unit, _factor in [
    (("g", "gr", "grm", "gram", "grama", "г", "гр"), "g", 1),
    (("kg", "kgr", "кг"), "g", 1000),
    (("ml", "мл"), "ml", 1),
    (("cl", "цл"), "ml", 10),
    (("dl", "дл"), "ml", 100),
    (("l", "lit", "litar", "litra", "л", "лит"), "ml", 1000),
    (
        (
            "kom", "komad", "komada", "komadi", "ком", "комад", "комада",
            "pcs", "pc", "stk", "ct",
        ),
        "pcs",
        1,
    ),
]:  # fmt: skip
    for _s in _spellings:
        _UNITS[_s] = (_unit, _factor)

_UNIT_ALT = "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
_NUM = r"\d+(?:[.,]\d+)?"
# A token must not start inside a word or a number ...
_START = r"(?<![\w.,])"
# ... and its unit must not run into a word or an abbreviation (``85l.MK10``).
_END = r"(?!\w)(?!\.\w)"

_MULTI = re.compile(
    rf"{_START}(?P<count>\d+)\s*[xX×хХ*]\s*(?P<num>{_NUM})\s*(?P<unit>{_UNIT_ALT}){_END}",
    re.IGNORECASE,
)
_SINGLE = re.compile(rf"{_START}(?P<num>{_NUM})\s*(?P<unit>{_UNIT_ALT}){_END}", re.IGNORECASE)


@dataclass(frozen=True)
class PackSize:
    count: int
    amount: float
    unit: str  # "g" | "ml" | "pcs"

    @property
    def total(self) -> float:
        return self.count * self.amount


@dataclass(frozen=True)
class _Token:
    size: PackSize
    start: int
    end: int
    in_parens: bool
    multipack: bool


def _amount(number: str, unit: str) -> tuple[str, float]:
    canonical, factor = _UNITS[unit.lower()]
    return canonical, float(Decimal(number.replace(",", ".")) * factor)


def _paren_spans(name: str) -> list[tuple[int, int]]:
    spans, opened = [], None
    for i, ch in enumerate(name):
        if ch in "([" and opened is None:
            opened = i
        elif ch in ")]" and opened is not None:
            spans.append((opened, i))
            opened = None
    if opened is not None:
        spans.append((opened, len(name)))
    return spans


def _tokens(name: str) -> list[_Token]:
    parens = _paren_spans(name)

    def inside(pos: int) -> bool:
        return any(a < pos < b for a, b in parens)

    tokens: list[_Token] = []
    taken: list[tuple[int, int]] = []
    for m in _MULTI.finditer(name):
        unit, amount = _amount(m["num"], m["unit"])
        size = PackSize(count=int(m["count"]), amount=amount, unit=unit)
        tokens.append(_Token(size, m.start(), m.end(), inside(m.start()), True))
        taken.append(m.span())
    for m in _SINGLE.finditer(name):
        if any(a <= m.start() < b for a, b in taken):
            continue
        unit, amount = _amount(m["num"], m["unit"])
        tokens.append(
            _Token(PackSize(1, amount, unit), m.start(), m.end(), inside(m.start()), False)
        )
    return sorted(tokens, key=lambda t: t.start)


def parse_size(name: str, unit_hint: str | None = None) -> PackSize | None:
    """Parse the pack size from a product name, or return None if the name has none.

    ``unit_hint`` (the price list's unit of measure) is accepted for callers that have it; the
    name alone decides the result, so a product sold by weight with no size in its name gives
    None even when the hint is ``kg``.
    """
    if not name:
        return None
    tokens = _tokens(name)
    if not tokens:
        return None
    pool = [t for t in tokens if not t.in_parens] or tokens
    measured = [t for t in pool if t.size.unit != "pcs"]
    chosen = (measured or pool)[-1]
    for t in tokens:
        if (
            t.multipack
            and t.size.unit == chosen.size.unit
            and abs(t.size.total - chosen.size.total) <= 0.01 * chosen.size.total
        ):
            return t.size
    return chosen.size
