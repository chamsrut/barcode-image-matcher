"""SQLite cache for external HTTP responses, plus retrying, cache-first clients.

Every response from an external API is stored under (provider, key), where the key is a hash
of the normalized request (method, URL with sorted query parameters, JSON body). A cache hit
never touches the network. Entries can be given a maximum age by the caller: portal listings
expire so reruns can see new files, while Serper and Open Food Facts answers never expire.
Request headers, where API keys go, are neither part of the key nor stored.

Large file downloads are not copied into SQLite: the files live under ``data/`` and only their
metadata (URL, sha256, size, validators) is kept in the ``downloads`` table.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    provider   TEXT NOT NULL,
    key        TEXT NOT NULL,
    request    TEXT NOT NULL,
    status     INTEGER NOT NULL,
    headers    TEXT NOT NULL,
    body       BLOB NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (provider, key)
);
CREATE TABLE IF NOT EXISTS downloads (
    url        TEXT PRIMARY KEY,
    path       TEXT NOT NULL,
    sha256     TEXT NOT NULL,
    size       INTEGER NOT NULL,
    meta       TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
"""

_KEPT_HEADERS = ("content-type", "etag", "last-modified")


def _now() -> datetime:
    return datetime.now(UTC)


def normalize_request(
    method: str, url: str, params: dict[str, Any] | None = None, body: Any = None
) -> dict[str, Any]:
    """Canonical form of a request: upper-case method, lower-case host, sorted query params."""
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query += [(k, str(v)) for k, v in (params or {}).items() if v is not None]
    canonical_url = urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path or "/",
            urlencode(sorted(query)),
            "",
        )
    )
    return {"method": method.upper(), "url": canonical_url, "body": body}


def request_key(request: dict[str, Any]) -> str:
    blob = json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CachedResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    fetched_at: datetime

    def json(self) -> Any:
        return json.loads(self.body)


class HttpCache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> HttpCache:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def get(
        self, provider: str, key: str, max_age: timedelta | None = None
    ) -> CachedResponse | None:
        row = self._db.execute(
            "SELECT status, headers, body, fetched_at FROM http_cache WHERE provider=? AND key=?",
            (provider, key),
        ).fetchone()
        if row is None:
            return None
        fetched_at = datetime.fromisoformat(row[3])
        if max_age is not None and _now() - fetched_at > max_age:
            return None
        return CachedResponse(row[0], json.loads(row[1]), row[2], fetched_at)

    def put(
        self,
        provider: str,
        key: str,
        request: dict[str, Any],
        status: int,
        headers: dict[str, str],
        body: bytes,
    ) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO http_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                provider,
                key,
                json.dumps(request, sort_keys=True, ensure_ascii=False),
                status,
                json.dumps(headers, sort_keys=True),
                body,
                _now().isoformat(),
            ),
        )
        self._db.commit()

    def lookup(
        self,
        provider: str,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        body: Any = None,
    ) -> CachedResponse | None:
        """The cached response to a request, if any; never touches the network."""
        return self.get(provider, request_key(normalize_request(method, url, params, body)))

    def get_download(self, url: str) -> dict[str, Any] | None:
        row = self._db.execute(
            "SELECT path, sha256, size, meta, fetched_at FROM downloads WHERE url=?", (url,)
        ).fetchone()
        if row is None:
            return None
        return {
            "path": row[0],
            "sha256": row[1],
            "size": row[2],
            "meta": json.loads(row[3]),
            "fetched_at": row[4],
        }

    def put_download(
        self, url: str, path: str, sha256: str, size: int, meta: dict[str, Any]
    ) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO downloads VALUES (?, ?, ?, ?, ?, ?)",
            (url, path, sha256, size, json.dumps(meta, sort_keys=True), _now().isoformat()),
        )
        self._db.commit()


