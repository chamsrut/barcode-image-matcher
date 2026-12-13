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
    def uncertain_images(self) -> Path:
        return self.images / "uncertain"

    @property
    def results_csv(self) -> Path:
        return self.out / "results.csv"

    @property
    def score_log(self) -> Path:
        return self.out / "score_log.jsonl"

    @property
    def reports(self) -> Path:
        return self.root / "reports"

    @property
    def sources_json(self) -> Path:
        return self.reports / "sources.json"

    @property
    def readme(self) -> Path:
        return self.root / "README.md"


# Domain lists for scoring, from the result domains seen on the evaluation sample. A result's
# domain belongs to a list when it equals an entry or is a subdomain of one. Serbian shops,
# pharmacies and delivery services with product pages:
RETAILER_DOMAINS: tuple[str, ...] = tuple(
    """
    adonisapoteka.rs aksa.rs ananas.rs apoteka-online.rs apotekabiofarm.rs apotekaflos.rs
    apotekaherba.rs apotekajankovic.rs apotekamedika.rs apotekamilica.rs apotekaonline.rs
    apotekaruza.rs asveleprodaja.rs bastovanka.rs bazzar.rs beautystore.rs bebarijum.rs benu.rs
    besplatnadostava.rs biokutak.co.rs bioline.rs biosalasidei.rs biospajz.rs bolzz.rs
    boneda.rs boss.co.rs cemarket.rs computerland.rs crafter.rs dahlia.rs dekotekstrade.rs
    delikatesi.rs diskontkucnehemije.rs dm.rs drimdrink.rs drmax.rs dudico.com eapoteka.rs
    elakolije.rs elementa.rs eplaneta.rs etaz.rs europart.rs foksan.co.rs fotodiskont.rs
    frittemaster.rs ftc.rs gamecentar.rs games.rs gigatron.rs gomarket.rs granulica.com
    grozd.rs healthyjungle.rs hiper.rs horeca.rs jasmin.rs joko.rs kataleja.rs katalog.dm.rs
    katalog.metro.rs kengur.rs kliklak.rs knjizarakultura.com knjizare-vulkan.rs kokamar.rs
    kolicazabebe.rs kosmar.rs kvantalux.rs leco.rs lidl.rs lilly.rs linevet.rs lstore.rs
    magicnaoaza.rs magnotron.rs marketzdravlja.rs maslina.rs maxi.rs medashop.rs merakpijaca.rs
    microcer.rs mil-pop.com militaryshop.rs misterd.rs mocbilja.rs mojaapoteka-webshop.net
    naturehub.rs nobelapoteka.rs numi.rs oddoigracke.rs officeandmore.rs online.idea.rs
    pastir.rs pet-centar.rs peticaprint.rs petklub.rs petspot.rs planetbike.rs
    plitvicemarketi.rs poklonizanajmilije.com prodavnica.vino.rs proizvodi.metro.rs
    rasadnikprolece.com remiks.com sadniceprestiz.rs sava.co.rs shop.sinagoga.co.rs
    shop.soulfood.co.rs shoppster.rs signalshop.rs sinko.rs spiceup.rs stvaranousrbiji.rs
    superfon.rs tisacoop.rs toyzzz.rs vinotekabeograd.com volimsvojdom.rs winebar.rs
    wobyhaus.co.rs zdravahrana.rs zdravozdravo.rs zimco.rs
    """.split()
)
# Serbian price-comparison and catalogue sites: product pages built from the chains' listings.
AGGREGATOR_DOMAINS: tuple[str, ...] = tuple(
    """
    akcijomer.rs akcijskaponuda.rs cenik.rs cenko.rs cenoleka.rs cenolov.rs cenoteka.rs
    eponuda.com javljamo.rs jeftinko.rs mojakorpa.rs mojaulica.rs mojkatalog.rs mojspisak.rs
    pricely.rs pricing.rs sabacena.rs stedipametno.rs tprice.app uporedicene.rs
    """.split()
)
# Product databases keyed by barcode, with pictures sent in by users.
DATABASE_DOMAINS: tuple[str, ...] = ("openfoodfacts.org",)
# Never used: social media, video, recipe, news and stock-photo sites, whose pictures are not
# packshots or are watermarked; barcode generators; and nedostavka.net, a price-comparison site
# whose pages carry the right barcode in the title but mostly another product's picture.
BLOCKED_DOMAINS: tuple[str, ...] = tuple(
    """
    alamy.com barcode-list.com brzikolaci.com coolinarika.com dreamstime.com ean-search.org
    facebook.com fagor.rs freepik.com nedostavka.net
    gastrokutak.com gettyimages.com gurmanija.rs idnes.cz instagram.com istockphoto.com
    kiflica.me nagradneigrers.com odslatkogasladje.net pinterest.com pixtastock.com
    podunavlje.info raznirecepti.com recepti.com recepti.zena.blic.rs receptiperun.rs
    reddit.com shutterstock.com stajedem.rs tiktok.com vecteezy.com vectorstock.com youtube.com
    """.split()
)


