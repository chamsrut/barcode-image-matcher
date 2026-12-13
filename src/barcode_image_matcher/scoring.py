"""Scoring of image candidates: which result shows the product, and how sure can we be?

Every candidate (an Open Food Facts record or a Serper image result) is judged on its metadata
alone: the title (without a trailing site name, because shop names can be brands), the page
link, the domain and the image size the search reported. A wrong image costs more than a
missing one, so the rules are built for precision:

- **The barcode comes first.** A title, link or image URL that holds the product's GTIN is
  about this product, whatever else it says. An EAN-8 code also needs the brand or the name
  words, because eight digits often turn up as part numbers.
- **With several pictures on a page, the picture itself must carry the evidence.** Aggregator
  and tag pages hold the barcode in their title or link, but every picture on the page (related
  products' carousels) is found with that text. When one page gave several pictures, only one
  whose URL holds the barcode or whose file name names the product can be strong.
- **A barcode does not override the variants.** A candidate with the barcode whose title both
  lacks a variant word of the product and names another one ("roze" wipes for "Water 99%",
  chicken and lamb for a mixed selection) is only plausible, with the code
  ``barcode_variant_conflict``; the extra word alone, or the missing word alone, leaves the
  barcode strong. Any such candidate that is not rejected makes the product uncertain, even
  next to a strong one.
- **A conflict rejects.** Another pack size or pack count (the single can for the six-pack),
  another variant (raspberry for strawberry, zero for regular, 0.9 % for 2.8 %), either of them
  in the image's file name ("heineken-0-5l.jpg" for the six-pack) or another product's barcode
  in the link or image URL (price-comparison pages show pictures of related products) means the
  result shows a different product, even next to our barcode. Blocked domains (social media,
  stock photos, barcode lists), image URLs that can't be downloaded, tiny images, extreme aspect
  ratios and pictures whose URL says they are no packshot (Open Food Facts' nutrition photos,
  "photo coming soon", barcode pictures) are dropped too, and so is a candidate with no evidence
  at all (no barcode, brand or name words).
- **Missing evidence only demotes.** Without the barcode, a candidate is strong only when a
  trusted site's title names the brand, the same pack size, every variant word of the product
  and most of its name words. Anything less (no size in the title, the same total split into
  other packs, an unknown site) leaves it plausible, so the product ends up uncertain.

A product whose names give two different sizes, no size or an implausible one (``0,355ml``)
has no size to check against; it is matched through its barcode or not at all, and with two
sizes not even then. Each check leaves a reason code on the candidate (``tier_retailer``,
``size_match``, ``variant_missing`` ...), and ``decide`` turns the ranked candidates into
matched / uncertain / unmatched with one primary reason. Thresholds and weights come from
``ScoringConfig``; the weights only order candidates that have the same status.

``is_clear_match`` is the cheaper check retrieval uses to stop searching early: one of the
product's brands as whole words and the same pack size (same unit and count, amount within the
default tolerance). Products without a brand or a parsed size never match clearly there.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from itertools import combinations
from os.path import commonprefix
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

from rapidfuzz import fuzz

from barcode_image_matcher.config import ScoringConfig
from barcode_image_matcher.gtin import is_valid_gtin, normalize_gtin
from barcode_image_matcher.pricelists import header_key, strip_internal_codes
from barcode_image_matcher.sizes import PackSize, find_sizes, parse_size, remove_sizes
from barcode_image_matcher.sources import Candidate
from barcode_image_matcher.variants import compare_variants

SIZE_TOLERANCE = ScoringConfig.size_tolerance  # the early stop uses the default tolerance
DECISIONS = ("matched", "uncertain", "unmatched")

_SEPARATOR = re.compile(r"\s+[|–—-]\s+")
_SIZE_FLAGS = ("product_size_ambiguous", "product_size_unknown", "product_size_implausible")
_BARCODE = ("barcode_in_title", "barcode_in_link", "image_has_barcode")
_IMAGE_EVIDENCE = ("image_has_barcode", "image_name_match")
_CONFLICTS = (
    "other_barcode",
    "size_mismatch",
    "pack_count_mismatch",
    "variant_conflict",
    "image_name_conflict",
)
# Not a rejection: the picture may be right, but the page's title names other variants than the
# record next to the barcode, so the product can't be matched while such a candidate is in play.
_BARCODE_DOUBT = "barcode_variant_conflict"
_SAME_SIZE = ("size_match", "size_same_total")
_UNUSABLE = (
    "tier_blocked",
    "image_url_unusable",
    "image_too_small",
    "image_extreme_aspect",
    "image_not_packshot",
)
REJECTION_CODES = (*_UNUSABLE, *_CONFLICTS, "no_evidence")
_NOT_STRONG = ("variant_missing", "variant_extra", "name_overlap_low")
_UNCERTAIN_PRIORITY = (
    _BARCODE_DOUBT,
    "product_size_ambiguous",
    "product_size_implausible",
    "product_size_unknown",
    "product_brand_unknown",
    "variant_missing",
    "variant_extra",
    "several_images_on_page",
    "size_same_total",
    "size_missing",
    "brand_missing",
    "name_overlap_low",
    "tier_other",
)
_STATUS_ORDER = ("strong", "plausible", "rejected")
_SOURCE_ORDER = ("off", "serper_barcode", "serper_text")
# A barcode in a URL: 12 to 14 digits standing alone (8 digits are too often dates or ids), or
# the digits of Open Food Facts' image path (/images/products/860/010/216/4734/front_sr.8.jpg).
# 13 digits starting with 14 to 19 are millisecond timestamps: GS1 never issued 140-199.
_URL_BARCODE = re.compile(r"(?<![0-9A-Za-z])\d{12,14}(?![0-9A-Za-z])")
_OFF_IMAGE_PATH = re.compile(r"/images/products/((?:\d+/)+)")
# Image URLs that say the picture is no packshot: Open Food Facts' photos of the ingredients,
# nutrition table or packaging, shops' "photo coming soon" placeholders, the cards sites make
# for link previews (Open Graph images) and pictures of the barcode itself.
_NOT_PACKSHOT = re.compile(
    r"/(?:ingredients|nutrition|packaging)_|placeholder|no[-_]?image|nema[-_]slike"
    r"|uskoro[-_]fotografija|coming[-_]soon|og[-_]image|/og/|barcode|bcid=",
    re.IGNORECASE,
)
# Image file names: the extension, the separators that stand for spaces, and the two ways slugs
# write a decimal before a unit: "0-5l", "2x1-5l", "99-2g" (separator) and "05l", "0200kg"
# (leading zero).
_IMAGE_EXTENSION = re.compile(r"\.(?:jpe?g|png|webp|gif|avif)$", re.IGNORECASE)
_SLUG_UNIT = r"(?=(?:lit|ml|cl|dl|kg|gr|l|g)(?![a-z]))"
# One or two digits on each side: "100-1l" is "100% 1 l", "t-400-1kg" a flour type and
# "6-330ml" six bottles of 330 ml.
_SLUG_DECIMAL = re.compile(rf"(?<![\d,])(\d{{1,2}})[-_.](\d{{1,2}}){_SLUG_UNIT}", re.IGNORECASE)
_SLUG_LEADING_ZERO = re.compile(rf"(?<![\d,])0(\d+){_SLUG_UNIT}", re.IGNORECASE)
# A fat percent loses its "%" in a slug: "mleko-2-8-mm" is "mleko 2,8% mm".
_SLUG_PERCENT = re.compile(r"(?<![\d,])(\d{1,2})[-_](\d)[-_](?=mm(?![a-z]))", re.IGNORECASE)
# Words price-comparison sites add to file names; they say nothing about the product.
_FILE_NAME_FILLER = frozenset({"cena", "cene"})
_SLUG_SEPARATORS = re.compile(r"[-_+.]")
# Second-level labels under a country code (maxi.co.rs): the name is the label before them.
_SECOND_LEVEL = frozenset({"ac", "co", "com", "edu", "gov", "in", "net", "org"})
# Name words that say nothing about the product (short words are dropped anyway).
_STOP_WORDS = frozenset({"and", "bez", "for", "ili", "kom", "mit", "the", "und", "von", "with"})


# --- Early stop (retrieval) ------------------------------------------------------------------


def size_matches(expected: PackSize, text: str) -> bool:
    return _compare_sizes(expected, parse_size(text), SIZE_TOLERANCE) == "size_match"


def brand_matches(brands: Sequence[str], text: str) -> bool:
    """One of ``brands`` appears as whole words; one-letter brands are too ambiguous."""
    words = f" {header_key(text)} "
    return any(len(key := header_key(b)) >= 2 and f" {key} " in words for b in brands)


def is_clear_match(brands: Sequence[str], size: PackSize | None, text: str) -> bool:
    return size is not None and brand_matches(brands, text) and size_matches(size, text)


def without_site_name(title: str, domain: str | None) -> str:
    """``title`` without its last part if that names the site, as "| Maxi" does on maxi.rs.

    A brand's own shop loses real evidence this way ("... | Bio Špajz" on biospajz.rs). For the
    early stop that costs at most one more search; scoring looks for the brand in the full
    title on the brand's own site.
    """
    separators = list(_SEPARATOR.finditer(title))
    if not domain or not separators:
        return title
    last = separators[-1]
    tail = header_key(title[last.end() :]).replace(" ", "")
    labels = (header_key(label).replace(" ", "") for label in domain.split(".")[:-1])
    if any(len(label) >= 3 and label != "www" and tail.startswith(label) for label in labels):
        return title[: last.start()]
    return title


# --- The product ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProductInfo:
    code: str  # normalized GTIN (8 or 13 digits)
    names: tuple[str, ...]  # every name seen for the code, main name first
    brands: tuple[str, ...]  # may be empty
    size: PackSize | None  # the sample's size (from the main name)


def product_flags(product: ProductInfo, cfg: ScoringConfig) -> tuple[str, ...]:
    """What the product's own record leaves open. With a size flag its size is not checked."""
    sizes = [size for size in map(parse_size, product.names) if size is not None]
    flags = []
    if any(
        _compare_sizes(a, b, cfg.size_tolerance) != "size_match" for a, b in combinations(sizes, 2)
    ):
        flags.append("product_size_ambiguous")
    elif product.size is None:
        flags.append("product_size_unknown")
    if product.size is not None and not _plausible(product.size, cfg):
        flags.append("product_size_implausible")
    if not product.brands:
        flags.append("product_brand_unknown")
    return tuple(flags)


