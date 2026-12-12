"""bim retrieve: cache, call cap, early stop and resume, against mocked HTTP only."""

import asyncio
import csv
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx
from tenacity import wait_none
from typer.testing import CliRunner

from barcode_image_matcher import retrieval
from barcode_image_matcher.cache import AsyncCachedClient, CachedResponse, HttpCache, retrying
from barcode_image_matcher.cli import app
from barcode_image_matcher.config import Paths, Settings
from barcode_image_matcher.sizes import PackSize
from barcode_image_matcher.sources import off, serper
from barcode_image_matcher.sources.serper import CallCapReached, SerperClient

OFF_URL = r"https://world\.openfoodfacts\.org/api/v2/product/\d+\.json"
SERPER_URL = "https://google.serper.dev/images"
NO_WAIT = retrying(attempts=3, wait=wait_none())
KEY = "test-key-not-real"
PLAZMA, JELEN, HLEB = "8600000000011", "8600000000028", "8600000000035"
SAMPLE = [  # code, brands, name, size
    (PLAZMA, "Plazma", "Keks Plazma 300g", "300 g"),
    (JELEN, "Jelen", "Pivo Jelen 6x0,5l", "6x500 ml"),
    (HLEB, "", "Hleb tamni MK16 500g", "500 g"),
]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sample = tmp_path / "reports" / "sample.csv"
    sample.parent.mkdir()
    with sample.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["code", "brands", "name", "size"])
        writer.writerows(SAMPLE)
    return tmp_path


def settings_for(root, max_calls=300, key=KEY, concurrency=1, agent="bim-tests"):
    return Settings(
        paths=Paths(root),
        serper_max_calls=max_calls,
        http_concurrency=concurrency,
        off_user_agent=agent,
        serper_api_key=key,
    )


def run(root, limit=None, off_interval=0, **settings):
    return retrieval.run(
        settings_for(root, **settings),
        root / "reports" / "sample.csv",
        limit=limit,
        echo=lambda line: None,
        retry_policy=NO_WAIT,
        off_interval=off_interval,
    )


def status_rows(root):
    with retrieval.StatusTable(root / "data" / "cache.sqlite") as table:
        return table.rows()


def image(title):
    return {
        "title": title,
        "imageUrl": "https://shop.example/image.jpg",
        "imageWidth": 800,
        "imageHeight": 800,
        "source": "Shop",
        "domain": "shop.example",
        "link": "https://shop.example/product",
    }


@pytest.fixture
def http():
    """Mocked Open Food Facts (``off_products``, else 404) and Serper (``images`` by query)."""
    off_products, images = {}, {}

    def off_answer(request):
        code = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        if code in off_products:
            return httpx.Response(
                200, json={"code": code, "status": 1, "product": off_products[code]}
            )
        return httpx.Response(404, json={"code": code, "status": 0})

    def serper_answer(request):
        query = json.loads(request.content)["q"]
        return httpx.Response(200, json={"images": images.get(query, [])})

    with respx.mock(assert_all_called=False) as mock:
        off_route = mock.get(url__regex=OFF_URL).mock(side_effect=off_answer)
        serper_route = mock.post(SERPER_URL).mock(side_effect=serper_answer)
        yield off_route, serper_route, off_products, images


def test_serper_candidates_take_the_domain_from_the_link_when_it_is_missing():
    # Serper leaves out "domain" on a few results; "source" is a site name, not a host.
    item = image("Keks Plazma 300g") | {"source": "Cenoteka", "link": "https://www.cenoteka.rs/p/1"}
    del item["domain"]
    body = json.dumps({"images": [item, image("Keks Plazma 300g")]}).encode()
    response = CachedResponse(200, {}, body, datetime.now(UTC))
    found = serper.candidates("serper_barcode", response)
    assert [c.domain for c in found] == ["www.cenoteka.rs", "shop.example"]


