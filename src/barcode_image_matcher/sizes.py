"""Pack-size parsing from free-text product names.

Names carry the size as text: ``400G``, ``0,2kg``, ``6x0,5L``, ``10 KOM``, ``1Л``. The parser
finds every number + unit token, then picks one:

1. tokens inside parentheses or right after a ``+`` are set aside when there are others
   (``Ajvar (OM 690g) 720ml``: drained weight in brackets; ``Vegeta 950g+150g gratis``);
2. weight and volume beat piece counts (``Ariel 5,2kg/80 pranja``, ``Indomie 5/1 350g``);
3. the last remaining token wins (chain names often end with the declared pack size);
4. if a multipack (``4x125g``) anywhere in the name has the same total, it is returned instead,
   because it says more.

A size may follow a letter or an abbreviation dot, because truncated names glue it to the
previous word (``Hipp190g``, ``Domaine de la B.0,75l``). Percentages, numbers without a unit
(``7DAYS``, ``MK30``) and units followed by letters (``85l.MK10``) are not sizes. Piece counts
also come as ``N/1`` (``Escajg 12/1``: 12 pieces). Units: ``g`` (from g, kg), ``ml`` (from ml,
cl, dl, l) and ``pcs``. A comma-separated list of sizes (``90g,95g,100g``) means one code
covers several variants, so it gives None.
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
            "pcs", "pc", "stk", "ct", "listić", "listića", "listova",
        ),
        "pcs",
        1,
    ),
]:  # fmt: skip
    for _s in _spellings:
        _UNITS[_s] = (_unit, _factor)

_UNIT_ALT = "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
_NUM = r"\d+(?:[.,]\d+)?"
# A token must not start inside a number (``2,8%``, ``8.11``) ...
_START = r"(?<!\d)(?<!\d[.,])"
# ... and its unit must not run into a word or an abbreviation (``85l.MK10``).
_END = r"(?!\w)(?!\.\w)"

_MULTI = re.compile(
    rf"{_START}(?P<count>\d+)\s*[xX×хХ*]\s*(?P<num>{_NUM})\s*(?P<unit>{_UNIT_ALT}){_END}",
    re.IGNORECASE,
)
_SINGLE = re.compile(rf"{_START}(?P<num>{_NUM})\s*(?P<unit>{_UNIT_ALT}){_END}", re.IGNORECASE)
# "N/1": N pieces per pack. "1/72" (a scale) and "33/20" are not.
_PER_PACK = re.compile(rf"{_START}(?P<count>\d+)\s*/\s*1(?!\d)(?![.,]\d)")


def format_amount(amount: float) -> str:
    """``amount`` as short as ``:g`` writes it, but never in exponent form (1.5e+06)."""
    text = f"{amount:g}"
    return f"{amount:f}".rstrip("0").rstrip(".") if "e" in text else text


@dataclass(frozen=True)
class PackSize:
    count: int
    amount: float
    unit: str  # "g" | "ml" | "pcs"

    @property
    def total(self) -> float:
        return self.count * self.amount

    def __str__(self) -> str:
        amount = f"{format_amount(self.amount)} {self.unit}"
        return f"{self.count}x{amount}" if self.count > 1 else amount


@dataclass(frozen=True)
class _Token:
    size: PackSize
    start: int
    end: int
    secondary: bool  # in parentheses or right after a "+"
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

    def secondary(pos: int) -> bool:
        in_parens = any(a < pos < b for a, b in parens)
        return in_parens or name[:pos].rstrip().endswith("+")

    tokens: list[_Token] = []
    taken: list[tuple[int, int]] = []
    for m in _MULTI.finditer(name):
        unit, amount = _amount(m["num"], m["unit"])
        size = PackSize(count=int(m["count"]), amount=amount, unit=unit)
        tokens.append(_Token(size, m.start(), m.end(), secondary(m.start()), True))
        taken.append(m.span())
    for m in _SINGLE.finditer(name):
        if any(a <= m.start() < b for a, b in taken):
            continue
        unit, amount = _amount(m["num"], m["unit"])
        tokens.append(
            _Token(PackSize(1, amount, unit), m.start(), m.end(), secondary(m.start()), False)
        )
        taken.append(m.span())
    for m in _PER_PACK.finditer(name):
        if any(a <= m.start() < b for a, b in taken) or int(m["count"]) == 0:
            continue
        size = PackSize(1, float(m["count"]), "pcs")
        tokens.append(_Token(size, m.start(), m.end(), secondary(m.start()), False))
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
    # "90g,95g,100g": one code listed with several variants, so there is no single size.
    for a, b in zip(tokens, tokens[1:], strict=False):
        if name[a.end : b.start].strip() == ",":
            return None
    pool = [t for t in tokens if not t.secondary] or tokens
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


def find_sizes(text: str) -> list[PackSize]:
    """Every size token ``parse_size`` sees in ``text``, in text order; a multipack once."""
    return [token.size for token in _tokens(text)]


def remove_sizes(name: str) -> str:
    """The name without the size tokens ``parse_size`` sees, with whitespace collapsed."""
    parts, last = [], 0
    for token in _tokens(name):
        parts.append(name[last : token.start])
        last = token.end
    parts.append(name[last:])
    return " ".join("".join(parts).split())
