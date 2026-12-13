"""bim score: decisions, image fallback and outputs, against cached candidates and mocked HTTP."""

import csv
import io
import json

import httpx
import pytest
import respx
from PIL import Image
from typer.testing import CliRunner

from barcode_image_matcher import matching
from barcode_image_matcher.cache import HttpCache, normalize_request, request_key
from barcode_image_matcher.cli import app
from barcode_image_matcher.config import Paths, Settings
from barcode_image_matcher.retrieval import Outcome, StatusTable
from barcode_image_matcher.sources import off, serper

PLAZMA, JELEN, HLEB, KAFA, NOT_RUN = (
    "8600000000011",
    "8600000000028",
    "8600000000035",
    "8600000000042",
    "8600000000059",
)
SAMPLE_HEADER = ["code", "stratum", "name", "size", "brands", "names"]
SAMPLE = [
    (PLAZMA, "random", "Keks Plazma 300g", "300 g", "Plazma", "Keks Plazma 300g"),
    (JELEN, "hard_multipack", "Pivo Jelen 6x0,5l", "6x500 ml", "Jelen", "Pivo Jelen 6x0,5l"),
    (HLEB, "random", "Hleb tamni 500g", "500 g", "", "Hleb tamni 500g | Hleb 500g"),
    (KAFA, "hard_size_variant", "Kafa Grand 200g", "200 g", "Grand", "Kafa Grand 200g"),
    (NOT_RUN, "random", "Cips Chipsy 150g", "150 g", "Chipsy", "Cips Chipsy 150g"),
]
GOOD, BAD, SECOND = (
    "https://shop.example/good.png",
    "https://shop.example/bad.png",
    "https://cdn.example/second.png",
)


def serper_item(title, url, domain="www.maxi.rs"):
    return {
        "title": title,
        "imageUrl": url,
        "imageWidth": 800,
        "imageHeight": 800,
        "domain": domain,
        "link": f"https://{domain}/p",
    }


def png() -> bytes:
    img = Image.new("RGB", (300, 300), "white")
    img.paste((200, 30, 30), (50, 50, 250, 250))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sample = tmp_path / "reports" / "sample.csv"
    sample.parent.mkdir()
    with sample.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(SAMPLE_HEADER)
        writer.writerows(SAMPLE)
    settings = Settings(paths=Paths(tmp_path), http_concurrency=2)
    with HttpCache(settings.paths.cache_db) as cache, StatusTable(settings.paths.cache_db) as t:
        _fill(cache, t)
    return settings


def _put_serper(cache, query, items):
    request = normalize_request("POST", serper.IMAGES_URL, body=serper.request_body(query))
    body = json.dumps({"images": items}).encode()
    cache.put(serper.PROVIDER, request_key(request), request, 200, {}, body)


def _step(source, query, n):
    return {"source": source, "query": query, "candidates": n, "clear": []}


def _fill(cache, status):
    """Cached answers and status rows as ``bim retrieve`` leaves them (all by barcode)."""
    answers = {
        PLAZMA: [serper_item(f"Plazma Keks 300g {PLAZMA}", GOOD)],
        JELEN: [  # first image is broken (404), the second is fine
            serper_item(f"Jelen pivo 6x0,5l {JELEN}", BAD),
            serper_item(f"Jelen pivo 6x0,5l {JELEN} limenka", SECOND, "www.idea.rs"),
        ],
        HLEB: [serper_item("Hleb crni", GOOD, "unknown.example")],
        KAFA: [serper_item(f"Grand kafa 200g {KAFA}", BAD)],
    }
    for code, items in answers.items():
        _put_serper(cache, code, items)
    _put_serper(cache, "no match here", [])
    for code in (PLAZMA, JELEN, HLEB, KAFA):
        outcome = Outcome("serper_barcode", False, [_step("serper_barcode", code, 1)])
        status.save(code, "done", outcome)


@pytest.fixture
def network():
    """Images by URL; Serper and Open Food Facts routes fail the test when called."""
    with respx.mock(assert_all_called=False) as mock:
        mock.get(GOOD).mock(return_value=httpx.Response(200, content=png()))
        mock.get(SECOND).mock(return_value=httpx.Response(200, content=png()))
        mock.get(BAD).mock(return_value=httpx.Response(404))
        forbidden = [
            mock.post(serper.IMAGES_URL).mock(return_value=httpx.Response(500)),
            mock.get(url__regex=r"https://world\.openfoodfacts\.org/.*").mock(
                return_value=httpx.Response(500)
            ),
        ]
        yield mock
        assert not any(route.called for route in forbidden)


