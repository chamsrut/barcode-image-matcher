"""Price-list reader: format detection and mapping to the standard columns.

The fixtures are small files in the layout of each real source; some rows are taken from
the real price lists, others are made up.
"""

import datetime as dt

import pytest

from barcode_image_matcher.pricelists import (
    STANDARD_COLUMNS,
    header_key,
    is_brand_placeholder,
    read_price_list,
    store_from_filename,
    strip_internal_codes,
)
from barcode_image_matcher.sources import manual

LIDL_HEADER = (
    "Broj prodavnice;Naziv proizvoda;Robna marka;Barkod proizvoda;Jedinica mere;"
    "Datum cenovnika;Redovna cena;Cena po jedinici mere;Snižena cena;"
    "Datum početka sniženja;Datum kraja sniženja;Stopa PDV"
)


def lidl_bytes() -> bytes:
    cp = [
        LIDL_HEADER,
        "====== FILIJALA: 101  Zrenjanin - Pere Dobrinovića , Pere Dobrinovića 37 , Zrenjanin "
        "======;;;';;;;;;;;",
        ";;;';;;;;;;;",
        "101; Čokolada mlečna MK30 100g;Brend;'4006381333931;kg;11-12-2026;129,99;1299,90;;;;20",
        '101;"Kobasica ""natur"" MK20 400g";Šumadija;\'0000054491472;g;11-12-2026;349,99;874,98;'
        "299,99;10-12-2026;16-12-2026;20",
        "====== FILIJALA: 103  Niš - Vizantijski bulevar , Vizantijski bulevar 47 , Niš "
        "======;;;';;;;;;;;",
        "103;Ananas, komad 1Stk.;RM NIJE DEFINISANA;'0000000000000;kom.;11-12-2026;339,99;339,99;"
        ";;;10",
    ]
    data = "\n".join(cp).encode("cp1250") + b"\n"
    # One line in UTF-8 inside the Windows-1250 file, with a combining accent (c + U+0301).
    utf8_line = "103;Kal.pistaći 250g;Alesto;'4335619014442;g;11-12-2026;549,99;2199,96;;;;20\n"
    return data + utf8_line.encode("utf-8")


MAXI_HEADER = (
    "NAZIV PROIZVODA;ROBNA MARKA;BARKOD PROIZVODA;JEDINICA MERE;PRODAJNA CENA;"
    "CENA PO JEDINICI MERE;SNIZENA CENA;DATUM POCETKA PROMOCIJE;DATUM KRAJA PROMOCIJE;"
    "VRSTA CENOVNIKA"
)


def maxi_bytes() -> bytes:
    lines = [
        MAXI_HEADER,
        "Svinjska plecka 600g;Excellent;8600197460803;.6;799.99 rsd;1333.32 rsd/kg;699.99 rsd;"
        "10-DEC-26;16-DEC-26;VAŽEĆI_CENOVNIK",
        "Domace junece grudi MK;Maxi mesara  bulk;2822149;1;1099.99 rsd;1099.99 rsd/kg;;;;"
        "VAŽEĆI_CENOVNIK",
        "Set igracaka;;35051542629;1; rsd; rsd/kom;;;;VAŽEĆI_CENOVNIK",
    ]
    return b"\xef\xbb\xbf" + "\n".join(lines).encode("utf-8") + b"\n"


def portal_bytes() -> bytes:
    header = ";".join(STANDARD_COLUMNS)
    rows = [
        "01;Mleko;Mleko 2,8% 1L;Imlek;8600001234569;l;Maxi - Beograd;01-12-2026;129.99;129.99;"
        ";;;10;VAŽEĆI_CENOVNIK",
        "01;Mleko;Mleko 2,8% 1L;Imlek;8600001234569;l;Maxi - Beograd;01-11-2026;119.99;119.99;"
        ";;;10;MESEČNI_PRESEK",
        "01;Mleko;Mleko 2,8% 1L;Imlek;8600001234569;l;Maxi - Beograd",  # ragged
    ]
    return ("\n".join([header, *rows]) + "\n").encode("utf-8")


