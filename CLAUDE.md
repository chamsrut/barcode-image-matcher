# CLAUDE.md

Guidance for Claude Code in this repository.

## Project

`barcode-image-matcher` finds one correct product image per retail barcode (GTIN) and proves how often it is right. Input: the price lists Serbian retail chains must publish on the national open data portal (data.gov.rs). Output: one WebP image per matched barcode, structured metadata, and logs that put every product in **matched / uncertain / unmatched** with a reason code. Goal: precision on accepted matches of at least 97%, at low paid-API cost, measured on a hand-labelled sample.

This is a public portfolio repo. Honest, measured numbers matter more than features.

## Ground rules (non-negotiable)

1. **Secrets.** Read keys from the environment (`.env` via python-dotenv). Never hardcode, print, log or open `.env`.
2. **Protect paid calls.** Serper's free tier is 2,500 calls in total.
   - Cache every external HTTP response (Serper, Open Food Facts, data.gov.rs) in SQLite, keyed by provider + normalized request. A cache hit never touches the network.
   - `SERPER_MAX_CALLS` is a hard per-run ceiling, enforced in one place. When it is reached, the stage stops cleanly and says where.
   - Every stage that can spend credits supports `--dry-run` (print planned calls and estimated cost, make no paid calls) and `--limit N`.
   - While developing, use `--limit` of 10 or less, cached responses or mocked HTTP. Ask me before any run that could make more than 50 Serper calls.
3. **No invented numbers.** Every figure in README.md comes from a JSON file in `reports/` written by a real run and inserted by `bim report`. If something isn't measured yet, say "not measured yet".
4. **Never commit** `.env`, anything under `data/`, images, caches or raw API responses. Run `git status` before every commit.
5. **Keep it small.** Python 3.12 with httpx, tenacity, pillow, polars, rapidfuzz, typer, python-dotenv. No database server, Docker, web framework or ML model unless I ask. Ask before adding a dependency.
6. **Tests.** pytest. Write or extend tests before changing parsing or scoring logic. Never weaken or delete an existing test case to make it pass; tell me instead. Before each commit run `python -m pytest` and `ruff check . && ruff format --check .`.
7. **Git.** After each step: tests and ruff pass, a review subagent that hasn't seen the work checks the changes against the Review checklist, you fix what it finds, commit, then push to origin main. Never force-push or rewrite history. Don't delete files I created without asking.
8. **Public repo.** No personal data and nothing about clients or job applications in code, docs or commit messages.
9. **Labels are mine.** Never create, guess or edit evaluation labels.

## Review checklist

