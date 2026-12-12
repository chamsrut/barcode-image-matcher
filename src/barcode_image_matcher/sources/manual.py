"""Price lists downloaded by hand from the chains' own websites.

``bim fetch --from-dir data/manual`` treats each subfolder as one chain. Every CSV in it is read
with ``pricelists.read_price_list`` so its encoding, delimiter, header and value formats are
detected and every difference from the standard layout is logged; the chain, stores,
price-list dates, sha256 and source page are recorded in ``reports/sources.json``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from barcode_image_matcher.pricelists import ParsedFile, read_price_list
from barcode_image_matcher.sources import sha256_file


@dataclass(frozen=True)
class ChainInfo:
    name: str
    source_page: str
    how: str


# Where each chain publishes its price lists (the law requires machine-readable files).
KNOWN_CHAINS = {
    "lidl": ChainInfo("Lidl", "https://www.lidl.rs", 'link "Lidl cenovnik" on the home page'),
    "maxi": ChainInfo("Maxi", "https://www.maxi.rs/cenovnici", "one CSV per store"),
}


@dataclass
class RegisteredFile:
    chain: str
    path: Path
    display_path: str
    parsed: ParsedFile
    sha256: str


def find_files(root: Path) -> list[tuple[str, Path]]:
    """(chain folder name, file) for every CSV one level below ``root``."""
    found = []
    for chain_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for path in sorted(chain_dir.iterdir()):
            if path.is_file() and path.suffix.lower() == ".csv":
                found.append((chain_dir.name.lower(), path))
    return found


def _display(path: Path, project_root: Path) -> str:
    """Path relative to the project root (files outside it are refused by the CLI)."""
    return path.resolve().relative_to(project_root.resolve()).as_posix()


def register(root: Path, project_root: Path, limit: int | None = None) -> list[RegisteredFile]:
    files = find_files(root)
    if limit is not None:
        files = files[:limit]
    registered = []
    for chain, path in files:
        display = _display(path, project_root)
        parsed = read_price_list(path, chain, display_path=display)
        registered.append(RegisteredFile(chain, path, display, parsed, sha256_file(path)))
    return registered


def sources_section(root: Path, project_root: Path, files: list[RegisteredFile]) -> dict[str, Any]:
    """The ``manual`` section of ``reports/sources.json``."""
    entries = []
    for f in files:
        info = KNOWN_CHAINS.get(f.chain)
        report = f.parsed.report
        entries.append(
            {
                "chain": f.chain,
                "chain_name": info.name if info else f.chain,
                "source_page": info.source_page if info else None,
                "source_note": info.how if info else "unknown chain: add it to KNOWN_CHAINS",
                "file": f.display_path,
                "sha256": f.sha256,
                "size_bytes": report.size_bytes,
                "stores": [{"id": k, "name": v} for k, v in sorted(report.stores.items())],
                "price_list_dates": sorted(report.list_dates),
                "price_list_date_source": report.list_date_source,
                "format": report.as_dict(),
            }
        )
    return {
        "origin": "Price lists downloaded by hand from the chains' own websites, because "
        "data.gov.rs refused the network they were fetched from. A sample of chains and "
        "stores, not the national dataset.",
        "directory": _display(root, project_root),
        "registered_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "files": entries,
    }