def _plausible(size: PackSize, cfg: ScoringConfig) -> bool:
    low, high = {"g": cfg.plausible_g, "ml": cfg.plausible_ml, "pcs": cfg.plausible_pcs}[size.unit]
    return low <= size.total <= high


# --- Single checks -------------------------------------------------------------------------


def check_size(expected: PackSize, text: str, cfg: ScoringConfig) -> str:
    """How the pack size in ``text`` compares with ``expected``.

    "size_match"; "size_same_total" (4x125 g vs 500 g: no conflict, but no proof either);
    "pack_count_mismatch" (same unit amount, other count: the single can for the six-pack) and
    "size_mismatch" (conflicts); "size_missing" when the text has no size or another unit.

    The size ``parse_size`` picks decides, except in titles that name several sizes: for a
    single pack, a multipack of it anywhere is a pack count conflict ("6x0,5l limenka 0,5l" for
    the can); for a multipack, its own size anywhere is a match (there "limenka 0,5l" describes
    the cans).
    """
    found = {_compare_sizes(expected, size, cfg.size_tolerance) for size in find_sizes(text)}
    if expected.count > 1 and "size_match" in found:
        return "size_match"
    if expected.count == 1 and "pack_count_mismatch" in found:
        return "pack_count_mismatch"
    return _compare_sizes(expected, parse_size(text), cfg.size_tolerance)


