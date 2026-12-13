"""bim label: the page, its blindness, its safety and its order."""

import csv
import hashlib
import io
import json
import re
from pathlib import Path

import pytest
from PIL import Image
from typer.testing import CliRunner

from barcode_image_matcher import labeling
from barcode_image_matcher.cli import app
from barcode_image_matcher.config import load_settings

COLUMNS = (
    "code,stratum,name,brands,size,decision,reason,reasons,score,status,path,source,rank,title,"
    "domain,tier,image_url,page_url,image_file,image_width,image_height,license,attribution"
).split(",")
HOSTILE = "</script><script>alert(1)</script> & <b>"


def row(code, decision, image_file="", title="Title", page_url="https://shop.rs/p"):
    values = dict.fromkeys(COLUMNS, "")
    values.update(
        code=code,
        stratum="hard_size_variant",
        name="Nektar 1l",
        brands="Family | Nectar",
        size="1000 ml",
        decision=decision,
        reason="barcode",
        reasons="brand_match",
        score="117.5",
        status="strong",
        path="barcode",
        tier="retailer",
        title=title,
        domain="shop.rs",
        page_url=page_url,
        image_file=image_file,
    )
    return values


def write_results(root, rows):
    out = root / "data" / "out"
    out.mkdir(parents=True, exist_ok=True)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    path = out / "results.csv"
    path.write_text(buffer.getvalue(), encoding="utf-8")
    return path


def make_image(root, name, size=(30, 20), color="red"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, "WEBP")
    return path


@pytest.fixture
def project(tmp_path):
    make_image(tmp_path, "data/images/0012345678905.webp")
    make_image(tmp_path, "data/images/uncertain/8600000000011.webp", size=(40, 10), color="blue")
    return tmp_path


def embedded(page):
    match = re.search(r'<script type="application/json" id="items">(.*?)</script>', page, re.S)
    return match.group(1)


def test_matched_and_uncertain_on_page_unmatched_not(project):
    path = write_results(
        project,
        [
            row("0012345678905", "matched", "data/images/0012345678905.webp"),
            row("8600000000011", "uncertain", "data/images/uncertain/8600000000011.webp"),
            row("8600000000028", "unmatched"),
        ],
    )
    items, left_out = labeling.load_items(path, project)
    assert {i["code"] for i in items} == {"0012345678905", "8600000000011"}
    assert left_out == 0


def test_missing_image_is_left_out_and_counted(project):
    path = write_results(
        project,
        [
            row("0012345678905", "matched", "data/images/0012345678905.webp"),
            row("8600000000011", "matched", "data/images/missing.webp"),
            row("8600000000028", "uncertain", ""),
        ],
    )
    items, left_out = labeling.load_items(path, project)
    assert [i["code"] for i in items] == ["0012345678905"]
    assert left_out == 2


def test_item_fields(project):
    path = write_results(
        project, [row("0012345678905", "matched", "data/images/0012345678905.webp")]
    )
    (item,) = labeling.load_items(path, project)[0]
    data = (project / "data/images/0012345678905.webp").read_bytes()
    assert item["code"] == "0012345678905"  # leading zero kept
    assert item["image_sha256"] == hashlib.sha256(data).hexdigest()
    assert (item["width"], item["height"]) == (30, 20)
    assert item["image"].startswith("data:image/webp;base64,")
    assert item["brands"] == "Family, Nectar"
    assert item["size"] == "1000 ml"


DISPLAYED = ("name", "brands", "size", "title", "domain")


@pytest.mark.parametrize("blank", ["", "   "])
def test_empty_fields_are_shown_as_a_dash(project, blank):
    # An empty value would leave its row empty, and the page would shift the values below it up.
    values = row("0012345678905", "matched", "data/images/0012345678905.webp")
    values.update(dict.fromkeys(DISPLAYED, blank))
    path = write_results(project, [values])
    (item,) = labeling.load_items(path, project)[0]
    assert labeling.MISSING == "—"
    assert [item[field] for field in DISPLAYED] == [labeling.MISSING] * len(DISPLAYED)
    assert item["code"] == "0012345678905"