- No `.env`, data, images, caches or raw API responses tracked (`git ls-files`) or ever committed (`git log --all -- .env`).
- No secrets, absolute local paths or usernames in committed files, including `reports/*.json`.
- Every number in README.md matches `reports/*.json`.
- README status, coverage and caveats are accurate, and nothing unbuilt is presented as done.
- The mermaid diagram and "Run it" commands match the code.
- The repo works from a clean clone: clone to a temp dir and run the tests there with `PYTHONPATH=src` (don't pip install it).
- The code is readable, with no dead code.
- Nothing about clients or job applications.

## Environment

- WSL2 (Ubuntu), conda env `bim`. `which python` should point into `envs/bim`; if it doesn't, prefix commands with `conda run -n bim`.
- Install: `pip install -e ".[dev]"`. CLI entry point: `bim` (typer app in `cli.py`).

## Data sources

**data.gov.rs is not reachable from the author's network.** Every request (API, home page, also in a browser) gets `403 Forbidden` from the portal's front end (checked December 2026). Don't try to get around it. The pipeline therefore runs on price lists downloaded by hand from the chains' own websites, which the law also requires them to publish in machine-readable form. They live in `data/manual/<chain>/` and are registered with `bim fetch --from-dir data/manual`. This is a sample of chains and stores, never the national dataset; say so wherever numbers are shown.

`pricelists.read_price_list` detects each file's encoding, delimiter, header and value formats and maps them to the standard columns below. `fetch --from-dir` logs every difference to the terminal and to `reports/sources.json` (chain, stores, price-list dates, sha256, source page, format log). Rows that can't be used are kept with a reason code; never drop rows silently.

### Standard layout (rulebook, unverified)

From the rulebook (Pravilnik o uslovima, sadržaju i načinu objavljivanja cenovnika, Sl. glasnik RS 76/2026). None of this could be checked against portal files.

- The portal runs uData. API base `https://data.gov.rs/api/1/` (`/datasets/?q=...`). One dataset per retailer, one CSV with a fixed, undated name like `cene_proizvoda_<retailer>.csv`, covering all outlets; month-start snapshots stay in the file next to the current list.
- Columns: `KATEGORIJA`, `NAZIV KATEGORIJE`, `Naziv proizvoda`, `Robna marka`, `Barkod proizvoda`, `Jedinica mere`, `Naziv trgovca - formata`, `Datum cenovnika`, `Redovna cena`, `Cena po jedinici mere`, `Snižena cena`, `Datum početka sniženja`, `Datum kraja sniženja`, `Stopa PDV`, `VRSTA_CENOVNIKA` (`VAŽEĆI_CENOVNIK` = current list, kept; `MESEČNI_PRESEK` = month-start snapshot).

### Lidl (`data/manual/lidl/`, from https://www.lidl.rs, link "Lidl cenovnik")

Verified on the file with price-list date 11-12-2026.

- One file for all stores: `Lidl_cenovnik_proizvoda_po_prodavnicama.csv`, no date in the name.
- Encoding: Windows-1250, but a few lines are UTF-8 (names with `μ`, `ć`, `č`, one with a combining accent). Decode line by line (UTF-8 if valid, else Windows-1250) and NFC-normalize. No BOM, LF, `;`, standard CSV quoting with doubled quotes.
- 12 columns: `Broj prodavnice` (store number, not in the standard), then the standard names for product, brand, barcode, unit, date, prices, sale dates and VAT. Missing: `KATEGORIJA`, `NAZIV KATEGORIJE`, `Naziv trgovca - formata`, `VRSTA_CENOVNIKA` (all rows are treated as the current list).
- Each store's block starts with a banner row whose first field is `====== FILIJALA: 101  Zrenjanin - <street> , <address> , <city> ======`, followed by filler rows `;;;';;;;;;;;`. Store names come from the banners.
- Barcodes: always 13 digits with a leading apostrophe (`'4056489508649`). EAN-8 codes are zero-padded (`'0000054491472`); `'0000000000000` is a placeholder; variable-measure codes appear as templates with zeroed weight digits.
- Prices with decimal comma (`549,99`); dates `DD-MM-YYYY`; VAT `10` or `20`.
- `Jedinica mere`: `kg`, `g`, `l`, `ml`, `kom.`, `m`, `br.pranja`, `listić`. The unit price is per kg or l for most rows, but some `g` rows are priced per 100 g (`Airwaves 14g`: 86,99 → 621,36).
- Brand placeholders: `Brend` and `RM NIJE DEFINISANA` (treated as no brand).
- Names carry internal tokens such as `MK30`, `SK2`, `MK14,7` (meaning unknown) and often end with the declared pack size, sometimes after a descriptive one: `Bio Hummus (200g) SK1 200g`, `Ajvar blagi (OM 690g) MK12 720ml` (OM = drained weight). Some names have a leading space.

### Maxi (`data/manual/maxi/`, from https://www.maxi.rs/cenovnici)

Verified on three Mega Maxi hypermarkets, files dated 20261212.

- One file per store, named `MEGA_MAXI_<nn>_<address>_<city>_<YYYYMMDD>.csv`; the Niš file has no store number. The name is the only source of store and price-list date.
- UTF-8 with BOM, LF, `;`, no quoting.
- 10 upper-case columns without diacritics: `NAZIV PROIZVODA`, `ROBNA MARKA`, `BARKOD PROIZVODA`, `JEDINICA MERE`, `PRODAJNA CENA` (= `Redovna cena`), `CENA PO JEDINICI MERE`, `SNIZENA CENA`, `DATUM POCETKA PROMOCIJE` / `DATUM KRAJA PROMOCIJE` (= sale start/end), `VRSTA CENOVNIKA` (space, not underscore; only `VAŽEĆI_CENOVNIK`). Missing: `KATEGORIJA`, `NAZIV KATEGORIJE`, `Naziv trgovca - formata`, `Datum cenovnika`, `Stopa PDV`.
- `JEDINICA MERE` holds the **pack quantity in the reference unit**, not a unit: `.6` (no leading zero) means 0.6 kg. The unit is the unit-price suffix: `1333.32 rsd/kg` (`kg`, `lit`, `kom`, `rln`). So Maxi does carry a pack-size column.
- Prices with decimal point and a ` rsd` suffix; a handful of rows have no price (` rsd`). Promotion dates `DD-MON-YY` with English month abbreviations (`28-OCT-26`).
- Barcodes are plain digits of mixed length: 13; 12 (UPC-A); 11 (UPC-A that lost its leading zero); 8 (EAN-8); 7 (store-internal, prefixes 23, 27, 28); 14 (GTIN-14 with indicator 9 = variable measure, 1 or 8 = case or other packaging level, or a leading 0). No duplicate barcodes within a file.
- Brand is empty on about a fifth of the rows; `Maxi` is the private label.

### Common to both

- No category columns, so no category filter is possible.
- No Cyrillic in names or headers (the reader still handles it).
- No scientific-notation barcodes and no barcodes stored as floats.

## Domain rules

- **GTIN (`gtin.py`).** Read barcodes as strings.
  - `normalize_gtin(raw)`: digits only; 13 digits kept; 12 left-padded to 13; 11 left-padded to 13 (UPC-A that lost its leading zero, seen at Maxi); 14 with a leading 0 cut to 13; 13 digits starting `00000` cut to the 8-digit EAN-8 (Lidl pads EAN-8 that way, Maxi doesn't); 8 kept; a leading `'` and a trailing `.0` stripped; all zeros (placeholder), scientific notation or anything else gives `None`.
  - `is_valid_gtin(code)`: GS1 check digit; all zeros is never valid.
  - `classify_gtin(code)`: `invalid` | `in_store` (13 digits starting with 2, 02 or 04: variable-measure or in-store codes that no web search will find, so skip them without spending credits; decided by prefix before the check digit, because variable-measure templates have zeroed weight digits) | `serbian` (prefix 860) | `other`.
- **Pack size (`sizes.py`).** `parse_size(name, unit_hint=None) -> PackSize | None`, where `PackSize(count, amount, unit)` has unit `g`, `ml` or `pcs` and `total = count * amount`. Handle `400G`, `400 gr`, `0,2kg`, `1,5KG`, `1L`, `0.5l`, `2x100g`, `6x0,5L`, `4 X 0,2 L`, `10 KOM` and Cyrillic units. Ignore percentages (`2,8%MM`) and numbers inside brand names (`7DAYS`). Products sold by weight with no size in the name give `None`.
- **Cross-check.** `Redovna cena / Cena po jedinici mere` usually gives the pack size in the reference unit (often per kg or l; verify). Record whether it agrees with the parsed size; trust neither blindly.
- **Unique product** = normalized GTIN. Keep every name and brand variant seen across retailers; they help queries and scoring.

## Pipeline stages (`bim <stage>`)

1. `fetch`: find the price-list datasets through the API and download them to `data/raw/`, skipping unchanged files. Record source URLs in `reports/sources.json`. `fetch --from-dir data/manual` registers hand-downloaded chain files instead (see Data sources); both write their own section of `sources.json`.
2. `profile`: load current rows, normalize, dedupe, classify, parse sizes, write `data/interim/products.parquet`. Write counts to `reports/profile.json`: rows, retailers, unique GTINs, invalid, in-store, 860 vs other, size-parse rate, price cross-check agreement, estimated Serper calls and cost for a full run. `bim sample` then draws the evaluation sample from it with a fixed seed: `reports/sample.csv` and `reports/sample.json`.
3. `retrieve`: per product of the sample given with `--sample`, Open Food Facts by barcode (free), then Serper images by barcode, then Serper images by brand + name + size (`gl=rs`). Stop early on a clear match. asyncio with a semaphore (`HTTP_CONCURRENCY`), tenacity retries with backoff on 429, 5xx and timeouts, resumable through a status table.
4. `score`: score candidates on metadata first (size in title vs record, brand and name tokens, barcode in title or link, source domain, image dimensions). Download the top 2 candidates (the second only when the first image fails), verify them, convert to `data/images/{gtin}.webp` (uncertain products' images to `data/images/uncertain/`, kept for labelling). Decision and reason code go to `data/out/results.csv`, every candidate's score and reasons to `data/out/score_log.jsonl`; counts go to `reports/summary.json`. Thresholds and weights live in `config.py` (`ScoringConfig`, `ImageConfig`).
5. `label`: a static HTML page for labelling the evaluation sample. I do the labelling.
6. `metrics`: precision on matched (95% Wilson interval, with n), coverage, uncertain share, Serper calls per match, cost per 1,000 products (`SERPER_PRICE_PER_1K`, default 1.00), and precision/coverage at several score thresholds. Write `reports/metrics.json`.
7. `report`: rewrite the README blocks between `<!-- PROFILE:START -->` / `<!-- PROFILE:END -->` and `<!-- RESULTS:START -->` / `<!-- RESULTS:END -->` from `reports/*.json`.

## External APIs

Confirm field names against a real cached response before relying on them.

- Serper images: `POST https://google.serper.dev/images`, header `X-API-KEY`, JSON body `{"q": ..., "gl": "rs"}`. Results should include `title`, `imageUrl`, `imageWidth`, `imageHeight`, `source` or `domain`, and `link`.
- Open Food Facts: `GET https://world.openfoodfacts.org/api/v2/product/{gtin}.json`, sending `OFF_USER_AGENT` as the User-Agent. Respect their rate limits. Their images are CC BY-SA, so keep attribution in the metadata.
- Image downloads: timeouts, a size cap, a content-type check, redirects, a polite User-Agent. Download only what scoring needs.

## Layout

Modules marked `*` are planned and don't exist yet.

```
src/barcode_image_matcher/
  cli.py  config.py (settings, scoring and image thresholds)  cache.py  gtin.py  sizes.py
  pricelists.py (read any price-list layout)  profiling.py (bim profile)
  categories.py  sampling.py (bim sample)  retrieval.py (bim retrieve)
  scoring.py (candidate rules)  variants.py (variant words)  images.py (download, WebP)
  matching.py (bim score)  labeling.py (bim label)  metrics.py (bim metrics)  report.py
  sources/  datagov.py  manual.py (--from-dir)  off.py  serper.py
tests/
reports/   committed: small aggregated JSON/CSV, plus the evaluation sample (sample.csv)
data/      ignored: manual/  raw/  interim/  out/  images/  cache.sqlite
```