def _compare_sizes(expected: PackSize, found: PackSize | None, tolerance: float) -> str:
    def close(want: float, got: float) -> bool:
        return abs(got - want) <= tolerance * want

    if found is None or found.unit != expected.unit:
        return "size_missing"
    if found.count == expected.count:
        return "size_match" if close(expected.amount, found.amount) else "size_mismatch"
    if close(expected.amount, found.amount):
        return "pack_count_mismatch"
    return "size_same_total" if close(expected.total, found.total) else "size_mismatch"


def barcode_evidence(code: str, candidate: Candidate) -> str | None:
    """Where the product's code shows: "barcode_in_title", "barcode_in_link" or None.

    The code must stand alone as a digit run. A 13-digit code with a leading zero also counts
    in its 12-digit UPC-A spelling, an EAN-8 also zero-padded to 13 digits (as Lidl lists it).
    """
    pattern = _code_pattern(code)
    if pattern.search(candidate.title):
        return "barcode_in_title"
    if candidate.page_url and pattern.search(candidate.page_url):
        return "barcode_in_link"
    return None


def _code_pattern(code: str) -> re.Pattern[str]:
    spellings = [code]
    if len(code) == 13 and code.startswith("0"):
        spellings.append(code[1:])
    if len(code) == 8:
        spellings.append("00000" + code)
    return re.compile(rf"(?<!\d)(?:{'|'.join(map(re.escape, spellings))})(?!\d)")


