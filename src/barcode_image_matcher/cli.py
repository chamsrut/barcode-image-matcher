"""Command line: ``bim <stage>``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import httpx
import typer

from barcode_image_matcher.config import USER_AGENT, load_settings

if TYPE_CHECKING:
    from barcode_image_matcher.retrieval import Plan

# No local variables in tracebacks: they could show the API key.
app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_show_locals=False,
    help="barcode-image-matcher stages",
)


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
def sample() -> None:
    """Draw the evaluation sample (fixed seed): reports/sample.csv and reports/sample.json."""
    from barcode_image_matcher import sampling

    settings = load_settings()
    try:
        result = sampling.run(settings)
    except FileNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    frame, pools, drawn = result.meta["frame"], result.meta["pools"], result.meta["sample"]
    typer.echo(
        f"Frame: {frame['in_scope']:,} in-scope products of {frame['searchable']:,} searchable"
    )
    groups = (("in scope", frame["by_category"]), ("left out", frame["excluded_by_category"]))
    for name, counts in groups:
        typer.echo(f"  {name}: " + ", ".join(f"{c} {n:,}" for c, n in counts.items()))
    typer.echo(f"  left out, category unknown: {frame['unknown_category']:,}")
    typer.echo(
        f"Hard-case pools: {pools['size_variant_products']:,} size variants in "
        f"{pools['size_variant_groups']:,} brand + name groups, {pools['multipacks']:,} multipacks"
    )
    strata = ", ".join(f"{s} {n}" for s, n in drawn["by_stratum"].items())
    typer.echo(
        f"Sample: {drawn['total']} products ({strata}); "
        f"{drawn['hard_cases_any_stratum']} are size variants or multipacks"
    )
    typer.echo(f"Seed {result.meta['seed']}. Wrote reports/sample.csv and reports/sample.json")


@app.command()
def retrieve(
    sample: Annotated[Path, typer.Option(help="Sample CSV written by `bim sample`.")],
    limit: Annotated[
        int | None, typer.Option(min=1, help="Search at most N unfinished products.")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option(help="Print the planned Serper calls and cost; no network.")
    ] = False,
    redo: Annotated[
        bool, typer.Option(help="Search finished products again (cached answers are free).")
    ] = False,
) -> None:
    """Collect image candidates: Open Food Facts, then Serper by barcode, then by name."""
    from barcode_image_matcher import retrieval

    settings = load_settings()
    if not sample.is_file():
        typer.echo(f"{sample} not found; run `bim sample`.", err=True)
        raise typer.Exit(1)
    if dry_run:
        _print_plan(retrieval.plan_run(settings, sample, limit=limit, redo=redo), sample)
        return
    result = retrieval.run(settings, sample, limit=limit, redo=redo, echo=typer.echo)
    typer.echo(
        f"Searched {result.finished + result.failed} of {result.todo} products "
        f"({result.finished} finished, {result.failed} failed). This run: "
        f"{result.serper_calls} Serper calls (cap {settings.serper_max_calls}), "
        f"{result.off_requests} Open Food Facts requests, {result.cache_hits} cache hits. "
        "Wrote reports/retrieval.json"
    )
    if result.stop_reason:
        typer.echo(
            f"Stopped at product {result.stopped_at_index} of {result.todo} "
            f"({result.stopped_at_code}): {result.stop_reason}. Finished products are saved; "
            "rerun to continue (cached answers are free)."
        )
        if result.stop_kind == "error":
            raise typer.Exit(1)


@app.command()
def score(
    sample: Annotated[Path, typer.Option(help="Sample CSV written by `bim sample`.")],
    limit: Annotated[
        int | None,
        typer.Option(
            min=1,
            help="Score only the first N products; results.csv and score_log.jsonl then hold "
            "only those, and reports/summary.json is left as it was.",
        ),
    ] = None,
) -> None:
    """Score the cached candidates, download the best images, decide matched/uncertain/unmatched."""
    from barcode_image_matcher import matching

    settings = load_settings()
    if not sample.is_file():
        typer.echo(f"{sample} not found; run `bim sample`.", err=True)
        raise typer.Exit(1)
    if not settings.paths.cache_db.is_file():
        typer.echo("data/cache.sqlite not found; run `bim retrieve` first.", err=True)
        raise typer.Exit(1)
    typer.echo(
        "No Serper or Open Food Facts calls: candidates come from the cache; "
        "only the images of the best candidates are downloaded."
    )
    result = matching.run(settings, sample, limit=limit, echo=typer.echo)
    typer.echo(f"Scored {result.products} products:")
    for decision, count in result.decisions.items():
        top = ", ".join(f"{r} {n}" for r, n in result.primary_reasons[decision].most_common(5))
        typer.echo(f"  {decision:<9} {count:>4}  ({top})")
    typer.echo(f"Images: {result.images_saved} saved, {result.images_failed} products without one.")
    written = ["data/out/results.csv", "data/out/score_log.jsonl"]
    if result.wrote_summary:
        written.append("reports/summary.json")
    typer.echo("Wrote " + ", ".join(written))


@app.command()
def label(
    results: Annotated[
        Path | None,
        typer.Option(help="results.csv from `bim score` (default data/out/results.csv)."),
    ] = None,
    out: Annotated[
        Path | None, typer.Option(help="Page to write (default data/out/label.html).")
    ] = None,
) -> None:
    """Write the HTML page for labelling matched and uncertain products by hand (no network)."""
    from barcode_image_matcher import labeling

    settings = load_settings()
    try:
        page = labeling.run(settings, results, out)
    except FileNotFoundError as exc:
        typer.echo(f"{exc.filename} not found; run `bim score` first.", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"{page.items} products on the page, {page.left_out} left out (no image file).")
    typer.echo(f"Wrote {page.path}")


def _print_plan(plan: Plan, sample: Path) -> None:
    typer.echo("Dry run: reads the cache only, no network requests.")
    typer.echo(f"{sample}: {plan.products} products, {plan.done} finished, {plan.todo} to search.")
    typer.echo(f"Open Food Facts (free): {plan.off_requests} requests not in the cache yet.")
    typer.echo(
        f"Serper, worst case (no early stop): {plan.serper_calls} calls = "
        f"{plan.serper_barcode_calls} by barcode + {plan.serper_text_calls} by brand + name + "
        f"size. {plan.serper_cached} answers come from the cache, which already ends the search "
        f"for {plan.settled_by_cache} products; every clear match found during the run saves calls."
    )
    typer.echo(
        f"Estimated cost: {plan.serper_calls} calls x {plan.price_per_1k:.2f} per 1,000 calls "
        f"(SERPER_PRICE_PER_1K) = {plan.cost:.2f}"
    )
    if plan.fits_under_cap == plan.todo:
        typer.echo(f"Cap SERPER_MAX_CALLS = {plan.max_calls}: the worst case fits.")
    else:
        typer.echo(
            f"Cap SERPER_MAX_CALLS = {plan.max_calls}: in the worst case the run stops after "
            f"{plan.fits_under_cap} of {plan.todo} products."
        )
    if plan.examples:
        typer.echo("Text queries of the first products (sent only without an earlier clear match):")
        for code, query in plan.examples:
            typer.echo(f"  {code}  {query}")


@app.command()
def metrics(
    labels: Annotated[
        Path | None,
        typer.Option(help="Labels exported by the label page (default data/out/labels.csv)."),
    ] = None,
) -> None:
    """Precision, coverage and cost from the hand labels: reports/metrics.json."""
    from barcode_image_matcher import metrics as metrics_module

    settings = load_settings()
    root = settings.paths.root
    labels = labels or settings.paths.out / "labels.csv"
    if not labels.is_file():
        typer.echo(
            f"{metrics_module.relative(labels, root)} not found: label with 'bim label' and "
            "export the labels first.",
            err=True,
        )
        raise typer.Exit(1)
    try:
        m = metrics_module.run(settings, labels)
    except (ValueError, FileNotFoundError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    _print_metrics(m)
    written = metrics_module.relative(settings.paths.reports / "metrics.json", root)
    typer.echo(f"Wrote {written}")


def _fmt_rate(r: dict) -> str:
    if r["n"] == 0:
        return "n/a (n=0)"
    low, high = r["ci95"]
    return f"{r['correct']}/{r['n']} = {r['rate']:.1%} (95% CI {low:.1%} to {high:.1%})"


def _fmt_precision(r: dict) -> str:
    return "precision n/a" if r["n"] == 0 else f"precision {r['rate']:.1%} of {r['n']} labelled"


def _print_metrics(m: dict) -> None:
    p, c, cost, lab = m["precision"], m["coverage"], m["cost"], m["labels"]
    typer.echo(f"Precision on matched: {_fmt_rate(p['matched'])}")
    for name, r in {**p["by_evidence"], **p["by_stratum"]}.items():
        typer.echo(f"  {name}: {_fmt_rate(r)}")
    typer.echo(f"Uncertain that were correct: {_fmt_rate(m['uncertain']['correct'])}")
    typer.echo(
        "Coverage: " + ", ".join(f"{k} {v['matched']}/{v['searchable']}" for k, v in c.items())
    )
    typer.echo(
        "Matched by minimum score: "
        + ", ".join(
            f"{t['min_score']:g}+ {t['matched']} ({_fmt_precision(t['precision'])})"
            for t in m["score_thresholds"]
        )
    )
    typer.echo(
        f"Serper calls per matched: {cost['calls_per_matched']}; "
        f"cost per 1,000 products: {cost['cost_per_1000_products']} "
        f"at {cost['price_per_1k_calls']:.2f} per 1,000 calls"
    )
    if lab["stale"]:
        typer.echo(
            f"Warning: {lab['stale']} labels are stale (the image changed) and were not used.",
            err=True,
        )
    if lab["unlabelled"]:
        typer.echo(f"Warning: {lab['unlabelled']} products to label have no label yet.", err=True)
    if m["evaluated_version"] is None:
        typer.echo("Warning: reports/evaluated_version.json is missing.", err=True)


@app.command()
def report() -> None:
    """Rewrite the generated README blocks from reports/*.json."""
    from barcode_image_matcher import report as report_module

    paths = load_settings().paths
    changed = report_module.run(paths.readme, paths.reports)
    typer.echo("README.md updated." if changed else "README.md already up to date.")


if __name__ == "__main__":
    app()