@dataclass(frozen=True)
class ScoringConfig:
    """Thresholds and weights for scoring candidates (``bim score``); scoring.py says how each
    one is used. The weights only order candidates; the decision rules don't add them up."""

    size_tolerance: float = 0.01  # relative difference allowed between two pack sizes
    plausible_g: tuple[float, float] = (3.0, 50_000.0)  # a pack's total outside this is suspect
    plausible_ml: tuple[float, float] = (5.0, 50_000.0)
    plausible_pcs: tuple[float, float] = (1.0, 10_000.0)
    min_name_overlap: float = 0.5  # share of the product's name words found in a title
    min_name_word_chars: int = 3  # shorter name words are too vague to count
    min_shared_prefix: int = 4  # two words sharing this many first letters can match (inflection)
    token_fuzzy_ratio: float = 85.0  # rapidfuzz ratio at which two words count as the same
    min_brand_site_chars: int = 4  # shorter brand names don't make a domain the brand's own
    # The image limits below judge the size the search result reports, before any download;
    # ImageConfig's judge the downloaded file. They agree by default but answer different things.
    min_image_side: int = 150  # pixels, from the search result's metadata
    large_image_side: int = 500
    max_aspect_ratio: float = 3.0
    trusted_tiers: tuple[str, ...] = ("retailer", "brand", "aggregator", "database")
    retailer_domains: tuple[str, ...] = RETAILER_DOMAINS
    aggregator_domains: tuple[str, ...] = AGGREGATOR_DOMAINS
    database_domains: tuple[str, ...] = DATABASE_DOMAINS
    blocked_domains: tuple[str, ...] = BLOCKED_DOMAINS
    weight_barcode: float = 50.0
    weight_brand: float = 15.0
    weight_size: float = 20.0
    weight_size_same_total: float = 8.0
    weight_variant_match: float = 10.0
    weight_variant_missing: float = -10.0
    weight_variant_extra: float = -5.0
    weight_name_overlap: float = 15.0  # times the overlap share
    weight_tier_retailer: float = 10.0
    weight_tier_brand: float = 10.0
    weight_tier_aggregator: float = 6.0
    weight_tier_database: float = 6.0
    weight_image_large: float = 5.0
    weight_image_medium: float = 2.0
    weight_rank: float = -0.5  # per place below the first in its source's results


@dataclass(frozen=True)
class ImageConfig:
    """Limits for downloading and checking candidate images (images.py)."""

    per_product: int = 2  # candidates downloaded at most per product: the best, then the next
    timeout_s: float = 20.0
    max_bytes: int = 10 * 1024 * 1024
    max_pixels: int = 40_000_000
    min_side: int = 150
    max_aspect_ratio: float = 3.0
    min_value_range: int = 8  # an image whose channels all vary less than this is blank
    webp_quality: int = 85


@dataclass(frozen=True)
class Settings:
    paths: Paths
    serper_max_calls: int = 300
    serper_price_per_1k: float = 1.00
    http_concurrency: int = 8
    off_user_agent: str | None = field(default=None, repr=False)  # often has a contact email
    serper_api_key: str | None = field(default=None, repr=False)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    images: ImageConfig = field(default_factory=ImageConfig)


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