def _image_barcode(code: str, url: str) -> str | None:
    """Return "image_has_barcode" if the image URL holds the code or Open Food Facts' path does."""
    off_codes = (normalize_gtin(path.replace("/", "")) for path in _OFF_IMAGE_PATH.findall(url))
    if _code_pattern(code).search(url) or code in off_codes:
        return "image_has_barcode"
    return None


def _names_other_barcode(code: str, candidate: Candidate) -> bool:
    """True when the link or the image URL names a valid barcode other than ``code``.

    Price-comparison pages hold pictures of related products, stored under their barcodes
    (``/p/5900951301926.webp`` on the page of 5900951301834), and a search for one barcode
    also finds the pages of others: the picture is then of another product.
    """
    for url in filter(None, (candidate.page_url, candidate.image_url)):
        runs = _URL_BARCODE.findall(url) + [
            p.replace("/", "") for p in _OFF_IMAGE_PATH.findall(url)
        ]
        if any(_is_other_barcode(run, code) for run in runs):
            return True
    return False


def _is_other_barcode(run: str, code: str) -> bool:
    if len(run) == 13 and "14" <= run[:2] <= "19":  # a millisecond timestamp
        return False
    return is_valid_gtin(run) and normalize_gtin(run) not in (None, code)


def domain_tier(domain: str | None, brands: Sequence[str], cfg: ScoringConfig) -> str:
    """The kind of site: "blocked", "retailer", "aggregator", "database", "brand" or "other".

    The lists come first, in that order: a domain is in one when it equals an entry or is a
    subdomain of one. A brand site is named like one of the brands (spaces dropped, at least
    ``min_brand_site_chars`` characters), alone or as a hyphenated part: nevena.rs and
    nevena-promo.rs for Nevena, but not nevenashop.rs, and not veganshop.rs for Vega.
    """
    domain = (domain or "").strip().lower().removeprefix("www.")
    if not domain:
        return "other"
    lists = {
        "blocked": cfg.blocked_domains,
        "retailer": cfg.retailer_domains,
        "aggregator": cfg.aggregator_domains,
        "database": cfg.database_domains,
    }
    for tier, entries in lists.items():
        if any(domain == entry or domain.endswith(f".{entry}") for entry in entries):
            return tier
    labels = domain.split(".")[:-1]
    if len(labels) > 1 and labels[-1] in _SECOND_LEVEL:
        labels.pop()
    parts = header_key(labels[-1]).split() if labels else []
    names = {"".join(parts), *parts}
    keys = (header_key(brand).replace(" ", "") for brand in brands)
    brand_site = any(len(key) >= cfg.min_brand_site_chars and key in names for key in keys)
    return "brand" if brand_site else "other"


def name_overlap(product: ProductInfo, text: str, cfg: ScoringConfig) -> float | None:
    """Share of the product's name words found in ``text``, the best over its names.

    Name words leave out sizes, Lidl's internal codes, brand words, numbers, stop words and
    words shorter than ``min_name_word_chars``; None when no name has any. Words match loosely
    because chain names abbreviate ("ovs" for "ovsena") and Serbian inflects ("vanila", "vanile").
    """
    brand_words = {word for brand in product.brands for word in header_key(brand).split()}
    text_words = header_key(text).split()
    shares = []
    for name in product.names:
        words = list(dict.fromkeys(header_key(strip_internal_codes(remove_sizes(name))).split()))
        words = [
            w
            for w in words
            if len(w) >= cfg.min_name_word_chars
            and not w.isdigit()
            and w not in brand_words
            and w not in _STOP_WORDS
        ]
        if words:
            found = sum(any(_same_word(w, t, cfg) for t in text_words) for w in words)
            shares.append(found / len(words))
    return max(shares, default=None)


def _same_word(word: str, other: str, cfg: ScoringConfig) -> bool:
    return (
        other.startswith(word)
        or (len(other) >= 4 and word.startswith(other))
        or len(commonprefix([word, other])) >= max(cfg.min_shared_prefix, len(word) - 2)
        or fuzz.ratio(word, other) >= cfg.token_fuzzy_ratio
    )


