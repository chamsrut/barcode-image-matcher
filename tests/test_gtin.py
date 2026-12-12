"""Seed tests for barcode handling. Extend them; don't weaken them."""

import pytest

from barcode_image_matcher.gtin import classify_gtin, explain_gtin, is_valid_gtin, normalize_gtin


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("4006381333931", "4006381333931"),
        (" 4006381333931 ", "4006381333931"),
        ("4006381333931.0", "4006381333931"),  # float artefact from a spreadsheet export
        (4006381333931, "4006381333931"),
        ("036000291452", "0036000291452"),  # UPC-A, left-padded to 13 digits
        ("00036000291452", "0036000291452"),  # GTIN-14 with a leading zero
        ("73513537", "73513537"),  # EAN-8 stays as it is
        ("8.60004E+12", None),  # scientific notation: the digits are lost
        ("", None),
        (None, None),
        ("abc", None),
        ("12345", None),
        # Formats seen in the chains' own price lists (December 2026 files):
        ("'4335619014442", "4335619014442"),  # Lidl: leading apostrophe (spreadsheet text marker)
        ("0000054491472", "54491472"),  # Lidl: EAN-8 zero-padded to 13; Maxi lists 54491472
        ("000054491472", "54491472"),  # the same EAN-8 padded to 12 digits
        ("0000000000000", None),  # Lidl placeholder; it would pass the check-digit test
        ("35051542629", "0035051542629"),  # Maxi: UPC-A that lost its leading zero
        ("98600084031997", None),  # Maxi: GTIN-14 with indicator 9 (variable measure)
        ("2822149", None),  # Maxi: 7-digit store-internal code
    ],
)
def test_normalize_gtin(raw, expected):
    assert normalize_gtin(raw) == expected


@pytest.mark.parametrize(
    ("code", "valid"),
    [
        ("4006381333931", True),
        ("4006381333932", False),
        ("0036000291452", True),
        ("73513537", True),
        ("73513536", False),
        ("123", False),
        ("", False),
        ("0000000000000", False),  # all zeros is a placeholder, not a barcode
    ],
)
def test_is_valid_gtin(code, valid):
    assert is_valid_gtin(code) is valid


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("4006381333931", "other"),
        ("8600001234569", "serbian"),
        ("2001234567893", "in_store"),  # variable-measure / in-store range 20-29
        ("0212345678909", "in_store"),  # UPC number system 2, padded
        ("0412345678903", "in_store"),  # UPC number system 4, padded
        ("4006381333932", "invalid"),  # wrong check digit
        # Lidl variable-measure template (weight digits zeroed): the check digit is meaningless,
        # and the code is store-internal either way.
        ("2782903000000", "in_store"),
        ("54491472", "other"),  # EAN-8
        ("0035051542629", "other"),  # padded UPC-A
        (None, "invalid"),
    ],
)
def test_classify_gtin(code, kind):
    assert classify_gtin(code) == kind


@pytest.mark.parametrize(
    ("raw", "code", "notes"),
    [
        ("4006381333931", "4006381333931", []),
        ("'0000054491472", "54491472", ["apostrophe", "ean8_unpadded"]),
        ("4006381333931.0", "4006381333931", ["float_artifact"]),
        ("036000291452", "0036000291452", ["upca_12_padded"]),
        ("35051542629", "0035051542629", ["upca_11_padded"]),
        ("00036000291452", "0036000291452", ["gtin14_zero_trimmed"]),
        ("98600084031997", None, ["gtin14_indicator_9"]),
        ("8.60004E+12", None, ["scientific_notation"]),
        ("0000000000000", None, ["all_zeros"]),
        ("2822149", None, ["length_7"]),
        ("", None, ["missing"]),
        (None, None, ["missing"]),
        ("86000 12345", None, ["not_digits"]),
    ],
)
def test_explain_gtin(raw, code, notes):
    assert explain_gtin(raw) == (code, notes)