def test_cache_hit_never_touches_the_network_and_keys_are_not_stored(tmp_path):
    async def main():
        with HttpCache(tmp_path / "cache.sqlite") as cache:
            async with httpx.AsyncClient() as client:
                api = AsyncCachedClient("serper", client, cache, retry_policy=NO_WAIT)
                body, headers = {"q": "Plazma 300g", "gl": "rs"}, {"X-API-KEY": KEY}
                first = await api.request("POST", SERPER_URL, body=body, headers=headers)
                again = await api.request("POST", SERPER_URL, body=dict(reversed(body.items())))
                return api, first, again

    with respx.mock:
        route = respx.post(SERPER_URL).mock(return_value=httpx.Response(200, json={"images": []}))
        api, first, again = asyncio.run(main())
    assert route.call_count == 1
    assert (api.network_calls, api.cache_hits) == (1, 1)
    assert first.body == again.body
    assert KEY.encode() not in (tmp_path / "cache.sqlite").read_bytes()


def test_429_is_retried_and_a_404_answer_is_cached(tmp_path):
    url = "https://world.openfoodfacts.org/api/v2/product/123.json"

    async def main():
        with HttpCache(tmp_path / "cache.sqlite") as cache:
            async with httpx.AsyncClient() as client:
                api = AsyncCachedClient(
                    "off", client, cache, cache_statuses=(200, 404), retry_policy=NO_WAIT
                )
                return api, await api.request("GET", url), await api.request("GET", url)

    with respx.mock:
        answers = [httpx.Response(429), httpx.Response(404, json={"status": 0})]
        route = respx.get(url).mock(side_effect=answers)
        api, first, again = asyncio.run(main())
    assert route.call_count == 2
    assert first.status == again.status == 404
    assert (api.network_calls, api.cache_hits) == (2, 1)


def serper_client_run(tmp_path, max_calls, retry_policy, *queries):
    """Run ``queries`` through a SerperClient; return it and the exception that stopped it."""

    async def main():
        with HttpCache(tmp_path / "cache.sqlite") as cache:
            async with httpx.AsyncClient() as client:
                api = SerperClient(
                    client, cache, api_key=KEY, max_calls=max_calls, retry_policy=retry_policy
                )
                for query in queries:
                    try:
                        await api.images(query)
                    except CallCapReached as exc:
                        return api, exc
                return api, None

    return asyncio.run(main())


def test_call_cap_blocks_the_request_that_would_exceed_it_but_not_cache_hits(tmp_path):
    with respx.mock:
        route = respx.post(SERPER_URL).mock(return_value=httpx.Response(200, json={"images": []}))
        api, stopped = serper_client_run(tmp_path, 1, NO_WAIT, "Plazma 300g", "Jelen 6x0,5l")
        assert (route.call_count, api.calls) == (1, 1)
        assert isinstance(stopped, CallCapReached) and "SERPER_MAX_CALLS=1" in str(stopped)
        api, stopped = serper_client_run(tmp_path, 1, NO_WAIT, "Plazma  300g", "Jelen 6x0,5l")
    # A new run: the cached query (spacing aside) is free, so the cap still allows one call.
    assert (route.call_count, api.calls, stopped) == (2, 1, None)


def test_retries_count_against_the_cap(tmp_path):
    with respx.mock:
        route = respx.post(SERPER_URL).mock(return_value=httpx.Response(503))
        _, stopped = serper_client_run(tmp_path, 2, retrying(attempts=5, wait=wait_none()), "q")
    assert route.call_count == 2
    assert isinstance(stopped, CallCapReached)