# --- One candidate -------------------------------------------------------------------------


@dataclass(frozen=True)
class ScoredCandidate:
    candidate: Candidate
    status: str  # "strong" | "plausible" | "rejected"
    score: float  # orders candidates of the same status
    reasons: tuple[str, ...]  # one code per check, in the order of the checks
    tier: str  # domain_tier
    path: str | None  # for strong ones: "barcode" | "brand_size_variant"

    def as_dict(self) -> dict[str, Any]:
        return {
            **asdict(self.candidate),
            "status": self.status,
            "score": round(self.score, 2),
            "reasons": list(self.reasons),
            "tier": self.tier,
            "path": self.path,
        }


def score_candidate(
    product: ProductInfo, candidate: Candidate, cfg: ScoringConfig, *, page_images: int = 1
) -> ScoredCandidate:
    """Run every check on one candidate; its reasons then decide its status.

    ``page_images``: how many different pictures the candidate's page gave (see ``rank``).
    """
    text = without_site_name(candidate.title, candidate.domain)
    tier = domain_tier(candidate.domain, product.brands, cfg)
    brand = brand_matches(product.brands, candidate.title if tier == "brand" else text)
    overlap = name_overlap(product, text, cfg)
    overlap_high = overlap is not None and overlap >= cfg.min_name_overlap

    reasons = [f"tier_{tier}", _image_reason(candidate, cfg)]
    reasons += _barcode_reasons(product.code, candidate, corroborated=brand or overlap_high)
    if _names_other_barcode(product.code, candidate):
        reasons.append("other_barcode")
    if brand:
        reasons.append("brand_match")
    elif product.brands:
        reasons.append("brand_missing")
    size = None if set(_SIZE_FLAGS) & set(product_flags(product, cfg)) else product.size
    if size is not None:
        reasons.append(check_size(size, text, cfg))
    reasons += _variant_reasons(product, text)
    if {"variant_missing", "variant_extra"} <= set(reasons) and set(_BARCODE) & set(reasons):
        reasons.append(_BARCODE_DOUBT)
    image_name = image_name_text(candidate.image_url)
    reasons += _image_name_reasons(product, size, image_name, text, cfg)
    if overlap is not None:
        reasons.append("name_overlap_high" if overlap_high else "name_overlap_low")
    if page_images > 1 and not set(_IMAGE_EVIDENCE) & set(reasons):
        reasons.append("several_images_on_page")
    if not ({*_BARCODE, "brand_match", "name_overlap_high"} & set(reasons)):
        reasons.append("no_evidence")

    status, path = _status(reasons, tier, cfg)
    score = _score(reasons, overlap, candidate.rank, cfg)
    return ScoredCandidate(candidate, status, score, tuple(reasons), tier, path)


def _barcode_reasons(code: str, candidate: Candidate, *, corroborated: bool) -> list[str]:
    """Where the code shows; an EAN-8 counts only next to the brand or the name words."""
    found = [barcode_evidence(code, candidate), _image_barcode(code, candidate.image_url)]
    found = [reason for reason in found if reason]
    if found and len(code) == 8 and not corroborated:
        return ["barcode_uncorroborated"]
    return found


def _image_reason(candidate: Candidate, cfg: ScoringConfig) -> str:
    if not candidate.image_url.strip().lower().startswith(("http://", "https://")):
        return "image_url_unusable"
    if _NOT_PACKSHOT.search(candidate.image_url):
        return "image_not_packshot"
    if candidate.width is None or candidate.height is None:
        return "image_size_unknown"
    short, long = sorted((candidate.width, candidate.height))
    if short < cfg.min_image_side:
        return "image_too_small"
    if long / short > cfg.max_aspect_ratio:
        return "image_extreme_aspect"
    return "image_large" if short >= cfg.large_image_side else "image_medium"


def _variant_reasons(product: ProductInfo, text: str) -> list[str]:
    check = compare_variants(product.names, text, product.brands)
    found = [
        reason
        for reason, concepts in (
            ("variant_conflict", check.conflicting),
            ("variant_missing", check.missing),
            ("variant_extra", check.extra),
        )
        if concepts
    ]
    return found or (["variant_match"] if check.matched else [])


