"""bim report: README blocks come from the JSON reports and nothing else."""

import json
import re

import pytest

from barcode_image_matcher import report

README = """# Title

Intro with no numbers.

<!-- PROFILE:START -->
_Dataset profile: not measured yet._
<!-- PROFILE:END -->

## Results

<!-- RESULTS:START -->
old
<!-- RESULTS:END -->

Tail.
"""

PROFILE = {
    "generated_at": "2026-12-12T15:01:44+00:00",
    "coverage": [
        {
            "chain": "lidl",
            "chain_name": "Lidl",
            "source_page": "https://www.lidl.rs",
            "stores": 91,
            "price_list_dates": ["2026-12-11"],
            "current_rows": 289198,
            "unique_codes": 3066,
        },
        {
            "chain": "maxi",
            "chain_name": "Maxi",
            "source_page": "https://www.maxi.rs/cenovnici",
            "stores": 3,
            "price_list_dates": ["2026-12-12"],
            "current_rows": 47302,
            "unique_codes": 16577,
        },
    ],
    "rows": {"current_rows": 336500, "current_rows_unusable_barcode": 10964},
    "barcodes": {
        "unusable_rows_by_reason": {
            "all_zeros": 10192,
            "length_7": 748,
            "gtin14_indicator_9": 12,
            "gtin14_indicator_1": 9,
        }
    },
    "products": {
        "unique_codes": 19209,
        "by_kind": {"other": 12217, "serbian": 6877, "in_store": 115, "invalid": 0},
        "searchable": 19094,
        "in_more_than_one_chain": 434,
        "without_brand": 4135,
    },
    "sizes": {"parsed": 13366, "parse_rate": 0.7},
    "price_cross_check": {
        "agree": 11399,
        "disagree": 161,
        "not_checkable": 7534,
        "agreement_rate_of_checkable": 0.9861,
        "agreeing_basis_by_chain_check": {"pack quantity": 9264, "per kg/l": 2174},
    },
    "serper_estimate": {
        "max_calls": 38188,
        "max_calls_per_product": 2,
        "max_cost_usd": 38.188,
        "price_per_1k_usd": 1.0,
    },
}


def test_render_profile_uses_the_json_numbers():
    block = report.render_profile(PROFILE)
    for expected in [
        "not the national dataset",
        "| Lidl | 91 | 2026-12-11 | 289,198 | 3,066 | [lidl.rs](https://www.lidl.rs) |",
        "| Maxi | 3 | 2026-12-12 | 47,302 | 16,577 |",
        "| Serbian (GS1 prefix 860) | 6,877 | to be searched |",
        "434 products are sold by more than one chain",
        "| Invalid check digit | 0 |",
        "10,964 of 336,500 current rows (3.3%)",
        "10,192 all-zero placeholders, 748 store codes with 7 digits",
        "70.0% of searchable products (13,366 of 19,094)",
        "98.6% of checkable products (11,399 of 11,560; 7,534 not checkable)",
        "38,188 Serper calls",
        "$38.19 at $1.00 per 1,000",
        "21 GTIN-14 case or variable-measure codes",
    ]:
        assert expected in block, expected


def test_every_number_in_the_block_traces_back_to_the_json():
    block = report.render_profile(PROFILE)
    source_numbers = set()

    def collect(value):
        if isinstance(value, dict):
            for k, v in value.items():
                collect(k)
                collect(v)
        elif isinstance(value, list):
            for v in value:
                collect(v)
        else:
            source_numbers.update(re.findall(r"\d+", str(value)))

    collect(PROFILE)
    # Derived by report.py (3.3%, 98.6%, 70.0%, 11,560 checkable, $38.19, $1.00, "per 1,000")
    # and one fixed label (GS1 prefix 860).
    derived = {"3", "98", "6", "70", "0", "11560", "38", "19", "1", "00", "1000", "860", "21"}
    for number in re.findall(r"\d+", block.replace(",", "")):
        assert number in source_numbers or number in derived, number


def test_replace_block_is_idempotent_and_keeps_the_rest():
    text = report.replace_block(README, "PROFILE", "new profile")
    assert "<!-- PROFILE:START -->\nnew profile\n<!-- PROFILE:END -->" in text
    assert text.startswith("# Title\n\nIntro with no numbers.")
    assert text.endswith("Tail.\n")
    assert report.replace_block(text, "PROFILE", "new profile") == text


