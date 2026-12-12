"""data.gov.rs fetcher, against mocked HTTP only."""

import httpx
import pytest
import respx
from tenacity import wait_none

from barcode_image_matcher.cache import CachedClient, HttpCache, NotJsonResponse, retrying
from barcode_image_matcher.sources import datagov

SEARCH = "https://data.gov.rs/api/1/datasets/"
FILE_URL = "https://data.gov.rs/s/resources/cenovnik-a/20261201/cene_proizvoda_trgovac_a.csv"
NO_WAIT = retrying(attempts=3, wait=wait_none())


def dataset(title, org, resources, page="https://data.gov.rs/sr/datasets/x/"):
    return {"title": title, "page": page, "organization": {"name": org}, "resources": resources}


def resource(url, filesize=10, last_modified="2026-12-01T08:00:00", checksum="abc"):
    return {
        "url": url,
        "title": url.rsplit("/", 1)[-1],
        "filesize": filesize,
        "last_modified": last_modified,
        "checksum": {"type": "sha1", "value": checksum},
    }


@pytest.fixture
def cache(tmp_path):
    with HttpCache(tmp_path / "cache.sqlite") as c:
        yield c


@pytest.fixture
def client():
    with httpx.Client() as c:
        yield c


def search_routes(mock, pages_by_query):
    def handler(request):
        q = request.url.params["q"]
        page = int(request.url.params["page"])
        pages = pages_by_query.get(q, [[]])
        return httpx.Response(
            200,
            json={"data": pages[page - 1], "next_page": "more" if page < len(pages) else None},
        )

    return mock.get(SEARCH).mock(side_effect=handler)


@respx.mock
def test_discover_filters_paginates_dedupes_and_caches(cache, client):
    other = "https://data.gov.rs/s/resources/x/opis.pdf"
    second = "https://example.rs/cene_proizvoda_trgovac_b.csv"
    pages = {
        "cene_proizvoda": [
            [dataset("Cenovnik A", "Trgovac A", [resource(FILE_URL), resource(other)])],
            [dataset("Cenovnik B", "Trgovac B", [resource(second)])],
        ],
        "cenovnik": [[dataset("Cenovnik A", "Trgovac A", [resource(FILE_URL)])]],
    }
    route = search_routes(respx, pages)
    api = CachedClient("datagov", client, cache, retry_policy=NO_WAIT)

    found = datagov.discover(api)

    assert [r.filename for r in found] == [
        "cene_proizvoda_trgovac_a.csv",
        "cene_proizvoda_trgovac_b.csv",
    ]
    assert found[0].retailer == "Trgovac A"
    assert found[0].checksum == "sha1:abc"
    assert route.call_count == 3  # two pages for the first query, one for the second

    again = datagov.discover(api)  # served from the SQLite cache
    assert again == found
    assert route.call_count == 3


@respx.mock
def test_discover_reports_portal_refusal_without_retrying(cache, client):
    route = respx.get(SEARCH).mock(return_value=httpx.Response(403, text="403 Forbidden"))
    api = CachedClient("datagov", client, cache, retry_policy=NO_WAIT)
    with pytest.raises(datagov.PortalRefused, match="403"):
        datagov.discover(api)
    assert route.call_count == 1


@respx.mock
def test_a_listing_that_is_not_json_is_not_cached(cache, client):
    # A captive portal or a proxy's error page can come back as HTTP 200.
    route = respx.get(SEARCH).mock(return_value=httpx.Response(200, text="<html>Log in</html>"))
    api = CachedClient("datagov", client, cache, retry_policy=NO_WAIT)
    for _ in range(2):
        with pytest.raises(NotJsonResponse):
            api.get_json(SEARCH)
    assert route.call_count == 2  # nothing was cached, so the second call asked again


@respx.mock
def test_discover_retries_server_errors(cache, client):
    page = {"data": [dataset("A", "A", [resource(FILE_URL)])], "next_page": None}
    respx.get(SEARCH).mock(
        side_effect=[httpx.Response(503), httpx.Response(503), httpx.Response(200, json=page)]
    )
    api = CachedClient("datagov", client, cache, retry_policy=NO_WAIT)
    found = datagov.discover(api, queries=("cene_proizvoda",))
    assert len(found) == 1
    assert api.network_calls == 3


def make_resource(**overrides):
    base = dict(
        retailer="Trgovac A",
        dataset_title="Cenovnik A",
        dataset_page="https://data.gov.rs/sr/datasets/a/",
        resource_url=FILE_URL,
        filename="cene_proizvoda_trgovac_a.csv",
        filesize=10,
        last_modified="2026-12-01T08:00:00",
        checksum="sha1:abc",
    )
    base.update(overrides)
    return datagov.Resource(**base)


@respx.mock
def test_download_then_skip_unchanged_without_network(cache, client, tmp_path):
    route = respx.get(FILE_URL).mock(
        return_value=httpx.Response(200, content=b"a;b\n1;2\n", headers={"etag": '"v1"'})
    )
    res = make_resource()
    assert datagov.download(client, cache, res, tmp_path, NO_WAIT) == "downloaded"
    assert (tmp_path / res.filename).read_bytes() == b"a;b\n1;2\n"
    assert not (tmp_path / (res.filename + ".part")).exists()

    assert datagov.download(client, cache, res, tmp_path, NO_WAIT) == "unchanged"
    assert route.call_count == 1


@respx.mock
def test_download_uses_conditional_get_when_portal_metadata_changes(cache, client, tmp_path):
    calls = []

    def handler(request):
        calls.append(dict(request.headers))
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=b"x", headers={"etag": '"v1"'})

    respx.get(FILE_URL).mock(side_effect=handler)
    datagov.download(client, cache, make_resource(), tmp_path, NO_WAIT)
    status = datagov.download(
        client, cache, make_resource(last_modified="2026-12-02T08:00:00"), tmp_path, NO_WAIT
    )
    assert status == "unchanged"
    assert calls[1]["if-none-match"] == '"v1"'
    # The new portal metadata is remembered, so a third run makes no request at all.
    datagov.download(
        client, cache, make_resource(last_modified="2026-12-02T08:00:00"), tmp_path, NO_WAIT
    )
    assert len(calls) == 2


@respx.mock
def test_download_again_when_local_file_was_modified(cache, client, tmp_path):
    route = respx.get(FILE_URL).mock(return_value=httpx.Response(200, content=b"fresh"))
    res = make_resource()
    datagov.download(client, cache, res, tmp_path, NO_WAIT)
    (tmp_path / res.filename).write_bytes(b"tampered")
    assert datagov.download(client, cache, res, tmp_path, NO_WAIT) == "downloaded"
    assert (tmp_path / res.filename).read_bytes() == b"fresh"
    assert route.call_count == 2


@respx.mock
def test_download_refused(cache, client, tmp_path):
    respx.get(FILE_URL).mock(return_value=httpx.Response(403))
    with pytest.raises(datagov.PortalRefused):
        datagov.download(client, cache, make_resource(), tmp_path, NO_WAIT)