def image_name_text(url: str) -> str:
    """The words of an image's file name, with slug decimals written as in titles ("0,5l").

    The last segment of the URL's path, percent-decoded, without its extension; "-", "_", "+"
    and "." become spaces once the decimals ("0-5l", "075l") have been read.
    """
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    name = _IMAGE_EXTENSION.sub("", name)
    name = _SLUG_PERCENT.sub(r"\1,\2% ", name)
    name = _SLUG_DECIMAL.sub(r"\1,\2", name)
    name = _SLUG_LEADING_ZERO.sub(r"0,\1", name)
    return " ".join(_SLUG_SEPARATORS.sub(" ", name).split())


def _image_name_reasons(
    product: ProductInfo, size: PackSize | None, name: str, title: str, cfg: ScoringConfig
) -> list[str]:
    """What the image's file name says: "image_name_conflict", "image_name_match", both or none.

    Aggregator pages show a related product's picture under the right title, and its file name
    gives it away ("heineken-0-5l-....jpeg" on the six-pack's page). A size counts against the
    product only when no size of the same unit in the name fits it (as a match or the same
    total); ``size`` is None when the product's size is not used. A name that holds one of the
    brands or most of the product's name words ties the picture to the product, unless it adds a
    word that neither ``title`` nor the product's record has ("nivea-men-creme" for Nivea Soft).
    """
    reasons = []
    same_unit = [
        found for found in find_sizes(name) if size is not None and found.unit == size.unit
    ]
    fits = [_compare_sizes(size, found, cfg.size_tolerance) in _SAME_SIZE for found in same_unit]
    variants = compare_variants(product.names, name, product.brands)
    if (fits and not any(fits)) or variants.conflicting:
        reasons.append("image_name_conflict")
    overlap = name_overlap(product, name, cfg)
    names_product = brand_matches(product.brands, name) or (overlap or 0.0) >= cfg.min_name_overlap
    known = header_key(" ".join((title, *product.names, *product.brands))).split()
    if names_product and not _extra_words(name, known, cfg):
        reasons.append("image_name_match")
    return reasons


def _extra_words(name: str, known: Sequence[str], cfg: ScoringConfig) -> list[str]:
    """Words of an image file name that are missing from ``known``.

    Sizes, words with digits (hashes, thumbnail sizes, ids), short words, stop words and
    price-site filler don't count.
    """
    return [
        word
        for word in header_key(remove_sizes(name)).split()
        if len(word) >= cfg.min_name_word_chars
        and not any(char.isdigit() for char in word)
        and word not in _STOP_WORDS
        and word not in _FILE_NAME_FILLER
        and not any(_same_word(word, other, cfg) for other in known)
    ]


def _status(reasons: Sequence[str], tier: str, cfg: ScoringConfig) -> tuple[str, str | None]:
    found = set(reasons)
    if found & set(REJECTION_CODES):
        return "rejected", None
    if "several_images_on_page" in found or _BARCODE_DOUBT in found:
        return "plausible", None
    if found & set(_BARCODE):
        return "strong", "barcode"
    if (
        {"brand_match", "size_match"} <= found
        and not found & set(_NOT_STRONG)
        and tier in cfg.trusted_tiers
    ):
        return "strong", "brand_size_variant"
    return "plausible", None


def _score(reasons: Sequence[str], overlap: float | None, rank: int, cfg: ScoringConfig) -> float:
    weights = {
        "brand_match": cfg.weight_brand,
        "size_match": cfg.weight_size,
        "size_same_total": cfg.weight_size_same_total,
        "variant_match": cfg.weight_variant_match,
        "variant_missing": cfg.weight_variant_missing,
        "variant_extra": cfg.weight_variant_extra,
        "tier_retailer": cfg.weight_tier_retailer,
        "tier_brand": cfg.weight_tier_brand,
        "tier_aggregator": cfg.weight_tier_aggregator,
        "tier_database": cfg.weight_tier_database,
        "image_large": cfg.weight_image_large,
        "image_medium": cfg.weight_image_medium,
    }
    evidence = sum(weights.get(reason, 0.0) for reason in reasons)
    if set(_BARCODE) & set(reasons):
        evidence += cfg.weight_barcode
    return evidence + cfg.weight_name_overlap * (overlap or 0.0) + cfg.weight_rank * (rank - 1)


# --- All candidates of a product -----------------------------------------------------------


