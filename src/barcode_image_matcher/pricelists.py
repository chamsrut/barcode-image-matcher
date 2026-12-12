"""Read retailer price lists in whatever shape they come and map them to the standard columns.

The rulebook prescribes one layout (the 15 columns in ``STANDARD_COLUMNS``), but files from the
chains' own websites differ in encoding, header names, number and date formats and layout.
``read_price_list`` detects the encoding, delimiter and header, maps header variants to the
standard columns and parses each row into typed values plus provenance (chain, store, file,
line). Every difference from the standard is counted in a ``FileReport``. Rows that can't be
used are returned with a reason; nothing is dropped silently.
"""

from __future__ import annotations

import codecs
import csv
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

STANDARD_COLUMNS = [
    "KATEGORIJA",
    "NAZIV KATEGORIJE",
    "Naziv proizvoda",
    "Robna marka",
    "Barkod proizvoda",
    "Jedinica mere",
    "Naziv trgovca - formata",
    "Datum cenovnika",
    "Redovna cena",
    "Cena po jedinici mere",
    "Snižena cena",
    "Datum početka sniženja",
    "Datum kraja sniženja",
    "Stopa PDV",
    "VRSTA_CENOVNIKA",
]

# standard column -> internal field name
FIELD = {
    "KATEGORIJA": "category_code",
    "NAZIV KATEGORIJE": "category_name",
    "Naziv proizvoda": "name",
    "Robna marka": "brand",
    "Barkod proizvoda": "barcode_raw",
    "Jedinica mere": "unit_raw",
    "Naziv trgovca - formata": "retailer_format",
    "Datum cenovnika": "list_date_raw",
    "Redovna cena": "regular_price_raw",
    "Cena po jedinici mere": "unit_price_raw",
    "Snižena cena": "sale_price_raw",
    "Datum početka sniženja": "sale_start_raw",
    "Datum kraja sniženja": "sale_end_raw",
    "Stopa PDV": "vat_raw",
    "VRSTA_CENOVNIKA": "list_type_raw",
}

_CYRILLIC = dict(
    zip(
        "абвгдђежзијклљмнњопрстћуфхцчџш",
        "a b v g d dj e z z i j k l lj m n nj o p r s t c u f h c c dz s".split(),
        strict=True,
    )
)


def header_key(text: str) -> str:
    """Case-, diacritic-, script- and punctuation-insensitive key for matching header names."""
    text = "".join(_CYRILLIC.get(ch, ch) for ch in text.lower()).replace("đ", "dj")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^0-9a-z]+", " ", text).strip()


_HEADER_TO_STANDARD = {header_key(c): c for c in STANDARD_COLUMNS}
# Variants seen in chain files (Maxi, December 2026), mapped to the standard column they hold.
_HEADER_TO_STANDARD.update(
    {
        "prodajna cena": "Redovna cena",
        "datum pocetka promocije": "Datum početka sniženja",
        "datum kraja promocije": "Datum kraja sniženja",
    }
)
# Columns that are not in the standard but carry useful information.
_EXTRA_FIELDS = {"broj prodavnice": "store_id"}

# Brand values that mean "no brand given" (compared with header_key, so "N/A" -> "n a").
BRAND_PLACEHOLDERS = {"brend", "rm nije definisana", "nije definisana", "n a"}

_BANNER = re.compile(r"^=+\s*FILIJALA:\s*(?P<id>[\w-]+)\s+(?P<name>.*?)\s*=+\s*$", re.IGNORECASE)
_FILENAME_DATE = re.compile(r"[_-](?P<date>20\d{6})$")
_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1
    )
}
_MONEY = re.compile(
    r"^(?P<num>[-+]?(?:\d[\d.,]*|[.,]\d+))?\s*(?P<cur>rsd|din\.?)?\s*(?:/\s*(?P<unit>\S+))?$",
    re.IGNORECASE,
)
_QUANTITY = re.compile(r"^\d*[.,]?\d+$")
_UNIT_ALIASES = {"lit": "l", "litar": "l"}