def single_product(tmp_path, monkeypatch, items):
    """A project whose only product (Plazma biscuits) has these cached Serper results."""
    monkeypatch.chdir(tmp_path)
    sample = tmp_path / "reports" / "sample.csv"
    sample.parent.mkdir()
    with sample.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(SAMPLE_HEADER)
        writer.writerow(SAMPLE[0])
    settings = Settings(paths=Paths(tmp_path), http_concurrency=2)
    with HttpCache(settings.paths.cache_db) as cache, StatusTable(settings.paths.cache_db) as t:
        _put_serper(cache, PLAZMA, items)
        t.save(
            PLAZMA, "done", Outcome("serper_barcode", False, [_step("serper_barcode", PLAZMA, 2)])
        )
    return settings


STRONG = f"Plazma Keks 300g {PLAZMA}"
PLAUSIBLE = "Plazma Keks"  # the brand but no barcode and no size: not enough for a match


def score(settings, **kwargs):
    sample = settings.paths.root / "reports" / "sample.csv"
    return matching.run(settings, sample, echo=lambda line: None, **kwargs)


def results(settings):
    with settings.paths.results_csv.open(encoding="utf-8", newline="") as fh:
        return {row["code"]: row for row in csv.DictReader(fh)}


def test_decisions_per_product(project, network):
    result = score(project)
    rows = results(project)
    assert result.products == 5
    assert rows[PLAZMA]["decision"] == "matched"
    assert rows[PLAZMA]["reason"] == "barcode"
    assert rows[PLAZMA]["image_file"] == f"data/images/{PLAZMA}.webp"
    assert (project.paths.images / f"{PLAZMA}.webp").is_file()
    # No brand, but the name words match: plausible at best.
    assert (rows[HLEB]["decision"], rows[HLEB]["reason"]) == ("uncertain", "product_brand_unknown")
    assert rows[NOT_RUN]["decision"] == "unmatched"
    assert rows[NOT_RUN]["reason"] == "not_retrieved"
    assert rows[NOT_RUN]["image_file"] == ""
    assert result.decisions["matched"] >= 2
    assert sum(result.decisions.values()) == 5


def test_second_image_is_used_when_the_first_fails(project, network):
    score(project)
    row = results(project)[JELEN]
    assert row["decision"] == "matched"
    assert row["image_url"] == SECOND
    assert "first_image_failed" in row["reasons"].split(";")
    log = {e["code"]: e for e in map(json.loads, project.paths.score_log.open(encoding="utf-8"))}
    attempts = log[JELEN]["images"]
    assert [a["ok"] for a in attempts] == [False, True]
    assert attempts[0]["reason"] == "http_error"


def test_both_images_failing_gives_image_failed(project, network):
    # KAFA has a single candidate, whose image is a 404: nothing left to try.
    score(project)
    row = results(project)[KAFA]
    assert (row["decision"], row["reason"]) == ("unmatched", "image_failed")
    assert row["image_file"] == "" and row["image_url"] == ""
    assert not (project.paths.images / f"{KAFA}.webp").exists()


def test_an_earlier_runs_image_goes_when_a_product_keeps_none(project, network):
    project.paths.images.mkdir(parents=True)
    for code in (KAFA, NOT_RUN):
        (project.paths.images / f"{code}.webp").write_bytes(b"from an earlier run")
    score(project)
    assert not (project.paths.images / f"{KAFA}.webp").exists()  # image_failed
    assert not (project.paths.images / f"{NOT_RUN}.webp").exists()  # not_retrieved
    assert (project.paths.images / f"{PLAZMA}.webp").is_file()


def test_downloads_per_product_are_capped(project, network):
    cfg = project.images.__class__(per_product=1)
    capped = Settings(paths=project.paths, images=cfg)
    score(capped)
    row = results(capped)[JELEN]
    assert (row["decision"], row["reason"]) == ("unmatched", "image_failed")


def test_results_csv_columns_and_paths(project, network):
    score(project)
    with project.paths.results_csv.open(encoding="utf-8", newline="") as fh:
        assert next(csv.reader(fh)) == matching.RESULT_COLUMNS
    text = project.paths.results_csv.read_text(encoding="utf-8")
    assert str(project.paths.root) not in text
    assert list(results(project)) == [row[0] for row in SAMPLE]  # sample order


def test_score_log_has_one_object_per_product(project, network):
    score(project)
    entries = [json.loads(line) for line in project.paths.score_log.open(encoding="utf-8")]
    assert [e["code"] for e in entries] == [row[0] for row in SAMPLE]
    plazma = entries[0]
    assert {"names", "brands", "size", "flags", "chosen", "images", "candidates"} <= set(plazma)
    assert plazma["size"] == "300 g"
    assert plazma["chosen"]["image_url"] == GOOD
    assert entries[-1]["candidates"] == [] and entries[-1]["chosen"] is None
    assert str(project.paths.root) not in project.paths.score_log.read_text(encoding="utf-8")
    assert entries[2]["names"] == ["Hleb tamni 500g", "Hleb 500g"]