def rank(
    product: ProductInfo, candidates: Sequence[Candidate], cfg: ScoringConfig
) -> list[ScoredCandidate]:
    """Strong, then plausible, then rejected; by score, source and rank within a status.

    Each candidate learns how many different pictures its page gave (a missing page groups
    nothing). Of the copies of one image only one is kept: a copy with a conflict if there is
    one (a picture that one page's text contradicts is suspect on the other pages too), else
    one with a barcode variant conflict, else the best-ranked.
    """

    def order(scored: ScoredCandidate) -> tuple[int, float, int, int]:
        source = scored.candidate.source
        source_order = (
            _SOURCE_ORDER.index(source) if source in _SOURCE_ORDER else len(_SOURCE_ORDER)
        )
        return (
            _STATUS_ORDER.index(scored.status),
            -scored.score,
            source_order,
            scored.candidate.rank,
        )

    def doubt(scored: ScoredCandidate) -> int:
        """0 for a copy with a conflict code, 1 for one with the barcode doubt, else 2."""
        if set(_CONFLICTS) & set(scored.reasons):
            return 0
        return 1 if _BARCODE_DOUBT in scored.reasons else 2

    pages = {c.page_url: _page_key(c.page_url) for c in candidates if c.page_url}
    per_page = Counter(
        page for page, _ in {(pages[c.page_url], c.image_url) for c in candidates if c.page_url}
    )
    scored = [
        score_candidate(product, c, cfg, page_images=per_page[pages.get(c.page_url)] or 1)
        for c in candidates
    ]
    kept: dict[str, ScoredCandidate] = {}
    for copy in sorted(scored, key=order):
        first = kept.setdefault(copy.candidate.image_url, copy)
        if doubt(copy) < doubt(first):
            kept[copy.candidate.image_url] = copy
    return sorted(kept.values(), key=order)


def _page_key(url: str) -> str:
    """The page a URL shows: without its fragment and Google's per-result srsltid parameter."""
    try:
        parts = urlsplit(url)
    except ValueError:  # a malformed link ("http://[bad") is its own page
        return url
    query = "&".join(p for p in parts.query.split("&") if p and not p.startswith("srsltid="))
    return urlunsplit(parts._replace(query=query, fragment=""))


@dataclass(frozen=True)
class Decision:
    decision: str  # matched | uncertain | unmatched
    reason: str  # primary reason code
    reasons: tuple[str, ...]  # product flags + the chosen candidate's reasons (no duplicates)
    chosen: ScoredCandidate | None


def decide(product: ProductInfo, ranked: Sequence[ScoredCandidate], cfg: ScoringConfig) -> Decision:
    """The product's outcome from its ranked candidates: the first one not rejected decides.

    Strong: matched through its path, except for a product with two sizes, which stays
    uncertain, and a product where any candidate not rejected has a barcode variant conflict
    (the barcode page's title names other variants than the record), which is uncertain with
    that as its reason whatever else is strong. Plausible: uncertain, with the first open question
    of a fixed priority list as the reason. None left: unmatched, saying why the candidates were
    dropped.
    """
    flags = product_flags(product, cfg)
    if not ranked:
        return Decision("unmatched", "no_candidates", flags, None)
    best = next((s for s in ranked if s.status != "rejected"), None)
    if best is None:
        return _unmatched(flags, ranked)
    reasons = tuple(dict.fromkeys(flags + best.reasons))
    doubt = any(_BARCODE_DOUBT in s.reasons for s in ranked if s.status != "rejected")
    if doubt:
        reasons = tuple(dict.fromkeys((*reasons, _BARCODE_DOUBT)))
    elif best.status == "strong" and "product_size_ambiguous" not in flags:
        return Decision("matched", best.path, reasons, best)
    reason = next((r for r in _UNCERTAIN_PRIORITY if r in reasons), "weak_evidence")
    return Decision("uncertain", reason, reasons, best)


def _unmatched(flags: tuple[str, ...], ranked: Sequence[ScoredCandidate]) -> Decision:
    seen = sorted({r for s in ranked for r in s.reasons if r in REJECTION_CODES})
    if set(seen) & set(_CONFLICTS):
        reason = "only_conflicting"
    elif all("no_evidence" in s.reasons for s in ranked):
        reason = "no_evidence"
    else:
        reason = "only_unusable"
    return Decision("unmatched", reason, flags + tuple(seen), None)
