"""Sources: price lists (the data.gov.rs API, files downloaded by hand from chain websites) and
image candidates (Open Food Facts, Serper)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Candidate:
    """One image found for a product, with the text that came with it."""

    source: str  # "off" | "serper_barcode" | "serper_text"
    rank: int  # position in the source's results, from 1
    title: str
    image_url: str
    page_url: str | None = None
    domain: str | None = None
    width: int | None = None
    height: int | None = None
    license: str | None = None
    attribution: str | None = None


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def read_sources(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def write_sources(path: Path, origin: str, section: dict[str, Any]) -> None:
    """Replace one origin's section of ``reports/sources.json`` and keep the others."""
    data = read_sources(path)
    data[origin] = section
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
