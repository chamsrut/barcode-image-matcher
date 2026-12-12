"""Find and download retailer price lists through the data.gov.rs (uData) API.

Datasets are found with the search endpoint; a resource counts as a price list when its file
name matches ``cene_proizvoda_*.csv`` (the name the rulebook prescribes). Downloads stream to
``data/raw/`` through a ``.part`` file. A file is skipped as unchanged when the portal reports
the same size, checksum and modification date as last time and the local copy still has the
recorded sha256; otherwise a conditional GET (ETag / Last-Modified) decides.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from barcode_image_matcher.cache import CachedClient, HttpCache, retrying
from barcode_image_matcher.sources import sha256_file

API_BASE = "https://data.gov.rs/api/1/"
PROVIDER = "datagov"
SEARCH_QUERIES = ("cene_proizvoda", "cenovnik")
PAGE_SIZE = 100
LISTING_MAX_AGE = timedelta(hours=24)
RESOURCE_NAME = re.compile(r"^cene_proizvoda_.+\.csv$", re.IGNORECASE)


class PortalRefused(RuntimeError):
    """The portal answered with a client error (e.g. 403) that retrying won't fix."""


@dataclass(frozen=True)
class Resource:
    retailer: str
    dataset_title: str
    dataset_page: str
    resource_url: str
    filename: str
    filesize: int | None
    last_modified: str | None
    checksum: str | None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def resource_filename(resource: dict[str, Any]) -> str:
    path = unquote(urlsplit(resource.get("url") or "").path)
    name = path.rsplit("/", 1)[-1]
    return name or (resource.get("title") or "").strip()


def _checksum(resource: dict[str, Any]) -> str | None:
    checksum = resource.get("checksum") or {}
    if checksum.get("value"):
        return f"{checksum.get('type', 'unknown')}:{checksum['value']}"
    return None


def discover(
    api: CachedClient,
    queries: tuple[str, ...] = SEARCH_QUERIES,
    max_age: timedelta | None = LISTING_MAX_AGE,
) -> list[Resource]:
    """Search the portal and return every price-list resource, one per resource URL."""
    found: dict[str, Resource] = {}
    for query in queries:
        page = 1
        while True:
            try:
                data = api.get_json(
                    f"{API_BASE}datasets/",
                    params={"q": query, "page": page, "page_size": PAGE_SIZE},
                    max_age=max_age,
                )
            except httpx.HTTPStatusError as exc:
                raise PortalRefused(
                    f"data.gov.rs answered HTTP {exc.response.status_code} for {exc.request.url}"
                ) from exc
            for dataset in data.get("data", []):
                organization = dataset.get("organization") or {}
                for res in dataset.get("resources", []):
                    filename = resource_filename(res)
                    url = res.get("url")
                    if not url or not RESOURCE_NAME.match(filename) or url in found:
                        continue
                    found[url] = Resource(
                        retailer=organization.get("name") or dataset.get("title") or "?",
                        dataset_title=dataset.get("title") or "",
                        dataset_page=dataset.get("page") or "",
                        resource_url=url,
                        filename=filename,
                        filesize=res.get("filesize"),
                        last_modified=res.get("last_modified"),
                        checksum=_checksum(res),
                    )
            if not data.get("next_page"):
                break
            page += 1
    return sorted(found.values(), key=lambda r: (r.retailer.lower(), r.filename))


def _portal_meta(resource: Resource) -> dict[str, Any]:
    return {
        "filesize": resource.filesize,
        "last_modified": resource.last_modified,
        "checksum": resource.checksum,
    }


def download(
    client: httpx.Client,
    cache: HttpCache,
    resource: Resource,
    dest_dir: Path,
    retry_policy: Any = None,
) -> str:
    """Download one resource into ``dest_dir``. Returns "downloaded" or "unchanged"."""
    dest = dest_dir / resource.filename
    previous = cache.get_download(resource.resource_url)
    local_ok = previous is not None and dest.exists() and sha256_file(dest) == previous["sha256"]
    if local_ok and previous["meta"].get("portal") == _portal_meta(resource):
        return "unchanged"

    headers = {}
    if local_ok:
        validators = previous["meta"].get("validators", {})
        if validators.get("etag"):
            headers["If-None-Match"] = validators["etag"]
        if validators.get("last-modified"):
            headers["If-Modified-Since"] = validators["last-modified"]

    dest_dir.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")

    @(retry_policy or retrying())
    def _stream() -> tuple[int, dict[str, str], str, int]:
        with client.stream("GET", resource.resource_url, headers=headers) as response:
            if response.status_code == 304:
                return 304, dict(response.headers), "", 0
            if 400 <= response.status_code < 500 and response.status_code != 429:
                raise PortalRefused(
                    f"HTTP {response.status_code} downloading {resource.resource_url}"
                )
            response.raise_for_status()
            digest, size = hashlib.sha256(), 0
            with part.open("wb") as fh:
                for chunk in response.iter_bytes():
                    fh.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            return response.status_code, dict(response.headers), digest.hexdigest(), size

    status, response_headers, sha256, size = _stream()
    validators = {
        k: response_headers[k] for k in ("etag", "last-modified") if k in response_headers
    }
    if status == 304:
        meta = {**previous["meta"], "portal": _portal_meta(resource)}
        cache.put_download(
            resource.resource_url, previous["path"], previous["sha256"], previous["size"], meta
        )
        return "unchanged"
    part.replace(dest)
    meta = {"portal": _portal_meta(resource), "validators": validators}
    cache.put_download(resource.resource_url, str(dest), sha256, size, meta)
    return "downloaded"