@dataclass
class FileReport:
    path: str
    chain: str
    size_bytes: int = 0
    encoding: str = ""
    bom: bool = False
    line_endings: str = "LF"
    delimiter: str = ";"
    header: list[str] = field(default_factory=list)
    column_map: dict[str, str] = field(default_factory=dict)
    missing_columns: list[str] = field(default_factory=list)
    extra_columns: list[str] = field(default_factory=list)
    unit_column_mode: str = "unit"
    counts: Counter = field(default_factory=Counter)
    value_formats: dict[str, Counter] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    stores: dict[str, str] = field(default_factory=dict)
    list_dates: Counter = field(default_factory=Counter)
    list_date_source: str = ""

    def fmt(self, kind: str, label: str) -> None:
        self.value_formats.setdefault(kind, Counter())[label] += 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "encoding": self.encoding,
            "bom": self.bom,
            "line_endings": self.line_endings,
            "delimiter": self.delimiter,
            "header": self.header,
            "column_map": self.column_map,
            "missing_standard_columns": self.missing_columns,
            "extra_columns": self.extra_columns,
            "unit_column_holds": self.unit_column_mode,
            "row_counts": dict(sorted(self.counts.items())),
            "value_formats": {
                k: dict(v.most_common()) for k, v in sorted(self.value_formats.items())
            },
            "notes": self.notes,
        }


@dataclass
class ParsedFile:
    report: FileReport
    rows: pl.DataFrame
    rejected: pl.DataFrame


# ---------------------------------------------------------------- decoding and splitting


def _decode(data: bytes, report: FileReport) -> list[str]:
    """Decode to lines. Whole-file UTF-8 first; otherwise line by line, UTF-8 or Windows-1250."""
    if data.startswith(codecs.BOM_UTF8):
        report.bom = True
        data = data[len(codecs.BOM_UTF8) :]
    if b"\r\n" in data:
        report.line_endings = "CRLF"
        data = data.replace(b"\r\n", b"\n")
    try:
        lines = data.decode("utf-8").split("\n")
        report.encoding = "utf-8"
    except UnicodeDecodeError:
        lines, per_line = [], Counter()
        for raw in data.split(b"\n"):
            if raw.isascii():
                lines.append(raw.decode("ascii"))
                continue
            try:
                lines.append(raw.decode("utf-8"))
                per_line["utf-8"] += 1
            except UnicodeDecodeError:
                try:
                    lines.append(raw.decode("cp1250"))
                    per_line["cp1250"] += 1
                except UnicodeDecodeError:
                    lines.append(raw.decode("cp1250", errors="replace"))
                    per_line["undecodable"] += 1
        report.encoding = "cp1250" if not per_line["utf-8"] else "mixed cp1250/utf-8"
        for enc, n in per_line.items():
            report.counts[f"lines_{enc.replace('-', '')}"] += n
        if per_line["utf-8"]:
            report.notes.append(
                f"Mostly Windows-1250, but {per_line['utf-8']} lines are UTF-8; "
                "decoded line by line."
            )
        if per_line["undecodable"]:
            report.notes.append(
                f"{per_line['undecodable']} lines could not be decoded cleanly "
                "(characters replaced)."
            )
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _detect_delimiter(header_line: str) -> str:
    candidates = [";", ",", "\t", "|"]
    return max(candidates, key=header_line.count)


# ---------------------------------------------------------------- value parsing


def _clean_text(value: str, report: FileReport) -> str:
    cleaned = unicodedata.normalize("NFC", value)
    if cleaned != value:
        report.counts["fields_unicode_normalized"] += 1
    stripped = " ".join(cleaned.split())
    if stripped != cleaned:
        report.counts["fields_with_stray_whitespace"] += 1
    return stripped


def parse_money(text: str, report: FileReport, kind: str) -> tuple[float | None, str | None]:
    """Parse ``549,99``, ``549.99 rsd``, ``1333.32 rsd/kg``, ``.5 rsd``. Returns (value, unit)."""
    text = text.strip()
    if not text:
        report.fmt(kind, "empty")
        return None, None
    m = _MONEY.match(text)
    if not m or not m["num"]:
        report.fmt(kind, "no number")
        return None, (m["unit"].lower() if m and m["unit"] else None)
    num = m["num"]
    if "," in num and "." in num:
        label, num = "thousands '.', decimal ','", num.replace(".", "").replace(",", ".")
    elif "," in num:
        label, num = "decimal comma", num.replace(",", ".")
    elif "." in num:
        label = "decimal point, no leading zero" if num.startswith(".") else "decimal point"
    else:
        label = "integer"
    if m["cur"]:
        label += " + 'rsd'"
    if m["unit"]:
        label += " + '/unit'"
    report.fmt(kind, label)
    return float(num), (m["unit"].lower().rstrip(".") if m["unit"] else None)