@pytest.mark.parametrize(
    ("name", "brands", "size", "expected"),
    [
        (
            "Pomfrit 9x9 MK4 2,5kg",
            ("Harvest Basket",),
            PackSize(1, 2500.0, "g"),
            "Harvest Basket Pomfrit 9x9 2,5kg",
        ),
        ("Kesice riba Whiskas 4x85g", ("Whiskas",), PackSize(4, 85.0, "g"), None),
        ("Corn flakes Fun&Fit 500g", ("Fun&Fit",), PackSize(1, 500.0, "g"), None),
        ("Hleb tamni MK16 500g", (), PackSize(1, 500.0, "g"), "Hleb tamni 500g"),
        ("Prsa pileca u omotu Carnex", ("Carnex",), None, None),
        ("Kafa Gold", ("Grand",), PackSize(1, 1000.0, "g"), "Grand Kafa Gold 1kg"),
        ("Pivo  svetlo", ("Jelen",), PackSize(6, 500.0, "ml"), "Jelen Pivo svetlo 6x500ml"),
        # Bracketed notes (drained weight, Lidl's quality tier) and stray slashes go.
        (
            "Adriatikos beli sir (OM 500g)/MK6 550g",
            ("Pilos",),
            PackSize(1, 550.0, "g"),
            "Pilos Adriatikos beli sir 550g",
        ),
        (
            "Suva hrana za mačke (Better) SK1 2kg",
            ("Mila's World",),
            PackSize(1, 2000.0, "g"),
            "Mila's World Suva hrana za mačke 2kg",
        ),
        ("Skyr jogurt natur/MK12 300g", ("Milbona",), None, "Milbona Skyr jogurt natur 300g"),
        # A size in brackets is the size: it comes back from the record.
        (
            "Burbon Vanila ar.secer 5+1gratis (6x10g)",
            ("Dr Oetker",),
            PackSize(6, 10.0, "g"),
            "Dr Oetker Burbon Vanila ar.secer 5+1gratis 6x10g",
        ),
        # Lidl repeats the declared size at the end.
        (
            "Prirodni šampon za kosu 500ml SK1 500ml",
            ("Cien",),
            PackSize(1, 500.0, "ml"),
            "Cien Prirodni šampon za kosu 500ml",
        ),
        # Bracketed brand strings are Maxi's internal labels, not search terms.
        ("Zacin C 250g+25g gratis", ("Seas C ( Zacin C ) + MK",), PackSize(1, 250.0, "g"), None),
    ],
)
def test_text_query(name, brands, size, expected):
    product = retrieval.Product("8600000000011", name, brands, size)
    assert retrieval.text_query(product) == (expected or name)


def test_a_clear_open_food_facts_match_spends_no_serper_call(project, http):
    off_route, serper_route, off_products, _ = http
    off_products[PLAZMA] = {
        "product_name": "Keks",
        "brands": "Bambi, Plazma",
        "quantity": "300 g",
        "image_front_url": "https://images.openfoodfacts.org/plazma.400.jpg",
    }
    result = run(project, limit=1)
    assert (result.finished, serper_route.call_count) == (1, 0)
    row = status_rows(project)[PLAZMA]
    assert row["stopped_at"] == "off" and row["clear_match"]


def test_search_stops_at_the_first_clear_serper_match(project, http):
    _, serper_route, _, images = http
    images[PLAZMA] = [image("Bambi Plazma keks 300 g | Maxi")]
    run(project, limit=1)
    assert serper_route.call_count == 1  # the barcode search was enough: no text search
    assert status_rows(project)[PLAZMA]["stopped_at"] == "serper_barcode"


def test_rerun_spends_nothing_on_finished_products(project, http):
    off_route, serper_route, _, _ = http
    first = run(project, concurrency=8)
    assert (first.finished, first.serper_calls, first.off_requests) == (3, 6, 3)
    assert (serper_route.call_count, off_route.call_count) == (6, 3)

    second = run(project, concurrency=8)
    assert (second.todo, second.serper_calls, second.off_requests) == (0, 0, 0)
    assert (serper_route.call_count, off_route.call_count) == (6, 3)
    report = json.loads((project / "reports" / "retrieval.json").read_text(encoding="utf-8"))
    assert report["status"] == {"done": 3, "failed": 0, "not_started": 0}
    assert report["serper_queries"]["barcode"] == report["serper_queries"]["text"] == 3
    assert report["no_candidates"] == 3  # every mocked source came back empty
    assert str(project) not in json.dumps(report)


def test_cap_stops_cleanly_and_the_next_run_resumes_from_the_cache(project, http):
    off_route, serper_route, _, _ = http
    first = run(project, max_calls=3)
    assert first.stop_kind == "cap" and "SERPER_MAX_CALLS=3" in first.stop_reason
    assert (first.stopped_at_code, first.stopped_at_index) == (JELEN, 2)  # in its text search
    assert serper_route.call_count == 3
    rows = status_rows(project)
    assert rows[PLAZMA]["status"] == "done" and JELEN not in rows and HLEB not in rows

    second = run(project)
    # Jelen's Open Food Facts and barcode answers come from the cache: only its text search
    # and the two searches for the third product are new.
    assert (second.finished, second.serper_calls) == (2, 3)
    assert (serper_route.call_count, off_route.call_count) == (6, 3)


