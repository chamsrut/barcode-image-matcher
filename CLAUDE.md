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
7. **Git.** Small commits with clear messages after each working step. Don't push, don't rewrite history, don't delete files I created without asking.
8. **Public repo.** No personal data and nothing about clients or job applications in code, docs or commit messages.
9. **Labels are mine.** Never create, guess or edit evaluation labels.

## Environment

- WSL2 (Ubuntu), conda env `bim`. `which python` should point into `envs/bim`; if it doesn't, prefix commands with `conda run -n bim`.
- Install: `pip install -e ".[dev]"`. CLI entry point: `bim` (typer app in `cli.py`).

## Data source: retailer price lists on data.gov.rs

From the rulebook (Pravilnik o uslovima, sadržaju i načinu objavljivanja cenovnika, Sl. glasnik RS 76/2026). **Verify each point against the real files and correct this section where reality differs.**

- The portal runs uData. API base `https://data.gov.rs/api/1/` (`/datasets/?q=...`, `/organizations/`). Docs: https://data.gov.rs/rs/apidoc
- One dataset per retailer, holding one CSV with a fixed, undated name like `cene_proizvoda_<retailer>.csv`.
- UTF-8; delimiter probably `;` (detect it); decimal point `.`; dates `DD-MM-YYYY`; empty values are blank.
- Columns in order: `KATEGORIJA`, `NAZIV KATEGORIJE`, `Naziv proizvoda`, `Robna marka`, `Barkod proizvoda`, `Jedinica mere`, `Naziv trgovca - formata`, `Datum cenovnika`, `Redovna cena`, `Cena po jedinici mere`, `Snižena cena`, `Datum početka sniženja`, `Datum kraja sniženja`, `Stopa PDV`, `VRSTA_CENOVNIKA`.
- `VRSTA_CENOVNIKA`: keep `VAŽEĆI_CENOVNIK` rows (current list); `MESEČNI_PRESEK` rows are month-start snapshots.
- `Barkod proizvoda` should be 13-digit text. The rulebook doesn't say what happens for products without a barcode.
- There is no pack-size column. `Jedinica mere` is one of kg, g, l, ml, kom, pak; the size is in the product name.
- Chains with outlet-specific prices publish each outlet's list; `Naziv trgovca - formata` names the outlet or format. Expect the same barcode many times.
- 25 product categories, including fresh produce and meat, so expect many in-store codes.
- Expect deviations: header variants, stray whitespace, Cyrillic names, barcodes as numbers or in scientific notation, missing barcodes. Count and log every deviation; never drop rows silently.

## Domain rules

- **GTIN (`gtin.py`).** Read barcodes as strings.
  - `normalize_gtin(raw)`: digits only; 13 digits kept; 12 left-padded to 13; 11 left-padded to 13 (UPC-A that lost its leading zero, seen at Maxi); 14 with a leading 0 cut to 13; 13 digits starting `00000` cut to the 8-digit EAN-8 (Lidl pads EAN-8 that way, Maxi doesn't); 8 kept; a leading `'` and a trailing `.0` stripped; all zeros (placeholder), scientific notation or anything else gives `None`.
  - `is_valid_gtin(code)`: GS1 check digit; all zeros is never valid.
  - `classify_gtin(code)`: `invalid` | `in_store` (13 digits starting with 2, 02 or 04: variable-measure or in-store codes that no web search will find, so skip them without spending credits; decided by prefix before the check digit, because variable-measure templates have zeroed weight digits) | `serbian` (prefix 860) | `other`.
- **Pack size (`sizes.py`).** `parse_size(name, unit_hint=None) -> PackSize | None`, where `PackSize(count, amount, unit)` has unit `g`, `ml` or `pcs` and `total = count * amount`. Handle `400G`, `400 gr`, `0,2kg`, `1,5KG`, `1L`, `0.5l`, `2x100g`, `6x0,5L`, `4 X 0,2 L`, `10 KOM` and Cyrillic units. Ignore percentages (`2,8%MM`) and numbers inside brand names (`7DAYS`). Products sold by weight with no size in the name give `None`.
- **Cross-check.** `Redovna cena / Cena po jedinici mere` usually gives the pack size in the reference unit (often per kg or l; verify). Record whether it agrees with the parsed size; trust neither blindly.
- **Unique product** = normalized GTIN. Keep every name and brand variant seen across retailers; they help queries and scoring.

## Pipeline stages (`bim <stage>`)

1. `fetch`: find the price-list datasets through the API and download them to `data/raw/`, skipping unchanged files. Record source URLs in `reports/sources.json`.
2. `profile`: load current rows, normalize, dedupe, classify, parse sizes, write `data/interim/products.parquet`. Write counts to `reports/profile.json`: rows, retailers, unique GTINs, invalid, in-store, 860 vs other, size-parse rate, price cross-check agreement, estimated Serper calls and cost for a full run.
3. `retrieve`: per product, Open Food Facts by barcode (free), then Serper images by barcode, then Serper images by brand + name + size (`gl=rs`). Stop early on a clear match. asyncio with a semaphore (`HTTP_CONCURRENCY`), tenacity retries with backoff on 429, 5xx and timeouts, resumable through a status table.
4. `score`: score candidates on metadata first (size in title vs record, brand and name tokens, barcode in title or link, source domain, image dimensions). Download the top 2 candidates, verify them, convert to `data/images/{gtin}.webp`. Decision and reason code go to `data/out/results.csv`; counts go to `reports/summary.json`.
5. `label`: a static HTML page for labelling the evaluation sample. I do the labelling.
6. `metrics`: precision on matched (95% Wilson interval, with n), coverage, uncertain share, Serper calls per match, cost per 1,000 products (`SERPER_PRICE_PER_1K`, default 1.00), and precision/coverage at several score thresholds. Write `reports/metrics.json`.
7. `report`: rewrite the README blocks between `<!-- PROFILE:START -->` / `<!-- PROFILE:END -->` and `<!-- RESULTS:START -->` / `<!-- RESULTS:END -->` from `reports/*.json`.

## External APIs

Confirm field names against a real cached response before relying on them.

- Serper images: `POST https://google.serper.dev/images`, header `X-API-KEY`, JSON body `{"q": ..., "gl": "rs"}`. Results should include `title`, `imageUrl`, `imageWidth`, `imageHeight`, `source` or `domain`, and `link`.
- Open Food Facts: `GET https://world.openfoodfacts.org/api/v2/product/{gtin}.json`, sending `OFF_USER_AGENT` as the User-Agent. Respect their rate limits. Their images are CC BY-SA, so keep attribution in the metadata.
- Image downloads: timeouts, a size cap, a content-type check, redirects, a polite User-Agent. Download only what scoring needs.

## Layout

```
src/barcode_image_matcher/
  cli.py  config.py  cache.py  gtin.py  sizes.py  scoring.py  images.py
  labeling.py  metrics.py  report.py
  sources/  datagov.py  off.py  serper.py
tests/
reports/   committed: small aggregated JSON/CSV only
data/      ignored: raw/  interim/  out/  images/  cache.sqlite
```