def parse_date(text: str, report: FileReport, kind: str) -> date | None:
    text = text.strip()
    if not text:
        report.fmt(kind, "empty")
        return None
    patterns = [
        (r"(\d{1,2})-(\d{1,2})-(\d{4})", "DD-MM-YYYY", "dmy"),
        (r"(\d{1,2})\.(\d{1,2})\.(\d{4})\.?", "DD.MM.YYYY", "dmy"),
        (r"(\d{1,2})/(\d{1,2})/(\d{4})", "DD/MM/YYYY", "dmy"),
        (r"(\d{4})-(\d{2})-(\d{2})", "YYYY-MM-DD", "ymd"),
        (r"(\d{1,2})-([A-Za-z]{3})-(\d{2})", "DD-MON-YY", "dmony"),
    ]
    for pattern, label, order in patterns:
        m = re.fullmatch(pattern, text)
        if not m:
            continue
        try:
            if order == "dmy":
                value = date(int(m[3]), int(m[2]), int(m[1]))
            elif order == "ymd":
                value = date(int(m[1]), int(m[2]), int(m[3]))
            else:
                value = date(2000 + int(m[3]), _MONTHS[m[2].lower()], int(m[1]))
        except (ValueError, KeyError):
            break
        report.fmt(kind, label)
        return value
    report.fmt(kind, "unparseable")
    return None


# Lidl's names carry internal tokens such as MK30, SK2 or MK14,7 (meaning unknown).
_INTERNAL_CODE = re.compile(r"\b[MS]K\d+(?:[.,]\d+)?\b")


def strip_internal_codes(name: str) -> str:
    """The name without Lidl's internal tokens (``MK30``, ``SK2``, ``MK14,7``), spaces collapsed."""
    return " ".join(_INTERNAL_CODE.sub(" ", name).split())


def is_brand_placeholder(brand: str) -> bool:
    """True for filler brands such as "Brend", "RM NIJE DEFINISANA", "N/A" or "-"."""
    key = header_key(brand)
    return bool(brand.strip()) and (not key or key in BRAND_PLACEHOLDERS)


def normalize_unit(text: str | None) -> str | None:
    if not text:
        return None
    unit = text.strip().lower().rstrip(".")
    return _UNIT_ALIASES.get(unit, unit) or None


def normalize_list_type(text: str) -> str:
    key = header_key(text)
    if not key:
        return "not_stated"
    if key == "vazeci cenovnik":
        return "current"
    if key == "mesecni presek":
        return "monthly_snapshot"
    return f"other:{text.strip()}"


def store_from_filename(stem: str) -> tuple[str, date | None]:
    """``MEGA_MAXI_01_VILINE_VODE_BB_PALILULA_BEOGRAD_20261212`` -> (label, 2026-12-12)."""
    m = _FILENAME_DATE.search(stem)
    list_date = None
    if m:
        d = m["date"]
        try:
            list_date = date(int(d[:4]), int(d[4:6]), int(d[6:]))
        except ValueError:
            list_date = None
        stem = stem[: m.start()]
    return " ".join(stem.replace("_", " ").split()), list_date


def clean_store_name(text: str) -> str:
    text = " ".join(text.split())
    return re.sub(r"\s+,", ",", text)


# ---------------------------------------------------------------- the reader


_ROW_SCHEMA = {
    "chain": pl.Utf8,
    "source_file": pl.Utf8,
    "line_no": pl.Int64,
    "store_id": pl.Utf8,
    "store_name": pl.Utf8,
    "list_date": pl.Date,
    "category_code": pl.Utf8,
    "category_name": pl.Utf8,
    "name": pl.Utf8,
    "brand": pl.Utf8,
    "barcode_raw": pl.Utf8,
    "unit_raw": pl.Utf8,
    "unit": pl.Utf8,
    "pack_qty": pl.Float64,
    "retailer_format": pl.Utf8,
    "regular_price": pl.Float64,
    "unit_price": pl.Float64,
    "unit_price_unit": pl.Utf8,
    "sale_price": pl.Float64,
    "sale_start": pl.Date,
    "sale_end": pl.Date,
    "vat_rate": pl.Float64,
    "list_type": pl.Utf8,
}
_REJECT_SCHEMA = {
    "chain": pl.Utf8,
    "source_file": pl.Utf8,
    "line_no": pl.Int64,
    "reason": pl.Utf8,
    "raw": pl.Utf8,
}