def test_limit_takes_the_first_unfinished_products(project, http):
    run(project, limit=1)
    run(project, limit=1)
    assert set(status_rows(project)) == {PLAZMA, JELEN}


def test_missing_key_stops_before_any_serper_request(project, http):
    _, serper_route, _, _ = http
    result = run(project, key=None)
    assert result.stop_kind == "error" and "SERPER_API_KEY" in result.stop_reason
    assert serper_route.call_count == 0 and status_rows(project) == {}


def test_a_refused_key_stops_the_run(project):
    with respx.mock:
        respx.get(url__regex=OFF_URL).mock(return_value=httpx.Response(404, json={"status": 0}))
        refused = httpx.Response(403, json={"message": "Unauthorized."})
        route = respx.post(SERPER_URL).mock(return_value=refused)
        result = run(project)
    assert result.stop_kind == "error" and "403" in result.stop_reason
    assert route.call_count == 1


def test_open_food_facts_failure_fails_the_product_without_serper_spend(project):
    with respx.mock:
        respx.get(url__regex=OFF_URL).mock(return_value=httpx.Response(503))
        route = respx.post(SERPER_URL).mock(return_value=httpx.Response(200, json={"images": []}))
        result = run(project)
    assert (result.failed, result.stop_kind, route.call_count) == (3, None, 0)
    assert {row["status"] for row in status_rows(project).values()} == {"failed"}


def test_open_food_facts_gets_one_request_at_a_time(project):
    # Retries included, so a 429 pauses every product instead of each retrying on its own.
    in_flight = {"now": 0, "max": 0}

    async def slow_off(request):
        in_flight["now"] += 1
        in_flight["max"] = max(in_flight["max"], in_flight["now"])
        await asyncio.sleep(0.01)
        in_flight["now"] -= 1
        return httpx.Response(404, json={"status": 0})

    with respx.mock:
        respx.get(url__regex=OFF_URL).mock(side_effect=slow_off)
        respx.post(SERPER_URL).mock(return_value=httpx.Response(200, json={"images": []}))
        result = run(project, concurrency=8)
    assert result.finished == 3
    assert in_flight["max"] == 1


def test_dry_run_reads_only_the_cache(project, http):
    settings = settings_for(project, max_calls=5)
    sample = project / "reports" / "sample.csv"
    plan = retrieval.plan_run(settings, sample)
    assert (plan.todo, plan.off_requests, plan.serper_calls) == (3, 3, 6)
    assert plan.fits_under_cap == 2  # 2 + 2 calls fit under 5; the third product would not
    assert plan.examples[0] == (PLAZMA, "Keks Plazma 300g")

    run(project, limit=1)
    calls = http[1].call_count
    plan = retrieval.plan_run(settings, sample, redo=True)
    assert (plan.todo, plan.serper_calls, plan.serper_cached) == (3, 4, 2)
    assert http[1].call_count == calls  # planning made no request


def test_cli_dry_run_prints_the_plan_and_writes_nothing(project):
    with respx.mock:  # no routes: any request would fail the test
        result = CliRunner().invoke(
            app, ["retrieve", "--sample", "reports/sample.csv", "--dry-run"]
        )
    assert result.exit_code == 0, result.output
    assert "6 calls" in result.output
    assert not (project / "reports" / "retrieval.json").exists()


def test_cli_run_says_where_the_cap_stopped_it(project, http, monkeypatch):
    monkeypatch.setenv("SERPER_API_KEY", KEY)
    monkeypatch.setenv("SERPER_MAX_CALLS", "1")
    monkeypatch.setenv("HTTP_CONCURRENCY", "1")
    result = CliRunner().invoke(app, ["retrieve", "--sample", "reports/sample.csv"])
    assert result.exit_code == 0, result.output
    assert "SERPER_MAX_CALLS=1" in result.output and PLAZMA in result.output
    assert KEY not in result.output
    assert (project / "reports" / "retrieval.json").exists()


