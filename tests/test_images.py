"""images.py: download, checks and WebP conversion, against mocked HTTP and in-memory images."""

import asyncio
import io
from dataclasses import replace

import httpx
import pytest
import respx
from PIL import Image

from barcode_image_matcher.cache import HttpCache
from barcode_image_matcher.config import USER_AGENT, ImageConfig
from barcode_image_matcher.images import download_image

URL = "https://img.example.com/p.jpg"
JPEG = {"content-type": "image/jpeg"}


def encode(image, fmt="JPEG"):
    out = io.BytesIO()
    image.save(out, format=fmt)
    return out.getvalue()


def photo(size=(300, 200)):
    """A non-uniform picture: a horizontal gradient."""
    image = Image.new("RGB", size)
    image.putdata([(x * 255 // size[0], 80, 200) for _ in range(size[1]) for x in range(size[0])])
    return image


def run(tmp_path, cfg=None, urls=(URL,)):
    """Download each url to its own file; returns the results (the mock must be active)."""

    async def main():
        with HttpCache(tmp_path / "cache.sqlite") as cache:
            async with httpx.AsyncClient(
                headers={"User-Agent": USER_AGENT}, follow_redirects=True
            ) as client:
                return [
                    await download_image(
                        client,
                        cache,
                        url,
                        tmp_path / "images" / f"{i}.webp",
                        cfg or ImageConfig(),
                        tmp_path,
                    )
                    for i, url in enumerate(urls)
                ]

    return asyncio.run(main())


def serve(body, content_type="image/jpeg", status=200, headers=None):
    respx.get(URL).respond(
        status, content=body, headers={"content-type": content_type, **(headers or {})}
    )


@respx.mock
def test_good_jpeg_becomes_webp(tmp_path):
    serve(encode(photo()))
    (result,) = run(tmp_path)
    assert result.ok and result.reason is None and not result.cached
    assert (result.width, result.height) == (300, 200)
    assert result.content_type == "image/jpeg"
    with Image.open(result.path) as written:
        assert written.format == "WEBP" and written.size == (300, 200)
    assert respx.calls.last.request.headers["user-agent"] == USER_AGENT


@respx.mock
def test_transparent_png_is_composited_on_white(tmp_path):
    # a visible square so the image is not blank
    image = Image.new("RGBA", (200, 200), (255, 0, 0, 0))
    image.paste((0, 0, 255, 255), (0, 0, 50, 50))
    serve(encode(image, "PNG"), "image/png")
    (result,) = run(tmp_path)
    assert result.ok
    with Image.open(result.path) as written:
        assert written.mode == "RGB"
        assert min(written.getpixel((150, 150))) >= 250
        assert written.getpixel((10, 10))[2] > 200


@respx.mock
def test_too_small(tmp_path):
    serve(encode(photo((100, 100))))
    assert run(tmp_path)[0].reason == "too_small"


@respx.mock
def test_extreme_aspect(tmp_path):
    serve(encode(photo((1000, 200))))
    assert run(tmp_path, replace(ImageConfig(), min_side=100))[0].reason == "extreme_aspect"

    serve(encode(photo((10, 1))))
    assert run(tmp_path)[0].reason == "too_small"


@respx.mock
def test_blank_image(tmp_path):
    serve(encode(Image.new("RGB", (300, 300), (240, 240, 240)), "PNG"), "image/png")
    assert run(tmp_path)[0].reason == "blank"


@respx.mock
def test_html_with_html_content_type(tmp_path):
    serve(b"<html>nope</html>", "text/html; charset=utf-8")
    result = run(tmp_path)[0]
    assert (result.ok, result.reason) == (False, "not_image_content_type")


@respx.mock
def test_svg_is_not_a_raster_image(tmp_path):
    serve(b"<svg/>", "image/svg+xml")
    assert run(tmp_path)[0].reason == "not_image_content_type"


@respx.mock
def test_html_served_as_jpeg_is_broken(tmp_path):
    serve(b"<html>not an image</html>")
    result = run(tmp_path)[0]
    assert result.reason == "broken" and result.sha256 and result.bytes == 25


@respx.mock
def test_truncated_jpeg_is_broken(tmp_path):
    data = encode(photo((600, 600)))
    serve(data[: len(data) // 2])
    assert run(tmp_path)[0].reason == "broken"
    assert not (tmp_path / "images" / "0.webp").exists()


@respx.mock
def test_octet_stream_is_accepted(tmp_path):
    serve(encode(photo()), "application/octet-stream")
    assert run(tmp_path)[0].ok


@respx.mock
def test_body_over_cap(tmp_path):
    cfg = replace(ImageConfig(), max_bytes=1000)
    serve(encode(photo((600, 600))))
    assert run(tmp_path, cfg)[0].reason == "too_many_bytes"


@respx.mock
def test_content_length_over_cap(tmp_path):
    cfg = replace(ImageConfig(), max_bytes=1000)
    serve(b"x", headers={"content-length": "5000"})
    assert run(tmp_path, cfg)[0].reason == "too_many_bytes"


@respx.mock
def test_too_many_pixels(tmp_path):
    cfg = replace(ImageConfig(), max_pixels=10_000)
    serve(encode(photo((300, 200))))
    assert run(tmp_path, cfg)[0].reason == "too_many_pixels"


@respx.mock
def test_http_error(tmp_path):
    serve(b"gone", "text/html", status=404)
    assert run(tmp_path)[0].reason == "http_error"


@respx.mock
def test_timeout(tmp_path):
    respx.get(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    assert run(tmp_path)[0].reason == "timeout"


@respx.mock
def test_connection_error(tmp_path):
    respx.get(URL).mock(side_effect=httpx.ConnectError("down"))
    assert run(tmp_path)[0].reason == "http_error"


@respx.mock
def test_redirect_is_followed(tmp_path):
    respx.get(URL).respond(302, headers={"location": "https://cdn.example.com/real.jpg"})
    respx.get("https://cdn.example.com/real.jpg").respond(
        200, content=encode(photo()), headers={"content-type": "image/jpeg"}
    )
    assert run(tmp_path)[0].ok


@respx.mock
def test_second_call_reuses_the_file(tmp_path):
    serve(encode(photo()))
    first = run(tmp_path)[0]
    assert respx.calls.call_count == 1
    again = run(tmp_path)[0]
    assert respx.calls.call_count == 1
    assert again.ok and again.cached and not first.cached
    assert (again.width, again.height, again.sha256) == (first.width, first.height, first.sha256)


@respx.mock
def test_a_file_overwritten_by_another_url_is_not_reused(tmp_path):
    # A later run picked another picture for the same product, so the WebP no longer holds
    # the first URL's image.
    other = "https://img.example.com/other.jpg"
    serve(encode(photo()))
    respx.get(other).respond(200, content=encode(photo((200, 300))), headers=JPEG)

    async def fetch(url):
        with HttpCache(tmp_path / "cache.sqlite") as cache:
            async with httpx.AsyncClient() as client:
                dest = tmp_path / "images" / "same.webp"
                return await download_image(client, cache, url, dest, ImageConfig(), tmp_path)

    asyncio.run(fetch(URL))
    asyncio.run(fetch(other))
    again = asyncio.run(fetch(URL))
    assert again.ok and not again.cached
    assert (again.width, again.height) == (300, 200)
    assert respx.calls.call_count == 3


@respx.mock
def test_missing_file_is_downloaded_again(tmp_path):
    serve(encode(photo()))
    first = run(tmp_path)[0]
    first.path.unlink()
    assert not run(tmp_path)[0].cached
    assert respx.calls.call_count == 2


@respx.mock
def test_failures_are_not_cached(tmp_path):
    serve(b"nope", status=500)
    run(tmp_path)
    serve(encode(photo()))
    assert run(tmp_path)[0].ok


@respx.mock
def test_as_dict_has_a_relative_path(tmp_path):
    serve(encode(photo()))
    result = run(tmp_path)[0]
    record = result.as_dict(tmp_path)
    assert record["path"] == "images/0.webp"
    assert str(tmp_path) not in repr(record)

    serve(b"nope", status=404)
    assert run(tmp_path / "other")[0].as_dict(tmp_path)["path"] is None


@respx.mock
def test_exif_orientation_is_applied(tmp_path):
    image = photo((300, 200))
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees: the picture is stored sideways
    out = io.BytesIO()
    image.save(out, format="JPEG", exif=exif)
    serve(out.getvalue())
    result = run(tmp_path)[0]
    assert (result.width, result.height) == (200, 300)


def test_bad_dest_outside_root_is_a_programming_error(tmp_path):
    with pytest.raises(ValueError):
        asyncio.run(
            download_image(None, None, URL, tmp_path / "a.webp", ImageConfig(), tmp_path / "x")
        )


@pytest.mark.parametrize(  # rejected before any connection is made, so no mock is needed
    "url", ["https://xn--/a.jpg", "ftp://img.example.com/p.jpg", "x-raw-image:///abc", ""]
)
def test_a_url_that_cannot_be_sent_is_bad_url(tmp_path, url):
    result = run(tmp_path, urls=(url,))[0]
    assert (result.ok, result.reason) == (False, "bad_url")