def test_summary_json(project, network):
    result = score(project)
    assert result.wrote_summary
    path = project.paths.reports / "summary.json"
    summary = json.loads(path.read_text(encoding="utf-8"))
    assert list(summary) == [
        "generated_at",
        "sample_file",
        "products",
        "decisions",
        "decisions_by_stratum",
        "primary_reasons",
        "reason_codes",
        "chosen",
        "candidates",
        "images",
        "thresholds",
    ]
    assert summary["sample_file"] == "reports/sample.csv"
    assert summary["products"] == 5
    assert sum(summary["decisions"].values()) == 5
    assert summary["decisions"]["matched"] == result.decisions["matched"]
    by_stratum = summary["decisions_by_stratum"]
    assert sum(sum(v.values()) for v in by_stratum.values()) == 5
    assert sum(by_stratum["hard_multipack"].values()) == 1
    assert summary["primary_reasons"]["unmatched"]["not_retrieved"] == 1
    assert summary["images"]["saved"] == result.images_saved
    assert summary["images"]["second_choice"] >= 1
    assert summary["images"]["download_failures"]["http_error"] >= 2
    assert summary["candidates"]["total"] == 5
    assert set(summary["thresholds"]["domain_lists"]) == {
        "retailer",
        "aggregator",
        "database",
        "blocked",
    }
    assert str(project.paths.root) not in path.read_text(encoding="utf-8")


def test_limit_scores_the_first_products_and_leaves_summary_alone(project, network):
    result = score(project, limit=2)
    assert result.products == 2 and not result.wrote_summary
    assert list(results(project)) == [PLAZMA, JELEN]
    assert not (project.paths.reports / "summary.json").exists()


def test_second_run_reuses_images_without_downloading(project, network):
    score(project)
    before = len(network.calls)
    score(project)
    summary = json.loads((project.paths.reports / "summary.json").read_text(encoding="utf-8"))
    assert summary["images"]["reused"] >= 1
    fetched = [str(c.request.url) for c in list(network.calls)[before:]]
    assert SECOND not in fetched


def test_cached_candidates_read_off_and_serper_without_network(project, network):
    request = normalize_request("GET", off.PRODUCT_URL.format(code=HLEB), {"fields": off.FIELDS})
    body = json.dumps(
        {"status": 1, "product": {"product_name": "Hleb", "image_front_url": GOOD}}
    ).encode()
    with HttpCache(project.paths.cache_db) as cache:
        cache.put(off.PROVIDER, request_key(request), request, 200, {}, body)
        steps = [
            {"source": "off", "query": HLEB},
            {"source": "serper_barcode", "query": PLAZMA},
            {"source": "serper_text", "query": "never cached"},
        ]
        found = matching.cached_candidates(cache, HLEB, steps)
    assert [(c.source, c.image_url) for c in found] == [("off", GOOD), ("serper_barcode", GOOD)]


def test_load_products_splits_names_and_parses_size(project):
    products = matching.load_products(project.paths.reports / "sample.csv")
    product, stratum = products[2]
    assert stratum == "random"
    assert product.names == ("Hleb tamni 500g", "Hleb 500g")
    assert product.brands == () and str(product.size) == "500 g"


def test_cli_score(project, network):
    result = CliRunner().invoke(app, ["score", "--sample", "reports/sample.csv"])
    assert result.exit_code == 0, result.output
    assert "No Serper or Open Food Facts calls" in result.output
    assert "matched" in result.output and "reports/summary.json" in result.output
    limited = CliRunner().invoke(app, ["score", "--sample", "reports/sample.csv", "--limit", "1"])
    assert limited.exit_code == 0, limited.output
    assert "reports/summary.json" not in limited.output