def test_replace_block_requires_one_marker_pair():
    with pytest.raises(ValueError):
        report.replace_block("no markers", "PROFILE", "x")
    with pytest.raises(ValueError):
        report.replace_block(README + README, "PROFILE", "x")


def test_run_writes_profile_and_marks_results_not_measured(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text(README, encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "profile.json").write_text(json.dumps(PROFILE), encoding="utf-8")

    assert report.run(readme, reports) is True
    text = readme.read_text(encoding="utf-8")
    assert "| Lidl | 91 |" in text
    assert "not measured yet" in text.split("<!-- RESULTS:START -->")[1]
    assert report.run(readme, reports) is False  # second run changes nothing


def test_run_without_profile_says_not_measured(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text(README, encoding="utf-8")
    (tmp_path / "reports").mkdir()
    report.run(readme, tmp_path / "reports")
    assert "_Dataset profile: not measured yet._" in readme.read_text(encoding="utf-8")


RETRIEVAL = {
    "generated_at": "2026-12-12T17:58:15+00:00",
    "sample_file": "reports/sample.csv",
    "products": 150,
    "status": {"done": 148, "failed": 1, "not_started": 1},
    "search_stopped_at": {"off": 14, "serper_barcode": 67, "serper_text": 67},
    "clear_match": 111,
    "no_candidates": 2,
    "open_food_facts": {"found": 62, "with_image": 49},
    "serper_queries": {"barcode": 134, "text": 67, "per_finished_product": 1.36},
    "serper_cost": {"price_per_1k_calls": 1.0, "estimated": 0.201},
    "last_run": {"products_searched": 3, "serper_calls": 4, "off_requests": 5, "cache_hits": 7},
}


def test_render_retrieval_uses_the_json_numbers():
    block = report.render_retrieval(RETRIEVAL)
    for expected in [
        "from `reports/retrieval.json` (retrieval run 2026-12-12)",
        "150 products in `reports/sample.csv`",
        "(a sample of chains and stores, not the national dataset)",
        "Hard cases are over-represented",
        "148 of 150 products (1 failed, 1 not started)",
        "14 at Open Food Facts, 67 at image search by barcode, 67 at image search by brand",
        "111 of 148 (75.0%)",
        "2 got no candidates at all",
        "not a checked match",
        "Open Food Facts knew 62 of the 148 barcodes; 49 had an image",
        "201 Serper calls (134 by barcode, 67 by brand + name + size), 1.36 per product",
        "$0.20 at $1.00 per 1,000",
    ]:
        assert expected in block, expected


def test_every_number_in_the_retrieval_block_traces_back_to_the_json():
    block = report.render_retrieval(RETRIEVAL)
    source = set(re.findall(r"\d+", json.dumps(RETRIEVAL)))
    # Derived by report.py: 75.0%, 201 calls in total, $0.20, $1.00 and "per 1,000".
    derived = {"75", "0", "201", "20", "1", "00", "1000"}
    for number in re.findall(r"\d+", block.replace(",", "")):
        assert number in source or number in derived, number


def test_render_retrieval_with_nothing_finished_says_n_a():
    nothing = RETRIEVAL | {
        "status": {"done": 0, "failed": 3, "not_started": 147},
        "clear_match": 0,
        "serper_queries": {"barcode": 0, "text": 0, "per_finished_product": None},
    }
    block = report.render_retrieval(nothing)
    assert "None" not in block
    assert "n/a per product" in block


def test_run_adds_retrieval_figures_and_keeps_the_evaluation_not_measured(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text(README, encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "retrieval.json").write_text(json.dumps(RETRIEVAL), encoding="utf-8")

    assert report.run(readme, reports) is True
    results = readme.read_text(encoding="utf-8").split("<!-- RESULTS:START -->")[1]
    assert "Retrieval on the evaluation sample" in results
    assert "_Evaluation on a hand-labelled sample: not measured yet._" in results
    assert report.run(readme, reports) is False


def test_the_profile_block_no_longer_calls_the_hit_rate_unmeasured():
    assert "not measured" not in report.render_profile(PROFILE)