@pytest.fixture
def lidl_file(tmp_path):
    path = tmp_path / "lidl" / "Lidl_cenovnik_proizvoda_po_prodavnicama.csv"
    path.parent.mkdir()
    path.write_bytes(lidl_bytes())
    return path


@pytest.fixture
def maxi_file(tmp_path):
    path = tmp_path / "maxi" / "MEGA_MAXI_01_VILINE_VODE_BB_PALILULA_BEOGRAD_20261212.csv"
    path.parent.mkdir()
    path.write_bytes(maxi_bytes())
    return path


def test_lidl_layout(lidl_file):
    parsed = read_price_list(lidl_file, "lidl")
    r = parsed.report
    assert r.encoding == "mixed cp1250/utf-8"
    assert r.counts["lines_utf8"] == 1
    assert r.delimiter == ";"
    assert r.counts["store_banner_rows"] == 2
    assert r.counts["empty_rows"] == 1
    assert r.counts["data_rows"] == 4
    assert r.extra_columns == ["Broj prodavnice"]
    assert "VRSTA_CENOVNIKA" in r.missing_columns and "KATEGORIJA" in r.missing_columns
    assert r.stores == {
        "101": "Zrenjanin - Pere Dobrinovića, Pere Dobrinovića 37, Zrenjanin",
        "103": "Niš - Vizantijski bulevar, Vizantijski bulevar 47, Niš",
    }
    assert r.list_date_source == "column"
    assert r.counts["barcode_leading_apostrophe"] == 4
    assert r.counts["brand_placeholder"] == 2

    rows = parsed.rows.to_dicts()
    first, quoted, ananas, pistachio = rows
    assert first["name"] == "Čokolada mlečna MK30 100g"  # stray leading space removed
    assert first["brand"] is None  # "Brend" is a placeholder
    assert first["store_id"] == "101" and first["store_name"].startswith("Zrenjanin")
    assert first["regular_price"] == pytest.approx(129.99)
    assert first["unit_price"] == pytest.approx(1299.90)
    assert first["unit"] == "kg"
    assert first["list_date"] == dt.date(2026, 12, 11)
    assert first["list_type"] == "not_stated"
    assert first["vat_rate"] == 20
    assert quoted["name"] == 'Kobasica "natur" MK20 400g'
    assert quoted["sale_price"] == pytest.approx(299.99)
    assert quoted["sale_start"] == dt.date(2026, 12, 10)
    assert ananas["unit"] == "kom" and ananas["brand"] is None
    assert ananas["store_id"] == "103"
    assert pistachio["name"] == "Kal.pistaći 250g"  # combining accent composed (NFC)
    assert parsed.rejected.is_empty()


def test_maxi_layout(maxi_file):
    parsed = read_price_list(maxi_file, "maxi")
    r = parsed.report
    assert r.encoding == "utf-8" and r.bom
    assert r.unit_column_mode == "quantity"
    assert r.list_date_source == "file name"
    assert r.column_map["PRODAJNA CENA"] == "Redovna cena"
    assert r.column_map["DATUM POCETKA PROMOCIJE"] == "Datum početka sniženja"
    assert set(r.missing_columns) == {
        "KATEGORIJA",
        "NAZIV KATEGORIJE",
        "Naziv trgovca - formata",
        "Datum cenovnika",
        "Stopa PDV",
    }
    plecka, grudi, igracke = parsed.rows.to_dicts()
    assert plecka["pack_qty"] == pytest.approx(0.6)
    assert plecka["unit"] == "kg" and plecka["unit_raw"] == ".6"
    assert plecka["regular_price"] == pytest.approx(799.99)
    assert plecka["unit_price"] == pytest.approx(1333.32)
    assert plecka["sale_start"] == dt.date(2026, 12, 10)
    assert plecka["list_date"] == dt.date(2026, 12, 12)
    assert plecka["list_type"] == "current"
    assert plecka["store_id"] == "MEGA MAXI 01 VILINE VODE BB PALILULA BEOGRAD"
    assert grudi["brand"] == "Maxi mesara bulk"  # double space collapsed
    assert igracke["brand"] is None
    assert igracke["regular_price"] is None and igracke["unit"] == "kom"
    assert r.value_formats["Redovna cena"]["no number"] == 1


