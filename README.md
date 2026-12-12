# barcode-image-matcher

Finds one correct product image per retail barcode and measures how often it is right, using the price lists that Serbian retail chains publish as open data.

**Status: work in progress.** This checklist is updated as each stage lands.

- [ ] Dataset download and profiling
- [ ] Image retrieval (cached, resumable, capped paid calls)
- [ ] Candidate scoring and WebP output
- [ ] Hand-labelled evaluation
- [ ] Scaling estimate for the full dataset

## The problem

Retail catalogues carry barcodes, names and prices, but no images. A web image search for "product name + size" returns plenty of pictures, and many of them show the wrong variant: the 750 g jar instead of the 400 g one, a six-pack instead of a single bottle, a watermarked or low-resolution copy. A useful pipeline has to:

- accept an image only when it is confident, and record why it rejected the rest;
- spend as few paid search calls as possible: skip what cannot be found, cache everything, stop early;
- survive interruptions and resume without repeating paid work.

Precision and coverage are reported separately. The target is that accepted images are right at least 97% of the time, not that every product gets an image.

## Pipeline

```mermaid
flowchart TD
    A["Retailer price lists<br/>data.gov.rs CSV files"] --> B["Normalize and validate barcodes<br/>dedupe across chains"]
    B -->|invalid or in-store code| U1["Unmatched: skipped<br/>no paid calls"]
    B --> C["Parse pack size from the name<br/>cross-check price / unit price"]
    C --> D["Open Food Facts by barcode<br/>free"]
    D -->|no clear match| E["Image search by barcode"]
    E -->|no clear match| F["Image search by<br/>brand + name + size"]
    D --> G["Score candidates on metadata<br/>size, brand, source, resolution"]
    E --> G
    F --> G
    G --> H["Download top candidates<br/>validate, convert to WebP"]
    H --> M["Matched"]
    H --> Q["Uncertain"]
    H --> U2["Unmatched"]
```

## Data

The input is the set of retailer price lists published on Serbia's open data portal, [data.gov.rs](https://data.gov.rs), under the rulebook on publishing price lists (*Pravilnik o uslovima, sadržaju i načinu objavljivanja cenovnika*, Sl. glasnik RS 76/2026). Each chain publishes one CSV with a fixed set of columns, including product name, brand, a 13-digit barcode, unit of measure, price and unit price. There is no pack-size column, so the size has to be read from the product name.

<!-- PROFILE:START -->
_Dataset profile: not measured yet._
<!-- PROFILE:END -->

## Results

<!-- RESULTS:START -->
_Evaluation on a hand-labelled sample: not measured yet._
<!-- RESULTS:END -->

## Approach

- **Barcode first.** Codes are normalized and check-digit validated. In-store and variable-weight codes are set aside up front, because no web search will find them.
- **Text before pixels.** The pack size is parsed from the product name and cross-checked against price ÷ unit price. Search results are scored on their metadata (title, source, image dimensions) before anything is downloaded.
- **Cheapest source first.** Open Food Facts by barcode (free), then image search by barcode, then by brand + name + size, stopping at the first clear match.
- **Cache-first and resumable.** Every API response is cached in SQLite, a hard cap limits paid calls per run, and an interrupted run continues where it stopped.
- **Measured, not claimed.** Precision comes from hand labels and is reported with its sample size and a confidence interval.

## Run it

```bash
conda env create -f environment.yml
conda activate bim
pip install -e ".[dev]"
cp .env.example .env    # then add your Serper API key

bim fetch      # download the price lists from data.gov.rs
bim profile    # normalize, dedupe, parse sizes (no paid calls)
```

Commands for the later stages are added here as they land.

## Notes

- API keys are read from `.env`, which is never committed.
- Downloaded images are not redistributed in this repository; examples link to their original sources.
- Price data comes from data.gov.rs. Open Food Facts data is available under the Open Database Licence and its product images under CC BY-SA.
