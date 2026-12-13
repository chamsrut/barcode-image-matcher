"""Download candidate images, check them and convert them to WebP.

Candidate URLs come from web search, so nothing about them is trusted: the body is streamed and
cut at a size cap, the content type and the real bytes are both checked, the pixel count is read
from the header before anything is decoded (decompression bombs), and the result is written
atomically so an interrupted run never leaves a half-written file that a rerun would reuse.
Problems with one image are reported as a reason code, never raised past download_image.
"""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageOps

from barcode_image_matcher.cache import HttpCache
from barcode_image_matcher.config import ImageConfig

_ACCEPTED_TYPES = ("application/octet-stream",)
_NOT_RASTER = ("image/svg+xml",)  # an image/* type that Pillow cannot read
_UNREADABLE = (OSError, SyntaxError, ValueError, EOFError)  # what Pillow raises on bad bytes


class ImageRejected(Exception):
    """The image cannot be used; ``reason`` is the reason code."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ImageResult:
    url: str
    ok: bool
    reason: str | None  # None when ok
    path: Path | None  # the WebP written (ok only)
    width: int | None
    height: int | None
    content_type: str | None
    bytes: int | None  # downloaded size
    sha256: str | None  # of the downloaded bytes
    cached: bool = False  # an earlier run's WebP for this url and path was reused

    def as_dict(self, root: Path) -> dict[str, Any]:
        """JSON-ready; the path is relative to ``root`` so no local path reaches a log."""
        return {
            "url": self.url,
            "ok": self.ok,
            "reason": self.reason,
            "path": self.path.relative_to(root).as_posix() if self.path else None,
            "width": self.width,
            "height": self.height,
            "content_type": self.content_type,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "cached": self.cached,
        }


def _content_type_ok(content_type: str | None) -> bool:
    if not content_type:
        return True
    if content_type in _NOT_RASTER:
        return False
    return content_type.startswith("image/") or content_type in _ACCEPTED_TYPES


async def fetch_image(
    client: httpx.AsyncClient, url: str, cfg: ImageConfig
) -> tuple[bytes, str | None]:
    """Stream ``url`` and return (body, content type), giving up beyond ``cfg.max_bytes``.

    Streaming lets a huge body be cut off without reading it all; a declared Content-Length over
    the cap is refused before any body arrives.
    """
    try:
        async with client.stream("GET", url, timeout=cfg.timeout_s) as response:
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if not _content_type_ok(content_type):
                raise ImageRejected("not_image_content_type")
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > cfg.max_bytes:
                raise ImageRejected("too_many_bytes")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > cfg.max_bytes:
                    raise ImageRejected("too_many_bytes")
    except httpx.TimeoutException as exc:
        raise ImageRejected("timeout") from exc
    except (httpx.InvalidURL, httpx.UnsupportedProtocol, ValueError) as exc:
        raise ImageRejected("bad_url") from exc  # ValueError includes UnicodeError (idna)
    except httpx.HTTPError as exc:
        raise ImageRejected("http_error") from exc
    return bytes(body), content_type or None


def _open(data: bytes, cfg: ImageConfig) -> Image.Image:
    """Open the image and check its size from the header, before any pixel is decoded."""
    try:
        image = Image.open(io.BytesIO(data))
    except Image.DecompressionBombError as exc:
        raise ImageRejected("too_many_pixels") from exc
    except _UNREADABLE as exc:
        raise ImageRejected("broken") from exc
    width, height = image.size
    if width * height > cfg.max_pixels:
        raise ImageRejected("too_many_pixels")
    return image


def _to_rgb(image: Image.Image) -> Image.Image:
    """RGB copy of the first frame, with transparency shown on white (not black)."""
    if image.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        return flat
    return image.convert("RGB")


def convert_to_webp(data: bytes, dest: Path, cfg: ImageConfig) -> tuple[int, int]:
    """Check the image and write it as RGB WebP to ``dest``; returns (width, height)."""
    image = _open(data, cfg)
    try:
        image.verify()
    except _UNREADABLE as exc:
        raise ImageRejected("broken") from exc
    image = _open(data, cfg)  # verify() leaves the image unusable
    width, height = image.size
    if min(width, height) < cfg.min_side:
        raise ImageRejected("too_small")
    if max(width, height) / min(width, height) > cfg.max_aspect_ratio:
        raise ImageRejected("extreme_aspect")
    try:
        image.seek(0)
        image = _to_rgb(ImageOps.exif_transpose(image))
    except _UNREADABLE as exc:  # a truncated file only fails once decoded
        raise ImageRejected("broken") from exc
    if all(high - low < cfg.min_value_range for low, high in image.getextrema()):
        raise ImageRejected("blank")
    dest.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=dest.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as fh:
            image.save(fh, format="WEBP", quality=cfg.webp_quality)
        os.replace(temp_name, dest)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise
    return image.size


def _file_sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


async def download_image(
    client: httpx.AsyncClient,
    cache: HttpCache,
    url: str,
    dest: Path,
    cfg: ImageConfig,
    root: Path,
) -> ImageResult:
    """Fetch ``url`` and store it as WebP at ``dest``; a failure is returned, not raised.

    A successful download is recorded in the cache with its path relative to ``root`` and the
    WebP's hash, and is reused while that file still holds that WebP: a later run that picks
    another URL for the same product overwrites the file. Failures are not cached, so a rerun
    tries again.
    """
    relative = dest.relative_to(root).as_posix()
    known = cache.get_download(url)
    if (
        known
        and known["path"] == relative
        and _file_sha256(dest) == known["meta"].get("webp_sha256")
    ):
        meta = known["meta"]
        return ImageResult(
            url,
            True,
            None,
            dest,
            meta.get("width"),
            meta.get("height"),
            meta.get("content_type"),
            known["size"],
            known["sha256"],
            cached=True,
        )
    content_type = size = digest = None
    try:
        data, content_type = await fetch_image(client, url, cfg)
        size, digest = len(data), hashlib.sha256(data).hexdigest()
        width, height = convert_to_webp(data, dest, cfg)
    except ImageRejected as exc:
        return ImageResult(url, False, exc.reason, None, None, None, content_type, size, digest)
    meta = {
        "width": width,
        "height": height,
        "content_type": content_type,
        "webp_sha256": _file_sha256(dest),
    }
    cache.put_download(url, relative, digest, size, meta)
    return ImageResult(url, True, None, dest, width, height, content_type, size, digest)
