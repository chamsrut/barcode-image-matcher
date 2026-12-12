"""Open Food Facts: product data and a front image by barcode (free; images are CC BY-SA).

One GET per product to ``/api/v2/product/{code}.json``, asking only for the fields retrieval
uses. Answers are cached without a maximum age, "product not found" (HTTP 404) included.
Requests carry ``OFF_USER_AGENT`` (the generic project User-Agent if it is unset) and go one at
a time, retries included, at most one every ``MIN_INTERVAL`` seconds. That is far below the
documented limit of 100 product reads a minute, but in December 2026 the API answered most
requests sent 0.7 s apart with HTTP 429.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import httpx
from tenacity import wait_exponential

from barcode_image_matcher.cache import AsyncCachedClient, CachedResponse, HttpCache, retrying
from barcode_image_matcher.sources import Candidate

PROVIDER = "off"
PRODUCT_URL = "https://world.openfoodfacts.org/api/v2/product/{code}.json"
PRODUCT_PAGE = "https://world.openfoodfacts.org/product/{code}"
FIELDS = "code,product_name,brands,quantity,image_front_url,image_url"
MIN_INTERVAL = 6.0  # seconds between requests: 10 a minute
RETRY_WAIT = wait_exponential(multiplier=10, min=10, max=60)  # 10, 20, 40 s between attempts
LICENSE = "CC BY-SA"
ATTRIBUTION = "Open Food Facts contributors"


class Stopped(RuntimeError):
    """The run has stopped, so no more requests go to Open Food Facts."""


def lookup(cache: HttpCache, code: str) -> CachedResponse | None:
    """The cached answer for ``code``, if any; never touches the network."""
    return cache.lookup(PROVIDER, "GET", PRODUCT_URL.format(code=code), {"fields": FIELDS})


class OffClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        cache: HttpCache,
        *,
        user_agent: str,
        min_interval: float = MIN_INTERVAL,
        retry_policy: Callable | None = None,
    ):
        self.user_agent = user_agent
        self.min_interval = min_interval
        self._turn = asyncio.Lock()
        self._next_at = 0.0
        self._stopped = False
        self.http = AsyncCachedClient(
            PROVIDER,
            client,
            cache,
            cache_statuses=(200, 404),
            retry_policy=retry_policy or retrying(wait=RETRY_WAIT),
            before_network=self._pace,
        )

    def stop(self) -> None:
        """Send nothing more; answers already in the cache are still served."""
        self._stopped = True

    async def _pace(self) -> None:
        delay = self._next_at - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        if self._stopped:  # checked after the pause: the run may have halted meanwhile
            raise Stopped("the run has stopped")
        self._next_at = time.monotonic() + self.min_interval

    async def product(self, code: str) -> CachedResponse:
        async with self._turn:  # one request at a time, so a 429 pauses them all
            return await self.http.request(
                "GET",
                PRODUCT_URL.format(code=code),
                params={"fields": FIELDS},
                headers={"User-Agent": self.user_agent},
            )


def found(response: CachedResponse) -> bool:
    """Whether Open Food Facts knows the product."""
    if response.status != 200:
        return False
    data = response.json()
    return data.get("status") == 1 and bool(data.get("product"))


def candidates(code: str, response: CachedResponse) -> list[Candidate]:
    """The product's front image, titled with its name, brands and quantity."""
    if not found(response):
        return []
    product = response.json()["product"]
    image = product.get("image_front_url") or product.get("image_url")
    if not image:
        return []
    parts = (product.get(field) for field in ("product_name", "brands", "quantity"))
    return [
        Candidate(
            source="off",
            rank=1,
            title=" ".join(str(part).strip() for part in parts if part),
            image_url=image,
            page_url=PRODUCT_PAGE.format(code=code),
            domain="openfoodfacts.org",
            license=LICENSE,
            attribution=ATTRIBUTION,
        )
    ]