def test_portal_layout_and_ragged_rows_are_kept_as_rejected(tmp_path):
    path = tmp_path / "cene_proizvoda_trgovac.csv"
    path.write_bytes(portal_bytes())
    parsed = read_price_list(path, "trgovac")
    assert parsed.report.missing_columns == []
    assert parsed.report.extra_columns == []
    assert parsed.rows["list_type"].to_list() == ["current", "monthly_snapshot"]
    assert parsed.rows["store_id"].to_list() == ["Maxi - Beograd", "Maxi - Beograd"]
    assert parsed.rows["category_code"].to_list() == ["01", "01"]
    assert parsed.rejected.height == 1
    assert parsed.rejected["reason"][0].startswith("ragged_row")
    assert parsed.report.counts["ragged_rows"] == 1


def test_header_key_handles_case_diacritics_and_cyrillic():
    assert header_key("Snižena cena") == header_key("SNIZENA CENA") == "snizena cena"
    assert header_key("VRSTA_CENOVNIKA") == "vrsta cenovnika"
    assert header_key("Назив производа") == "naziv proizvoda"
    assert header_key("Naziv trgovca - formata") == "naziv trgovca formata"


def test_store_from_filename():
    assert store_from_filename("MEGA_MAXI_NIS_BULEVAR_12_FEBRUARA_80_CRVENI_KRST_NIS_20261212") == (
        "MEGA MAXI NIS BULEVAR 12 FEBRUARA 80 CRVENI KRST NIS",
        dt.date(2026, 12, 12),
    )
    assert store_from_filename("Lidl_cenovnik_proizvoda_po_prodavnicama") == (
        "Lidl cenovnik proizvoda po prodavnicama",
        None,
    )


def test_manual_register_records_chain_sha_and_source(tmp_path, lidl_file, maxi_file):
    files = manual.register(tmp_path, tmp_path)
    assert [f.chain for f in files] == ["lidl", "maxi"]
    section = manual.sources_section(tmp_path, tmp_path, files)
    lidl, maxi = section["files"]
    assert lidl["source_page"] == "https://www.lidl.rs"
    assert maxi["source_page"] == "https://www.maxi.rs/cenovnici"
    assert len(lidl["sha256"]) == 64
    assert lidl["file"] == "lidl/Lidl_cenovnik_proizvoda_po_prodavnicama.csv"
    assert [s["id"] for s in lidl["stores"]] == ["101", "103"]
    assert maxi["price_list_dates"] == ["2026-12-12"]
    assert maxi["price_list_date_source"] == "file name"
    assert "not the national dataset" in section["origin"]


@pytest.mark.parametrize(
    ("brand", "placeholder"),
    [("Brend", True), ("RM NIJE DEFINISANA", True), ("-", True), ("N/A", True), ("Milka", False)],
)
def test_is_brand_placeholder(brand, placeholder):
    assert is_brand_placeholder(brand) is placeholder


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Ajvar blagi (OM 690g) MK12 720ml", "Ajvar blagi (OM 690g) 720ml"),
        ("Hrskavi bar sa čokoladom SK2 160g,166g", "Hrskavi bar sa čokoladom 160g,166g"),
        ("Bio Kinoa/MK10 400g", "Bio Kinoa/ 400g"),
        ("Biljni liker 35% Vol. MK14,7 4x0,02l", "Biljni liker 35% Vol. 4x0,02l"),
        (" Mladi sir 900g MK8 900g", "Mladi sir 900g 900g"),
        ("Kobasica za pecenje MK", "Kobasica za pecenje MK"),  # Maxi's bare MK is kept
    ],
)
def test_strip_internal_codes(name, expected):
    assert strip_internal_codes(name) == expected