def test_hidden_fields_are_not_embedded(project):
    path = write_results(
        project,
        [
            row("0012345678905", "matched", "data/images/0012345678905.webp"),
            row("8600000000011", "uncertain", "data/images/uncertain/8600000000011.webp"),
        ],
    )
    items, _ = labeling.load_items(path, project)
    page = labeling.render_page(items)
    data = json.loads(embedded(page))
    hidden = {
        "decision",
        "reason",
        "reasons",
        "stratum",
        "score",
        "status",
        "path",
        "tier",
        "source",
    }
    for entry in data:
        assert not hidden & entry.keys()
    text = embedded(page).replace(items[0]["image"], "").replace(items[1]["image"], "")
    for word in ("matched", "uncertain", "hard_size_variant", "117.5", "brand_match", "strong"):
        assert word not in text


def test_hostile_title_cannot_close_the_script(project):
    path = write_results(
        project,
        [row("0012345678905", "matched", "data/images/0012345678905.webp", title=HOSTILE)],
    )
    items, _ = labeling.load_items(path, project)
    page = labeling.render_page(items)
    payload = embedded(page)
    assert "<" not in payload and ">" not in payload and "&" not in payload
    assert json.loads(payload)[0]["title"] == HOSTILE
    assert page.count("</script>") == 2
    assert "innerHTML" not in page


def test_page_has_no_external_resources(project):
    path = write_results(
        project, [row("0012345678905", "matched", "data/images/0012345678905.webp")]
    )
    page = labeling.render_page(labeling.load_items(path, project)[0])
    assert not re.search(r'(src|href)\s*=\s*"?https?:', page)
    assert "<link" not in page
    assert not re.search(r"<script[^>]*\ssrc=", page)


def test_order_is_by_code_hash_not_decision(project):
    codes = ["8600000000011", "0012345678905", "8600000000028"]
    for code in codes:
        make_image(project, f"data/images/{code}.webp")

    def order(decisions):
        rows = [row(c, d, f"data/images/{c}.webp") for c, d in zip(codes, decisions, strict=True)]
        return [i["code"] for i in labeling.load_items(write_results(project, rows), project)[0]]

    first = order(["matched", "uncertain", "matched"])
    assert first == order(["uncertain", "matched", "uncertain"])
    assert first == sorted(codes, key=lambda c: hashlib.sha256(c.encode()).hexdigest())


def test_page_has_keys_and_storage_key(project):
    page = labeling.render_page([])
    assert "bim-labels-v1" in page
    assert ",".join(labeling.LABELS_HEADER) in page
    assert 'rel = "noopener noreferrer"' in page


def test_page_shows_each_key_and_meaning_once_and_guards_edge_cases(project):
    page = labeling.render_page([])
    for key, meaning in [
        ("1", "correct"),
        ("2", "wrong product"),
        ("3", "right product, wrong size or variant"),
        ("4", "bad image (watermark, low quality, collage)"),
        ("S", "skip"),
    ]:
        assert page.count(f"<kbd>{key}</kbd> {meaning}</button>") == 1
    assert "<ul>" not in page
    assert "if (e.repeat) { return; }" in page
    assert "No products to label." in page


def test_page_opens_at_the_first_unlabelled_product(project):
    # After a reload, a key press on an already labelled product would overwrite its label.
    page = labeling.render_page([])
    assert "var index = 0;" not in page
    assert "items.findIndex(function (it) { return labelOf(it) === null; })" in page


def test_cli_label(project, monkeypatch):
    write_results(project, [row("0012345678905", "matched", "data/images/0012345678905.webp")])
    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["label"])
    assert result.exit_code == 0, result.output
    assert "1 products on the page, 0 left out" in result.output
    assert (project / "data/out/label.html").is_file()
    assert not (project / "data/out/labels.csv").exists()


def test_cli_label_without_results(project, monkeypatch):
    monkeypatch.chdir(project)
    result = CliRunner().invoke(app, ["label"])
    assert result.exit_code == 1
    assert "bim score" in result.output


def test_run_defaults_to_project_paths(project):
    write_results(project, [row("0012345678905", "matched", "data/images/0012345678905.webp")])
    page = labeling.run(load_settings(project))
    assert page.path == project / "data" / "out" / "label.html"
    assert isinstance(page.path, Path)
