"""Command line: ``bim <stage>``."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import httpx
import typer

from barcode_image_matcher.config import USER_AGENT, load_settings

app = typer.Typer(no_args_is_help=True, add_completion=False, help="barcode-image-matcher stages")


@app.callback()
def main() -> None:
    """Find one correct product image per retail barcode, and measure how often it is right."""


def _human_size(n: int | None) -> str:
    if n is None:
        return "?"
    if n < 1024:
        return f"{n} B"
    size = n / 1024
    for unit in ("KB", "MB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _print_table(rows: list[dict[str, str]], columns: list[str]) -> None:
    widths = {c: max([len(c), *(len(r.get(c, "")) for r in rows)]) for c in columns}
    typer.echo("  ".join(c.ljust(widths[c]) for c in columns))
    typer.echo("  ".join("-" * widths[c] for c in columns))
    for r in rows:
        typer.echo("  ".join(r.get(c, "").ljust(widths[c]) for c in columns))


@app.command()
def fetch(
    from_dir: Annotated[
        Path | None,
        typer.Option(help="Register price lists downloaded by hand: one subfolder per chain."),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option(help="List the files only; download nothing, write no sources.json.")
    ] = False,
    limit: Annotated[int | None, typer.Option(help="Handle at most N files.")] = None,
    refresh: Annotated[bool, typer.Option(help="Ignore the cached portal listing.")] = False,
) -> None:
    """Find retailer price lists and download them (data.gov.rs API, or a local folder)."""
    settings = load_settings()
    if from_dir is not None:
        _fetch_from_dir(from_dir, settings, dry_run=dry_run, limit=limit)
    else:
        _fetch_from_portal(settings, dry_run=dry_run, limit=limit, refresh=refresh)


def _fetch_from_portal(settings, dry_run: bool, limit: int | None, refresh: bool) -> None:
    from datetime import timedelta

    from barcode_image_matcher.cache import CachedClient, HttpCache
    from barcode_image_matcher.sources import datagov, write_sources

    paths = settings.paths
    headers = {"User-Agent": USER_AGENT}
    with (
        HttpCache(paths.cache_db) as cache,
        httpx.Client(
            headers=headers, timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=True
        ) as client,
    ):
        api = CachedClient(datagov.PROVIDER, client, cache)
        max_age = timedelta(0) if refresh else datagov.LISTING_MAX_AGE
        try:
            resources = datagov.discover(api, max_age=max_age)
        except datagov.PortalRefused as exc:
            typer.echo(
                f"{exc}\nThe portal refused this network. Download the files by hand and "
                "run `bim fetch --from-dir data/manual` instead.",
                err=True,
            )
            raise typer.Exit(2) from exc
        if limit is not None:
            resources = resources[:limit]
        _print_table(
            [
                {
                    "retailer": r.retailer,
                    "dataset page": r.dataset_page,
                    "resource URL": r.resource_url,
                    "size": _human_size(r.filesize),
                    "last modified": (r.last_modified or "?")[:19],
                }
                for r in resources
            ],
            ["retailer", "dataset page", "resource URL", "size", "last modified"],
        )
        total = sum(r.filesize or 0 for r in resources)
        typer.echo(f"\n{len(resources)} price lists, {_human_size(total)} in total.")
        if dry_run:
            typer.echo("Dry run: nothing downloaded.")
            return
        statuses = {}
        for r in resources:
            try:
                statuses[r.resource_url] = datagov.download(client, cache, r, paths.raw)
            except datagov.PortalRefused as exc:
                statuses[r.resource_url] = f"refused ({exc})"
            typer.echo(f"{statuses[r.resource_url]:>10}  {r.filename}")
        entries = []
        for r in resources:
            entry = r.as_dict()
            entry["local_file"] = (paths.raw / r.filename).relative_to(paths.root).as_posix()
            entry["status"] = statuses[r.resource_url]
            done = cache.get_download(r.resource_url)
            entry["sha256"] = done["sha256"] if done else None
            entries.append(entry)
        write_sources(paths.sources_json, "datagov", {"api": datagov.API_BASE, "files": entries})
        typer.echo(f"Sources written to {paths.sources_json.relative_to(paths.root)}")


def _fetch_from_dir(root: Path, settings, dry_run: bool, limit: int | None) -> None:
    from barcode_image_matcher.sources import manual, write_sources

    paths = settings.paths
    if not root.is_dir():
        typer.echo(f"{root} is not a directory.", err=True)
        raise typer.Exit(2)
    if not root.resolve().is_relative_to(paths.root):
        # sources.json stores paths relative to the project, so the files must live inside it.
        typer.echo(f"{root} is outside the project; put the files under data/.", err=True)
        raise typer.Exit(2)
    files = manual.register(root, paths.root, limit=limit)
    if not files:
        typer.echo(f"No CSV files in subfolders of {root}.", err=True)
        raise typer.Exit(1)
    _print_table(
        [
            {
                "chain": f.chain,
                "file": f.path.name,
                "size": _human_size(f.parsed.report.size_bytes),
                "stores": str(len(f.parsed.report.stores)),
                "price-list date": ", ".join(sorted(f.parsed.report.list_dates)) or "?",
                "rows": str(f.parsed.rows.height),
                "source page": (
                    manual.KNOWN_CHAINS.get(f.chain) or manual.ChainInfo("", "?", "")
                ).source_page,
            }
            for f in files
        ],
        ["chain", "file", "size", "stores", "price-list date", "rows", "source page"],
    )
    for f in files:
        report = f.parsed.report
        typer.echo(f"\n== {f.display_path}")
        typer.echo(
            f"   encoding {report.encoding}{' (BOM)' if report.bom else ''}, "
            f"delimiter {report.delimiter!r}, line endings {report.line_endings}"
        )
        if report.missing_columns:
            typer.echo(f"   missing standard columns: {', '.join(report.missing_columns)}")
        if report.extra_columns:
            typer.echo(f"   extra columns: {', '.join(report.extra_columns)}")
        for note in report.notes:
            typer.echo(f"   - {note}")
        for kind, formats in sorted(report.value_formats.items()):
            shown = ", ".join(f"{label}: {n}" for label, n in formats.most_common())
            typer.echo(f"   {kind}: {shown}")
        counts = ", ".join(f"{k}: {v}" for k, v in sorted(report.counts.items()))
        typer.echo(f"   counts: {counts}")
        if not f.parsed.rejected.is_empty():
            typer.echo(f"   rejected rows: {f.parsed.rejected.height}")
    if dry_run or limit is not None:
        typer.echo("\nDry run or --limit: reports/sources.json left unchanged.")
        return
    write_sources(paths.sources_json, "manual", manual.sources_section(root, paths.root, files))
    typer.echo(f"\nSources written to {paths.sources_json.relative_to(paths.root)}")


@app.command()
def profile() -> None:
    """Normalize, dedupe, classify and size-parse the registered price lists (no paid calls)."""
    from barcode_image_matcher import profiling

    settings = load_settings()
    try:
        result = profiling.run(settings)
    except FileNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    p = result.profile
    rows, products, sizes, xcheck = p["rows"], p["products"], p["sizes"], p["price_cross_check"]
    est = p["serper_estimate"]
    for c in p["coverage"]:
        typer.echo(
            f"{c['chain_name']}: {c['stores']} stores, "
            f"price lists {', '.join(c['price_list_dates'])}, "
            f"{c['current_rows']:,} current rows, {c['unique_codes']:,} distinct barcodes"
        )
    typer.echo(
        f"Rows: {rows['data_rows']:,} data rows, {rows['current_rows']:,} current, "
        f"{rows['current_rows_unusable_barcode']:,} with an unusable barcode"
    )
    typer.echo(f"Products (unique normalized barcodes): {products['unique_codes']:,}")
    for kind, n in products["by_kind"].items():
        typer.echo(f"  {kind:<9} {n:,}")
    typer.echo(f"  in more than one chain: {products['in_more_than_one_chain']:,}")
    typer.echo(
        f"Pack size parsed: {sizes['parsed']:,} of {products['searchable']:,} searchable "
        f"({sizes['parse_rate']:.1%})"
    )
    rate = xcheck["agreement_rate_of_checkable"]
    typer.echo(
        f"Price cross-check: {xcheck['agree']:,} agree, {xcheck['disagree']:,} disagree, "
        f"{xcheck['not_checkable']:,} not checkable"
        + (f" ({rate:.1%} of checkable agree)" if rate is not None else "")
    )
    typer.echo(
        f"Serper upper bound: {est['max_calls']:,} calls, ${est['max_cost_usd']:,.2f} "
        f"at ${est['price_per_1k_usd']:.2f}/1k"
    )
    typer.echo(
        f"Wrote {settings.paths.interim.relative_to(settings.paths.root)}/products.parquet, "
        "rejected_rows.parquet and reports/profile.json"
    )


@app.command()
def report() -> None:
    """Rewrite the generated README blocks from reports/*.json."""
    from barcode_image_matcher import report as report_module

    paths = load_settings().paths
    changed = report_module.run(paths.readme, paths.reports)
    typer.echo("README.md updated." if changed else "README.md already up to date.")


if __name__ == "__main__":
    app()
