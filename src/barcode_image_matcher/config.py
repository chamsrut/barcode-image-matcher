"""Settings from the environment (``.env`` via python-dotenv) and project paths.

Secrets are read here and nowhere else; they are excluded from ``repr`` so they can't end up
in logs or tracebacks.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from barcode_image_matcher import __version__

USER_AGENT = f"barcode-image-matcher/{__version__}"


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def raw(self) -> Path:
        return self.data / "raw"

    @property
    def interim(self) -> Path:
        return self.data / "interim"

    @property
    def out(self) -> Path:
        return self.data / "out"

    @property
    def images(self) -> Path:
        return self.data / "images"

    @property
    def cache_db(self) -> Path:
        return self.data / "cache.sqlite"

    @property
    def reports(self) -> Path:
        return self.root / "reports"

    @property
    def sources_json(self) -> Path:
        return self.reports / "sources.json"

    @property
    def readme(self) -> Path:
        return self.root / "README.md"


@dataclass(frozen=True)
class Settings:
    paths: Paths
    serper_max_calls: int = 300
    serper_price_per_1k: float = 1.00
    http_concurrency: int = 8
    off_user_agent: str | None = field(default=None, repr=False)  # often has a contact email
    serper_api_key: str | None = field(default=None, repr=False)


def _int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value else default


def _float(name: str, default: float) -> float:
    value = os.environ.get(name, "").strip()
    return float(value) if value else default


def load_settings(root: Path | None = None) -> Settings:
    """Load ``.env`` from the project root (without overriding real env vars) and build Settings."""
    root = (root or Path.cwd()).resolve()
    load_dotenv(root / ".env", override=False)
    return Settings(
        paths=Paths(root),
        serper_max_calls=_int("SERPER_MAX_CALLS", 300),
        serper_price_per_1k=_float("SERPER_PRICE_PER_1K", 1.00),
        http_concurrency=_int("HTTP_CONCURRENCY", 8),
        off_user_agent=os.environ.get("OFF_USER_AGENT") or None,
        serper_api_key=os.environ.get("SERPER_API_KEY") or None,
    )
