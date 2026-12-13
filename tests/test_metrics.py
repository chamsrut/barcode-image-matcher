"""bim metrics: Wilson intervals, label validation, the splits and the cost arithmetic."""

import csv
import hashlib
import json

import pytest
from typer.testing import CliRunner

from barcode_image_matcher import metrics
from barcode_image_matcher.cli import app
from barcode_image_matcher.config import load_settings

COLUMNS = ["code", "stratum", "decision", "reason", "path", "image_file", "score"]
SCORES = {
    "0000000000001": "100.0",
    "0000000000002": "80",
    "0000000000003": "60.0",
    "0000000000004": "55.5",
    "0000000000005": "125.25",
}
RETRIEVAL = {"products": 10, "serper_queries": {"barcode": 6, "text": 4}}
COMMIT = "a" * 40


def test_wilson_known_values():
    low, high = metrics.wilson(95, 100)
    assert (low, high) == pytest.approx((0.8882, 0.9785), abs=1e-4)
    assert metrics.wilson(0, 10) == pytest.approx((0.0, 0.2775), abs=1e-4)
    assert metrics.wilson(10, 10) == pytest.approx((0.7225, 1.0), abs=1e-4)
    assert metrics.wilson(0, 0) is None


def test_rate_object():
    assert metrics.rate(3, 4) == {"n": 4, "correct": 3, "rate": 0.75, "ci95": [0.3006, 0.9544]}
    assert metrics.rate(0, 0) == {"n": 0, "correct": 0, "rate": None, "ci95": None}


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Eight products with tiny image files: five matched, two uncertain, one unmatched."""
    (tmp_path / "data" / "out").mkdir(parents=True)
    (tmp_path / "data" / "images").mkdir()
    (tmp_path / "reports").mkdir()
    spec = [
        ("0000000000001", "random", "matched", "barcode", "barcode"),
        ("0000000000002", "random", "matched", "barcode", "barcode"),
        (
            "0000000000003",
            "hard_size_variant",
            "matched",
            "brand_size_variant",
            "brand_size_variant",
        ),
        ("0000000000004", "hard_multipack", "matched", "brand_size_variant", "brand_size_variant"),
        ("0000000000005", "random", "matched", "barcode", "barcode"),
        ("0000000000006", "random", "uncertain", "size_missing", ""),
        ("0000000000007", "hard_multipack", "uncertain", "weak_evidence", ""),
        ("0000000000008", "random", "unmatched", "no_candidates", ""),
    ]
    rows = []
    for code, stratum, decision, reason, path in spec:
        image = f"data/images/{code}.webp"
        if decision != "unmatched":
            (tmp_path / image).write_bytes(code.encode())
        rows.append(
            {
                "code": code,
                "stratum": stratum,
                "decision": decision,
                "reason": reason,
                "path": path if decision == "matched" else "",
                "image_file": image if decision != "unmatched" else "",
                "score": SCORES.get(code, "30.0"),
            }
        )
    with (tmp_path / "data" / "out" / "results.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    (tmp_path / "reports" / "retrieval.json").write_text(json.dumps(RETRIEVAL))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def sha(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def write_labels(project, labels, name="labels.csv"):
    path = project / "data" / "out" / name
    lines = ["code,label,image_sha256"]
    lines += [f"{code},{label},{digest}" for code, label, digest in labels]
    path.write_text("\n".join(lines) + "\n")
    return path


def full_labels(project):
    return write_labels(
        project,
        [
            ("0000000000001", "1", sha("0000000000001")),
            ("0000000000002", "2", sha("0000000000002")),
            ("0000000000003", "1", sha("0000000000003")),
            ("0000000000004", "3", sha("0000000000004")),
            ("0000000000005", "S", ""),
            ("0000000000006", "1", sha("0000000000006")),
            ("0000000000007", "4", sha("0000000000007")),
        ],
    )


def test_run_computes_the_splits(project):
    settings = load_settings(project)
    m = metrics.run(settings, full_labels(project))
    assert m["inputs"] == {
        "results": "data/out/results.csv",
        "labels": "data/out/labels.csv",
        "retrieval": "reports/retrieval.json",
    }
    assert m["evaluated_version"] is None
    assert m["labels"] == {
        "to_label": 7,
        "labelled": 6,
        "skipped": 1,
        "unlabelled": 0,
        "stale": 0,
        "by_label": {
            "correct": 3,
            "wrong_product": 1,
            "wrong_size_or_variant": 1,
            "bad_image": 1,
        },
    }
    p = m["precision"]
    assert (p["matched"]["correct"], p["matched"]["n"]) == (2, 4)
    assert (p["by_evidence"]["barcode"]["correct"], p["by_evidence"]["barcode"]["n"]) == (1, 2)
    assert p["by_evidence"]["brand_size_variant"]["correct"] == 1
    assert p["by_evidence"]["brand_size_variant"]["n"] == 2
    assert (p["by_stratum"]["random"]["correct"], p["by_stratum"]["random"]["n"]) == (1, 2)
    assert (p["by_stratum"]["hard"]["correct"], p["by_stratum"]["hard"]["n"]) == (1, 2)
    assert m["errors_on_matched"] == {
        "wrong_product": 1,
        "wrong_size_or_variant": 1,
        "bad_image": 0,
    }
    assert (m["uncertain"]["correct"]["correct"], m["uncertain"]["correct"]["n"]) == (1, 2)
    assert m["uncertain"]["by_reason"]["size_missing"]["rate"] == 1.0
    assert m["uncertain"]["by_reason"]["weak_evidence"]["rate"] == 0.0
    assert m["coverage"]["all"] == {"matched": 5, "searchable": 8, "rate": 0.625}
    assert m["coverage"]["random"] == {"matched": 3, "searchable": 5, "rate": 0.6}
    assert m["coverage"]["hard"] == {"matched": 2, "searchable": 3, "rate": 0.6667}
    assert json.loads((project / "reports" / "metrics.json").read_text()) == m


def test_score_thresholds_include_the_boundary(project):
    m = metrics.run(load_settings(project), full_labels(project))
    assert metrics.SCORE_THRESHOLDS == (60.0, 80.0, 100.0, 120.0)
    by_score = {t["min_score"]: t for t in m["score_thresholds"]}
    assert list(by_score) == [60.0, 80.0, 100.0, 120.0]
    # Scores 100, 80, 60, 55.5, 125.25: a score equal to the threshold counts. Labels: 1 correct,
    # 2 wrong, 3 correct, 4 wrong size, 5 skipped.
    expected = {60.0: (4, 0.5, 2, 3), 80.0: (3, 0.375, 1, 2), 100.0: (2, 0.25, 1, 1)}
    for t, (matched, coverage, correct, n) in expected.items():
        entry = by_score[t]
        assert (entry["matched"], entry["coverage"]) == (matched, coverage)
        assert entry["precision"] == metrics.rate(correct, n)
    assert by_score[120.0] == {
        "min_score": 120.0,
        "matched": 1,
        "coverage": 0.125,
        "precision": metrics.rate(0, 0),
    }


def test_score_thresholds_without_rows():
    m = metrics.compute(
        [], {}, {}, {"products": 0, "serper_queries": {"barcode": 0, "text": 0}}, 1.0
    )
    assert all(t["coverage"] is None and t["matched"] == 0 for t in m["score_thresholds"])


def test_cost_arithmetic(project):
    m = metrics.run(load_settings(project), full_labels(project))
    assert m["cost"] == {
        "serper_calls": 10,
        "products_searched": 10,
        "matched": 5,
        "calls_per_matched": 2.0,
        "price_per_1k_calls": 1.0,
        "cost_per_1000_products": 1.0,
    }
    cost = metrics.compute(
        [], {}, {}, {"products": 0, "serper_queries": {"barcode": 0, "text": 0}}, 2
    )
    assert cost["cost"]["calls_per_matched"] is None
    assert cost["cost"]["cost_per_1000_products"] is None


def test_stale_unlabelled_and_missing_image(project):
    path = write_labels(
        project,
        [
            ("0000000000001", "1", "0" * 64),
            ("0000000000002", "1", sha("0000000000002")),
        ],
    )
    (project / "data" / "images" / "0000000000002.webp").unlink()
    m = metrics.run(load_settings(project), path)
    assert m["labels"]["stale"] == 2
    assert m["labels"]["labelled"] == 0
    assert m["labels"]["unlabelled"] == 5
    assert m["precision"]["matched"] == {"n": 0, "correct": 0, "rate": None, "ci95": None}


def test_evaluated_version_is_copied(project):
    (project / "reports" / "evaluated_version.json").write_text(
        json.dumps({"commit": COMMIT, "frozen_at": "2026-12-13", "note": "x"})
    )
    m = metrics.run(load_settings(project), full_labels(project))
    assert m["evaluated_version"] == {"commit": COMMIT, "frozen_at": "2026-12-13"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("code,label\n1,1\n", "header"),
        ("code,label,image_sha256\n0000000000001,9,x\n", "unknown label"),
        ("code,label,image_sha256\n0000000000001,1,x\n0000000000001,2,x\n", "duplicate"),
    ],
)
def test_label_file_errors(project, text, message):
    path = project / "labels.csv"
    path.write_text(text)
    with pytest.raises(ValueError, match=message):
        metrics.run(load_settings(project), path)


def test_label_for_an_unmatched_or_unknown_code_is_an_error(project):
    for code in ("0000000000008", "0000000000099"):
        path = write_labels(project, [(code, "1", "x")])
        with pytest.raises(ValueError, match="not a matched or uncertain"):
            metrics.run(load_settings(project), path)


def test_cli_missing_labels_file(project):
    result = CliRunner().invoke(app, ["metrics"])
    assert result.exit_code == 1
    assert "data/out/labels.csv not found: label with 'bim label'" in result.output
    assert not (project / "reports" / "metrics.json").exists()


def test_results_missing_columns_is_an_error(project):
    path = project / "data" / "out" / "results.csv"
    path.write_text("code,stratum,decision\n0000000000001,random,matched\n")
    with pytest.raises(ValueError, match="missing columns reason, path, image_file, score"):
        metrics.read_results(path)
    write_labels(project, [("0000000000001", "1", "x")])
    result = CliRunner().invoke(app, ["metrics"])
    assert result.exit_code == 1
    assert "results.csv: missing columns" in result.output
    assert not (project / "reports" / "metrics.json").exists()


def test_cli_labels_option_overrides_the_default(project):
    path = write_labels(project, [("0000000000001", "1", sha("0000000000001"))], "other.csv")
    result = CliRunner().invoke(app, ["metrics", "--labels", str(path)])
    assert result.exit_code == 0, result.output
    assert json.loads((project / "reports" / "metrics.json").read_text())["inputs"]["labels"] == (
        "data/out/other.csv"
    )


def test_cli_prints_summary_and_warnings(project):
    write_labels(
        project, [("0000000000001", "1", "0" * 64), ("0000000000002", "1", sha("0000000000002"))]
    )
    result = CliRunner().invoke(app, ["metrics"])
    assert result.exit_code == 0, result.output
    assert "Precision on matched: 1/1 = 100.0%" in result.output
    assert "Coverage: all 5/8" in result.output
    assert (
        "Matched by minimum score: 60+ 4 (precision 100.0% of 1 labelled), 80+ 3" in result.output
    )
    assert "120+ 1 (precision n/a)" in result.output
    assert "1 labels are stale" in result.output
    assert "5 products to label have no label yet" in result.output
    assert "evaluated_version.json is missing" in result.output
    assert "Wrote reports/metrics.json" in result.output


def test_cli_validation_error_exits_1(project):
    write_labels(project, [("0000000000001", "7", "x")])
    result = CliRunner().invoke(app, ["metrics"])
    assert result.exit_code == 1
    assert "unknown label" in result.output