def run_with_output(root, redo=False, **settings):
    lines = []
    retrieval.run(
        settings_for(root, **settings),
        root / "reports" / "sample.csv",
        redo=redo,
        echo=lines.append,
        retry_policy=NO_WAIT,
        off_interval=0,
    )
    return lines


def test_a_site_named_like_the_brand_does_not_stop_the_search(project, http):
    _, serper_route, _, images = http
    images[PLAZMA] = [image("Keks Jaffa 300g | Plazma") | {"domain": "www.plazma.rs"}]
    run(project, limit=1)
    steps = status_rows(project)[PLAZMA]["steps"]
    assert [s["source"] for s in steps] == ["off", "serper_barcode", "serper_text"]
    assert serper_route.call_count == 2


def test_an_open_food_facts_answer_that_is_not_json_is_not_cached(project):
    # A captive portal or a proxy's error page can come back as HTTP 200.
    portal = httpx.Response(200, text="<html>Log in to the Wi-Fi</html>")
    with respx.mock:
        respx.get(url__regex=OFF_URL).mock(return_value=portal)
        route = respx.post(SERPER_URL).mock(return_value=httpx.Response(200, json={"images": []}))
        result = run(project)
    assert (result.finished, result.failed, route.call_count) == (0, 3, 0)
    with HttpCache(project / "data" / "cache.sqlite") as cache:
        assert all(off.lookup(cache, code) is None for code in (PLAZMA, JELEN, HLEB))
    assert (project / "reports" / "retrieval.json").exists()


def test_a_serper_answer_that_is_not_json_stops_the_run_and_is_not_cached(project):
    with respx.mock:
        respx.get(url__regex=OFF_URL).mock(return_value=httpx.Response(404, json={"status": 0}))
        respx.post(SERPER_URL).mock(return_value=httpx.Response(200, text="<html></html>"))
        result = run(project)
    assert result.stop_kind == "error"
    with HttpCache(project / "data" / "cache.sqlite") as cache:
        assert serper.lookup(cache, PLAZMA) is None


def test_a_halted_run_sends_nothing_more_to_open_food_facts(project):
    async def slow_off(request):
        await asyncio.sleep(0.01)
        return httpx.Response(404, json={"status": 0})

    with respx.mock:
        off_route = respx.get(url__regex=OFF_URL).mock(side_effect=slow_off)
        respx.post(SERPER_URL).mock(return_value=httpx.Response(200, json={"images": []}))
        result = run(project, max_calls=0, concurrency=3)
    assert result.stop_kind == "cap"
    assert off_route.call_count == 1  # the other two products were waiting for their turn


def test_a_run_halted_during_the_pause_sends_nothing_more_to_open_food_facts(project):
    async def slow_serper(request):
        await asyncio.sleep(0.05)
        return httpx.Response(200, json={"images": []})

    with respx.mock:
        not_found = httpx.Response(404, json={"status": 0})
        off_route = respx.get(url__regex=OFF_URL).mock(return_value=not_found)
        respx.post(SERPER_URL).mock(side_effect=slow_serper)
        # The second product pauses 0.2 s before its request; the cap is hit meanwhile.
        result = run(project, max_calls=1, concurrency=2, off_interval=0.2)
    assert result.stop_kind == "cap"
    assert off_route.call_count == 1


def test_serper_error_text_reaches_the_terminal_but_not_the_report(project):
    with respx.mock:
        respx.get(url__regex=OFF_URL).mock(return_value=httpx.Response(404, json={"status": 0}))
        refused = httpx.Response(403, json={"message": "Not enough credits"})
        respx.post(SERPER_URL).mock(return_value=refused)
        lines = run_with_output(project)
    report = (project / "reports" / "retrieval.json").read_text(encoding="utf-8")
    assert "HTTP 403" in report and "Not enough credits" not in report
    assert any("Not enough credits" in line for line in lines)


def test_a_run_without_off_user_agent_says_so(project, http):
    assert not any("OFF_USER_AGENT" in line for line in run_with_output(project))
    lines = run_with_output(project, redo=True, agent=None)
    assert any("OFF_USER_AGENT is not set" in line for line in lines)
