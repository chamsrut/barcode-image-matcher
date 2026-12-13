"""``bim label``: a self-contained HTML page for labelling the evaluation sample by hand.

Label codes, shared with ``metrics.py``. ``data/out/labels.csv`` (exported from the page) has the
columns ``LABELS_HEADER``: the normalized barcode, one of the codes below or ``SKIP``, and the
sha256 of the WebP image that was shown.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image

if TYPE_CHECKING:
    from barcode_image_matcher.config import Settings

LABELS = {
    "1": "correct",
    "2": "wrong_product",
    "3": "wrong_size_or_variant",
    "4": "bad_image",
}
SKIP = "S"
LABELS_HEADER = ("code", "label", "image_sha256")

# Only products that got an image can be judged; the decision itself is never shown.
LABELLED_DECISIONS = ("matched", "uncertain")

# Shown for an empty field (no brand, no parsed size): an empty value would collapse its row of
# the page and move the values below it up one row.
MISSING = "—"

# Shown on the page, in this order: key, label code, meaning.
LEGEND = (
    ("1", "1", "correct"),
    ("2", "2", "wrong product"),
    ("3", "3", "right product, wrong size or variant"),
    ("4", "4", "bad image (watermark, low quality, collage)"),
    ("S", SKIP, "skip"),
)


@dataclass(frozen=True)
class LabelPage:
    """What ``run`` wrote: the page, how many products are on it, how many were left out."""

    path: Path
    items: int
    left_out: int


def load_items(results_csv: Path, root: Path) -> tuple[list[dict], int]:
    """Items for the page, in a fixed order, and how many products had to be left out.

    Takes matched and uncertain rows of ``results.csv``. A row whose image file is missing is
    counted, not listed. Only fields that cannot hint at the decision are kept, and an empty one is
    shown as ``MISSING``. The order is the sha256 of the barcode, so it does not depend on the
    decision.
    """
    items: list[dict] = []
    left_out = 0
    with results_csv.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["decision"] not in LABELLED_DECISIONS:
                continue
            image = root / row["image_file"] if row["image_file"] else None
            if image is None or not image.is_file():
                left_out += 1
                continue
            data = image.read_bytes()
            with Image.open(io.BytesIO(data)) as picture:
                width, height = picture.size
            items.append(
                {
                    "code": row["code"],
                    "name": _shown(row["name"]),
                    "brands": _shown(", ".join(b for b in row["brands"].split(" | ") if b)),
                    "size": _shown(row["size"]),
                    "title": _shown(row["title"]),
                    "domain": _shown(row["domain"]),
                    "page_url": row["page_url"],
                    "image": "data:image/webp;base64," + base64.b64encode(data).decode("ascii"),
                    "width": width,
                    "height": height,
                    "image_sha256": hashlib.sha256(data).hexdigest(),
                }
            )
    items.sort(key=lambda item: hashlib.sha256(item["code"].encode()).hexdigest())
    return items, left_out


def _shown(value: str) -> str:
    """``value`` as the page shows it: ``MISSING`` when it is empty or only spaces."""
    return value if value.strip() else MISSING


def _embed(items: list[dict]) -> str:
    """JSON for a script element: no raw <, > or & can close the element or open a comment."""
    text = json.dumps(items, ensure_ascii=False)
    for char, escape in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
        text = text.replace(char, escape)
    # U+2028 and U+2029 are valid JSON but have been line terminators in JavaScript.
    return text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render_page(items: list[dict]) -> str:
    """The self-contained HTML page for these items."""
    buttons = "".join(
        f'<button type="button" data-label="{code}"><kbd>{key}</kbd> {meaning}</button>'
        for key, code, meaning in LEGEND
    )
    return (
        _TEMPLATE.replace("__BUTTONS__", buttons)
        .replace("__HEADER__", ",".join(LABELS_HEADER))
        .replace("__VALID__", json.dumps([*LABELS, SKIP]))
        .replace("__ITEMS__", _embed(items))
    )


def run(settings: Settings, results_csv: Path | None = None, out: Path | None = None) -> LabelPage:
    """Write the labelling page (defaults: Paths.results_csv to data/out/label.html).

    Raises FileNotFoundError if results.csv does not exist.
    """
    paths = settings.paths
    results_csv = results_csv or paths.results_csv
    out = out or paths.out / "label.html"
    items, left_out = load_items(results_csv, paths.root)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_page(items), encoding="utf-8", newline="\n")
    return LabelPage(out, len(items), left_out)


_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>bim label</title>
<style>
body { font: 16px/1.4 system-ui, sans-serif; margin: 0; padding: 1rem;
  background: #f6f6f4; color: #222; }
main { max-width: 52rem; margin: 0 auto; }
#progress { font-weight: 600; }
#frame { display: flex; justify-content: center; align-items: center; background: #fff;
  border: 1px solid #ccc; min-height: 8rem; margin: .75rem 0; }
#image { max-height: 65vh; max-width: 100%; object-fit: contain; }
#fields { margin: 0; }
#fields dt { float: left; clear: left; width: 6rem; color: #666; }
#fields dd { margin: 0 0 .15rem 6rem; overflow-wrap: anywhere; }
#current { margin: .75rem 0; font-weight: 600; min-height: 1.4em; }
button { font: inherit; padding: .4rem .7rem; margin: .15rem .15rem .15rem 0; cursor: pointer; }
kbd { border: 1px solid #999; border-radius: 3px; padding: 0 .3rem; background: #eee; }
</style>
</head>
<body>
<main>
<div id="progress"></div>
<div id="frame"><img id="image" alt="candidate product image"></div>
<div id="size"></div>
<dl id="fields">
<dt>Name</dt><dd id="name"></dd>
<dt>Brand</dt><dd id="brands"></dd>
<dt>Size</dt><dd id="psize"></dd>
<dt>Barcode</dt><dd id="code"></dd>
<dt>Source title</dt><dd id="title"></dd>
<dt>Domain</dt><dd id="domain"></dd>
</dl>
<div id="current"></div>
<div>__BUTTONS__</div>
<div>
<button type="button" id="prev">&larr; previous</button>
<button type="button" id="next">next &rarr;</button>
<button type="button" id="export">Export labels.csv</button>
</div>
</main>
<script type="application/json" id="items">__ITEMS__</script>
<script>
"use strict";
var STORAGE_KEY = "bim-labels-v1";
var VALID = __VALID__;
var HEADER = "__HEADER__";
var items = JSON.parse(document.getElementById("items").textContent);
var stored = {};
try { stored = JSON.parse(localStorage.getItem(STORAGE_KEY)) || {}; } catch (e) { stored = {}; }
// Open at the first product without a label, so a reload continues where labelling stopped.
var index = Math.max(0, items.findIndex(function (it) { return labelOf(it) === null; }));

function labelOf(item) {
  var s = Object.prototype.hasOwnProperty.call(stored, item.code) ? stored[item.code] : null;
  return s && s.image_sha256 === item.image_sha256 && VALID.indexOf(s.label) >= 0 ? s.label : null;
}
function save() {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(stored)); } catch (e) {}
}
function nextUnlabelled(from) {
  for (var step = 1; step <= items.length; step++) {
    var i = (from + step) % items.length;
    if (labelOf(items[i]) === null) { return i; }
  }
  return Math.min(from + 1, items.length - 1);
}
function setText(id, text) { document.getElementById(id).textContent = text; }
function show() {
  document.getElementById("frame").hidden = items.length === 0;
  if (!items.length) {
    setText("progress", "No products to label.");
    return;
  }
  var done = 0, skipped = 0;
  items.forEach(function (it) {
    var l = labelOf(it);
    if (l === "S") { skipped++; } else if (l !== null) { done++; }
  });
  setText("progress", "Item " + (index + 1) + " of " + items.length + " | " + done + " of " +
    items.length + " labelled, " + skipped + " skipped");
  var item = items[index];
  if (!item) { return; }
  var img = document.getElementById("image");
  img.src = item.image;
  img.style.width = Math.min(item.width * 2, 4000) + "px";
  setText("size", item.width + " x " + item.height + " px");
  setText("name", item.name);
  setText("brands", item.brands);
  setText("psize", item.size);
  setText("code", item.code);
  setText("title", item.title);
  var domain = document.getElementById("domain");
  domain.textContent = "";
  if (/^https?:\/\//i.test(item.page_url)) {
    var a = document.createElement("a");
    a.textContent = item.domain;
    a.href = item.page_url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    domain.appendChild(a);
  } else {
    domain.textContent = item.domain;
  }
  var l = labelOf(item);
  setText("current", l === null ? "Not labelled yet" : "Label: " + (l === "S" ? "skipped" : l));
}
function label(value) {
  var item = items[index];
  if (!item) { return; }
  stored[item.code] = { label: value, image_sha256: item.image_sha256 };
  save();
  index = nextUnlabelled(index);
  show();
}
function move(delta) {
  if (!items.length) { return; }
  index = Math.max(0, Math.min(items.length - 1, index + delta));
  show();
}
function csv() {
  var lines = [HEADER];
  items.forEach(function (it) {
    var l = labelOf(it);
    if (l !== null) { lines.push([it.code, l, it.image_sha256].join(",")); }
  });
  return lines.join("\n") + "\n";
}
function exportCsv() {
  var blob = new Blob([csv()], { type: "text/csv;charset=utf-8" });
  var a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "labels.csv";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(a.href);
}
document.addEventListener("keydown", function (e) {
  if (e.repeat) { return; }
  if (e.ctrlKey || e.metaKey || e.altKey) { return; }
  if (e.key === "1" || e.key === "2" || e.key === "3" || e.key === "4") { label(e.key); }
  else if (e.key === "s" || e.key === "S") { label("S"); }
  else if (e.key === "ArrowLeft") { move(-1); }
  else if (e.key === "ArrowRight") { move(1); }
});
Array.prototype.forEach.call(document.querySelectorAll("button[data-label]"), function (b) {
  b.addEventListener("click", function () { label(b.getAttribute("data-label")); });
});
document.getElementById("prev").addEventListener("click", function () { move(-1); });
document.getElementById("next").addEventListener("click", function () { move(1); });
document.getElementById("export").addEventListener("click", exportCsv);
show();
</script>
</body>
</html>
"""
