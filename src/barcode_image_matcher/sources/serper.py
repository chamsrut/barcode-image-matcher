"""Serper image search (Google Images), the only paid source.

Requests go through the SQLite cache, so each query is paid for once. ``SERPER_MAX_CALLS`` is
enforced in one place, ``SerperClient._spend``: it runs before every attempt that would reach
Serper (retries count, cache hits don't) and raises ``CallCapReached`` once the run has used
its allowance.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlsplit

import httpx

from barcode_image_matcher.cache import AsyncCachedClient, CachedResponse, HttpCache
from barcode_image_matcher.sources import Candidate

PROVIDER = "serper"
IMAGES_URL = "https://google.serper.dev/images"
COUNTRY = "rs"


class CallCapReached(RuntimeError):
    """The run has made SERPER_MAX_CALLS requests to Serper."""


class MissingApiKey(RuntimeError):
    """SERPER_API_KEY is not set and a request would need it."""


class SerperRefused(RuntimeError):
    """Serper rejected a request (key, credits or query); retrying won't help."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"Serper refused the request: HTTP {status}")
        self.detail = detail  # Serper's own words: for the terminal, kept out of reports


def request_body(query: str) -> dict[str, str]:
    return {"q": " ".join(query.split()), "gl": COUNTRY}


def lookup(cache: HttpCache, query: str) -> CachedResponse | None:
    """The cached answer for ``query``, if any; never touches the network."""
    return cache.lookup(PROVIDER, "POST", IMAGES_URL, body=request_body(query))


class SerperClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        cache: HttpCache,
        *,
        api_key: str | None,
        max_calls: int,
        retry_policy: Callable | None = None,
    ):
        self.max_calls = max_calls
        self.calls = 0
        self._api_key = api_key
        self.http = AsyncCachedClient(
            PROVIDER, client, cache, retry_policy=retry_policy, before_network=self._spend
        )

    async def _spend(self) -> None:
        """The only way to the network: checks the key and the per-run call cap."""
        if not self._api_key:
            raise MissingApiKey("SERPER_API_KEY is not set (add it to .env)")
        if self.calls >= self.max_calls:
            raise CallCapReached(f"SERPER_MAX_CALLS={self.max_calls} reached")
        self.calls += 1

    def stop_spending(self) -> None:
        """Refuse every further request of this run (cache hits still work)."""
        self.max_calls = self.calls

    async def images(self, query: str) -> CachedResponse:
        try:
            return await self.http.request(
                "POST",
                IMAGES_URL,
                body=request_body(query),
                headers={"X-API-KEY": self._api_key or ""},
            )
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status < 500 and status != 429:
                raise SerperRefused(status, exc.response.text[:200]) from exc
            raise


def _host(url: str | None) -> str | None:
    """The host of a result page: what Serper's ``domain`` holds when it is there."""
    return urlsplit(url).hostname if url else None


def candidates(source: str, response: CachedResponse) -> list[Candidate]:
    """Image results in Serper's order; results without an image URL are skipped."""
    items = response.json().get("images") or []
    return [
        Candidate(
            source=source,
            rank=rank,
            title=item.get("title") or "",
            image_url=item["imageUrl"],
            page_url=item.get("link"),
            domain=item.get("domain") or _host(item.get("link")),
            width=item.get("imageWidth"),
            height=item.get("imageHeight"),
        )
        for rank, item in enumerate(items, 1)
        if item.get("imageUrl")
    ]