def read_price_list(path: Path, chain: str, display_path: str | None = None) -> ParsedFile:
    report = FileReport(path=display_path or str(path), chain=chain)
    data = path.read_bytes()
    report.size_bytes = len(data)
    lines = _decode(data, report)
    if not lines:
        report.notes.append("File is empty.")
        return ParsedFile(
            report, pl.DataFrame(schema=_ROW_SCHEMA), pl.DataFrame(schema=_REJECT_SCHEMA)
        )

    report.delimiter = _detect_delimiter(lines[0])
    parsed_lines = list(csv.reader(lines, delimiter=report.delimiter))
    header = [_clean_text(h, report) for h in parsed_lines[0]]
    report.header = header

    # Map header names to standard columns (or known extras).
    col_field: dict[int, str] = {}
    for i, name in enumerate(header):
        key = header_key(name)
        if key in _HEADER_TO_STANDARD:
            standard = _HEADER_TO_STANDARD[key]
            col_field[i] = FIELD[standard]
            report.column_map[name] = standard
        elif key in _EXTRA_FIELDS:
            col_field[i] = _EXTRA_FIELDS[key]
            report.column_map[name] = f"(not standard) {_EXTRA_FIELDS[key]}"
            report.extra_columns.append(name)
        else:
            report.column_map[name] = "(unmapped, ignored)"
            report.extra_columns.append(name)
    mapped = set(report.column_map.values())
    report.missing_columns = [c for c in STANDARD_COLUMNS if c not in mapped]
    renamed = [
        f"'{raw}' -> '{std}'"
        for raw, std in report.column_map.items()
        if std in STANDARD_COLUMNS and raw != std
    ]
    if renamed:
        report.notes.append("Header names differ from the standard: " + "; ".join(renamed) + ".")

    # First pass: classify lines into data rows, store banners, empty rows and ragged rows.
    stem_label, filename_date = store_from_filename(path.stem)
    rows: list[tuple[int, list[str]]] = []
    rejected: list[dict[str, Any]] = []
    line_store: dict[int, str] = {}
    current_banner: str | None = None
    for line_no, fields in enumerate(parsed_lines[1:], start=2):
        report.counts["lines"] += 1
        banner = _BANNER.match(fields[0].strip()) if fields else None
        if banner:
            current_banner = banner["id"]
            report.stores[banner["id"]] = clean_store_name(banner["name"])
            report.counts["store_banner_rows"] += 1
            continue
        if all(f.strip() in ("", "'") for f in fields):
            report.counts["empty_rows"] += 1
            continue
        if len(fields) != len(header):
            report.counts["ragged_rows"] += 1
            rejected.append(
                {
                    "chain": chain,
                    "source_file": report.path,
                    "line_no": line_no,
                    "reason": f"ragged_row ({len(fields)} fields, header has {len(header)})",
                    "raw": report.delimiter.join(fields),
                }
            )
            continue
        report.counts["data_rows"] += 1
        rows.append((line_no, fields))
        if current_banner is not None:
            line_store[line_no] = current_banner

    # Does "Jedinica mere" hold a unit (kg, l, kom) or a quantity (.6, 1)? Maxi puts the pack
    # quantity there and the unit in the unit-price suffix ("1333.32 rsd/kg").
    unit_idx = next((i for i, f in col_field.items() if f == "unit_raw"), None)
    if unit_idx is not None and rows:
        values = [r[unit_idx].strip() for _, r in rows if r[unit_idx].strip()]
        numeric = sum(1 for v in values if _QUANTITY.match(v))
        if values and numeric / len(values) >= 0.9:
            report.unit_column_mode = "quantity"
            report.notes.append(
                "'Jedinica mere' holds the pack quantity in the unit-price unit (e.g. '.6' with "
                "'rsd/kg'), not a unit; the unit is taken from the unit-price suffix."
            )

    has = set(col_field.values())
    if "list_date_raw" in has:
        report.list_date_source = "column"
    elif filename_date:
        report.list_date_source = "file name"
        report.notes.append(
            "No 'Datum cenovnika' column; price-list date taken from the file name."
        )
    else:
        report.list_date_source = "unknown"
        report.notes.append("No price-list date in the file or its name.")
    if "list_type_raw" not in has:
        report.notes.append("No 'VRSTA_CENOVNIKA' column; all rows treated as the current list.")
    if "store_id" in has:
        store_source = "column"
    elif "retailer_format" in has:
        store_source = "retailer_format"
    else:
        store_source = "file name"
        report.stores[stem_label] = stem_label
        report.notes.append(f"Store identified from the file name: '{stem_label}'.")

    # Second pass: typed values.
    records: list[dict[str, Any]] = []
    for line_no, fields in rows:
        raw = {f: _clean_text(fields[i], report) for i, f in col_field.items()}
        rec: dict[str, Any] = {"chain": chain, "source_file": report.path, "line_no": line_no}

        if store_source == "column":
            store_id = raw.get("store_id") or line_store.get(line_no)
            if (
                raw.get("store_id")
                and line_no in line_store
                and raw["store_id"] != line_store[line_no]
            ):
                report.counts["store_id_differs_from_banner"] += 1
        elif store_source == "retailer_format":
            store_id = raw.get("retailer_format") or stem_label
            report.stores.setdefault(store_id, store_id)
        else:
            store_id = stem_label
        rec["store_id"] = store_id
        rec["store_name"] = report.stores.get(store_id or "", store_id)

        if report.list_date_source == "column":
            rec["list_date"] = parse_date(raw.get("list_date_raw", ""), report, "Datum cenovnika")
        else:
            rec["list_date"] = filename_date
        if rec["list_date"]:
            report.list_dates[rec["list_date"].isoformat()] += 1

        for f in ("category_code", "category_name", "name", "retailer_format"):
            rec[f] = raw.get(f) or None
        brand = raw.get("brand") or ""
        if is_brand_placeholder(brand):
            report.counts["brand_placeholder"] += 1
            brand = ""
        elif not brand:
            report.counts["brand_empty"] += 1
        rec["brand"] = brand or None

        barcode = raw.get("barcode_raw", "")
        if barcode.startswith("'"):
            report.counts["barcode_leading_apostrophe"] += 1
        rec["barcode_raw"] = barcode or None

        rec["regular_price"], _ = parse_money(
            raw.get("regular_price_raw", ""), report, "Redovna cena"
        )
        rec["unit_price"], suffix_unit = parse_money(
            raw.get("unit_price_raw", ""), report, "Cena po jedinici mere"
        )
        rec["sale_price"], _ = parse_money(raw.get("sale_price_raw", ""), report, "Snižena cena")
        rec["unit_raw"] = raw.get("unit_raw") or None
        if report.unit_column_mode == "quantity":
            qty = (raw.get("unit_raw") or "").replace(",", ".")
            rec["pack_qty"] = float(qty) if qty and _QUANTITY.match(qty) else None
            rec["unit"] = normalize_unit(suffix_unit)
        else:
            rec["pack_qty"] = None
            rec["unit"] = normalize_unit(raw.get("unit_raw"))
        rec["unit_price_unit"] = normalize_unit(suffix_unit) or rec["unit"]

        rec["sale_start"] = parse_date(
            raw.get("sale_start_raw", ""), report, "Datum početka sniženja"
        )
        rec["sale_end"] = parse_date(raw.get("sale_end_raw", ""), report, "Datum kraja sniženja")
        vat = raw.get("vat_raw", "").replace("%", "").replace(",", ".").strip()
        rec["vat_rate"] = float(vat) if vat and _QUANTITY.match(vat) else None
        rec["list_type"] = normalize_list_type(raw.get("list_type_raw", ""))
        records.append(rec)

    if report.counts["barcode_leading_apostrophe"]:
        report.notes.append("Barcodes carry a leading apostrophe (spreadsheet text marker).")
    if report.counts["store_banner_rows"]:
        report.notes.append(
            "Each store's block starts with a banner row ('==== FILIJALA: <no> <name> ===='); "
            f"{report.counts['store_banner_rows']} banners, "
            f"{report.counts['empty_rows']} empty rows."
        )

    rows_df = (
        pl.DataFrame(records, schema=_ROW_SCHEMA) if records else pl.DataFrame(schema=_ROW_SCHEMA)
    )
    rejected_df = (
        pl.DataFrame(rejected, schema=_REJECT_SCHEMA)
        if rejected
        else pl.DataFrame(schema=_REJECT_SCHEMA)
    )
    return ParsedFile(report, rows_df, rejected_df)