def is_retryable(exc: BaseException) -> bool:
    """Retry on timeouts, connection errors, 429 and 5xx; never on other 4xx (e.g. 403)."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    return isinstance(exc, httpx.TransportError)


def retrying(attempts: int = 4, wait: Callable | None = None) -> Callable:
    return retry(
        retry=retry_if_exception(is_retryable),
        stop=stop_after_attempt(attempts),
        wait=wait or wait_exponential(multiplier=1, min=1, max=30),
        reraise=True,
    )


class NotJsonResponse(httpx.HTTPError):
    """A response with a status worth caching whose body isn't JSON; it is never cached."""


def _json_body(response: httpx.Response, url: str) -> Any:
    """The parsed body; one that isn't JSON (a captive portal's page, say) raises."""
    try:
        return json.loads(response.content)
    except ValueError as exc:
        raise NotJsonResponse(f"HTTP {response.status_code} from {url} is not JSON") from exc


class CachedClient:
    """Cache-first JSON GETs for one provider, with retries on transient failures.

    A body that isn't JSON raises ``NotJsonResponse`` and is not stored.
    """

    def __init__(
        self,
        provider: str,
        client: httpx.Client,
        cache: HttpCache,
        retry_policy: Callable | None = None,
    ):
        self.provider = provider
        self.client = client
        self.cache = cache
        self.network_calls = 0
        self._retry = retry_policy or retrying()

    def get_json(
        self, url: str, params: dict[str, Any] | None = None, max_age: timedelta | None = None
    ) -> Any:
        request = normalize_request("GET", url, params)
        key = request_key(request)
        cached = self.cache.get(self.provider, key, max_age=max_age)
        if cached is not None:
            return cached.json()

        @self._retry
        def _fetch() -> httpx.Response:
            self.network_calls += 1
            response = self.client.get(request["url"])
            response.raise_for_status()
            return response

        response = _fetch()
        data = _json_body(response, request["url"])
        headers = {k: response.headers[k] for k in _KEPT_HEADERS if k in response.headers}
        self.cache.put(self.provider, key, request, response.status_code, headers, response.content)
        return data


class AsyncCachedClient:
    """Cache-first requests for one provider on an ``httpx.AsyncClient``, with retries.

    ``before_network`` is awaited before every attempt that would reach the network, retries
    included: Serper enforces its call cap there, Open Food Facts paces its requests. Responses
    with a status in ``cache_statuses`` are stored without a maximum age (Open Food Facts keeps
    its 404 "product not found" too) if their body is JSON; one that isn't, like a captive
    portal's login page, raises ``NotJsonResponse`` and is not stored. Any other status raises
    ``httpx.HTTPStatusError``.
    """

    def __init__(
        self,
        provider: str,
        client: httpx.AsyncClient,
        cache: HttpCache,
        *,
        cache_statuses: tuple[int, ...] = (200,),
        retry_policy: Callable | None = None,
        before_network: Callable[[], Awaitable[None]] | None = None,
    ):
        self.provider = provider
        self.client = client
        self.cache = cache
        self.cache_statuses = cache_statuses
        self.network_calls = 0
        self.cache_hits = 0
        self._retry = retry_policy or retrying()
        self._before_network = before_network

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> CachedResponse:
        request = normalize_request(method, url, params, body)
        key = request_key(request)
        cached = self.cache.get(self.provider, key)
        if cached is not None:
            self.cache_hits += 1
            return cached

        @self._retry
        async def _fetch() -> httpx.Response:
            if self._before_network is not None:
                await self._before_network()
            self.network_calls += 1
            response = await self.client.request(method, request["url"], json=body, headers=headers)
            if response.status_code not in self.cache_statuses:
                response.raise_for_status()
                raise httpx.HTTPStatusError(
                    f"Unexpected HTTP {response.status_code} for {request['url']}",
                    request=response.request,
                    response=response,
                )
            _json_body(response, request["url"])  # raises if the body isn't JSON
            return response

        response = await _fetch()
        kept = {k: response.headers[k] for k in _KEPT_HEADERS if k in response.headers}
        self.cache.put(self.provider, key, request, response.status_code, kept, response.content)
        return CachedResponse(response.status_code, kept, response.content, _now())