def test_cli_missing_sample_or_cache_exits_1(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["score", "--sample", "nope.csv"])
    assert result.exit_code == 1
    (tmp_path / "sample.csv").write_text(",".join(SAMPLE_HEADER) + "\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["score", "--sample", "sample.csv"])
    assert result.exit_code == 1
    assert not (tmp_path / "data" / "cache.sqlite").exists()


def test_uncertain_images_are_kept_apart_from_matched_ones(project, network):
    score(project)
    rows = results(project)
    assert rows[PLAZMA]["image_file"] == f"data/images/{PLAZMA}.webp"
    summary = json.loads((project.paths.reports / "summary.json").read_text(encoding="utf-8"))
    images = summary["images"]
    assert images["saved"] == images["saved_matched"] + images["saved_uncertain"]
    for code, row in rows.items():
        folder = {"matched": "data/images", "uncertain": "data/images/uncertain"}.get(
            row["decision"]
        )
        assert row["image_file"] == (f"{folder}/{code}.webp" if folder else "")
    assert images["saved_matched"] == sum(r["decision"] == "matched" for r in rows.values())


def test_uncertain_product_gets_its_image_in_the_subfolder(tmp_path, monkeypatch):
    settings = single_product(tmp_path, monkeypatch, [serper_item(PLAUSIBLE, GOOD, "x.example")])
    stale = settings.paths.images / f"{PLAZMA}.webp"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an earlier run, when it was matched")
    with respx.mock(assert_all_called=False) as mock:
        mock.get(GOOD).mock(return_value=httpx.Response(200, content=png()))
        score(settings)
    row = results(settings)[PLAZMA]
    assert row["decision"] == "uncertain"
    assert row["image_file"] == f"data/images/uncertain/{PLAZMA}.webp"
    assert (settings.paths.uncertain_images / f"{PLAZMA}.webp").is_file()
    assert not stale.exists()
    summary = json.loads((settings.paths.reports / "summary.json").read_text(encoding="utf-8"))
    assert (summary["images"]["saved_matched"], summary["images"]["saved_uncertain"]) == (0, 1)


def test_matched_product_removes_a_stale_uncertain_image(tmp_path, monkeypatch):
    settings = single_product(tmp_path, monkeypatch, [serper_item(STRONG, GOOD)])
    stale = settings.paths.uncertain_images / f"{PLAZMA}.webp"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an earlier run, when it was uncertain")
    with respx.mock(assert_all_called=False) as mock:
        mock.get(GOOD).mock(return_value=httpx.Response(200, content=png()))
        score(settings)
    assert results(settings)[PLAZMA]["decision"] == "matched"
    assert (settings.paths.images / f"{PLAZMA}.webp").is_file()
    assert not stale.exists()


def test_a_fallback_can_turn_matched_into_uncertain(tmp_path, monkeypatch):
    items = [serper_item(STRONG, BAD), serper_item(PLAUSIBLE, SECOND, "x.example")]
    settings = single_product(tmp_path, monkeypatch, items)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(BAD).mock(return_value=httpx.Response(404))
        mock.get(SECOND).mock(return_value=httpx.Response(200, content=png()))
        score(settings)
    row = results(settings)[PLAZMA]
    assert row["decision"] == "uncertain"
    assert "first_image_failed" in row["reasons"].split(";")
    assert row["image_file"] == f"data/images/uncertain/{PLAZMA}.webp"
    assert not (settings.paths.images / f"{PLAZMA}.webp").exists()


def test_a_host_that_refused_one_picture_is_not_asked_for_another(tmp_path, monkeypatch):
    other = "https://shop.example/other.png"  # same host as BAD
    items = [serper_item(STRONG, BAD), serper_item(STRONG, other)]
    settings = single_product(tmp_path, monkeypatch, items)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(BAD).mock(return_value=httpx.Response(404))
        second = mock.get(other).mock(return_value=httpx.Response(200, content=png()))
        score(settings)
    row = results(settings)[PLAZMA]
    assert (row["decision"], row["reason"]) == ("unmatched", "image_failed")
    assert not second.called


def test_a_bad_picture_does_not_condemn_its_host(tmp_path, monkeypatch):
    # Same image host, different pages (one page with two pictures would prove neither).
    other = "https://shop.example/other.png"
    items = [serper_item(STRONG, BAD), serper_item(STRONG, other, "www.idea.rs")]
    settings = single_product(tmp_path, monkeypatch, items)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(BAD).mock(return_value=httpx.Response(200, content=b"not an image"))
        mock.get(other).mock(return_value=httpx.Response(200, content=png()))
        score(settings)
    row = results(settings)[PLAZMA]
    assert row["decision"] == "matched"
    assert row["image_url"] == other
    assert "first_image_failed" in row["reasons"].split(";")


def test_an_unusable_url_does_not_crash_the_run(tmp_path, monkeypatch):
    items = [serper_item(STRONG, "https://xn--/a.png"), serper_item(STRONG, SECOND, "y.example")]
    settings = single_product(tmp_path, monkeypatch, items)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(SECOND).mock(return_value=httpx.Response(200, content=png()))
        score(settings)
    assert results(settings)[PLAZMA]["image_url"] == SECOND
