"""Load config/*.yaml into typed models."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"

# sources.yaml section -> item kind for every feed in that section
FEED_SECTIONS = {
    "sources": "news",
    "aggregators": "aggregator",
    "newsletters": "newsletter",
    "labs": "lab",
    "builder_feeds": "launch",
    "builder_posts": "social",  # builder communities (V2EX, GeekNews, Zenn): posts, like Bluesky's
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class FeedSource(_Model):
    id: str
    name: str
    kind: str
    feeds: list[str] = Field(default_factory=list)
    country: str | None = None
    language: str = "en"
    type: str | None = None
    group: str | None = None
    role: str | None = None  # newsletters: digest | commentary
    llm: bool = True  # False: never send this source's text to the LLM
    include_title: str | None = None  # regex; keep only matching titles
    sitemap: str | None = None  # for sites with no feed: read new URLs from the sitemap
    sitemap_include: str | None = None  # regex the URL must match
    sitemap_max_pages: int = 15  # pages read per run (only URLs not seen before)
    ai_focused: bool = False  # an AI-only feed: every item counts as relevant (the same as desk: ai)
    desk: str | None = None  # a feed wholly about one desk (energy, biotech, ...): every item goes to that desk
    mentions: bool = False  # a recap of X/Reddit: keep the posts and threads it links (pipeline/mentions.py)
    index_from: date | None = None  # its labels count in the sentiment index from this local day (a new language waits two weeks)
    enabled: bool = True

    @property
    def desk_key(self) -> str | None:
        """The desk every item of this feed belongs to, or None when each item is sorted by relevance."""
        return "ai" if self.ai_focused else self.desk


class GdeltOutlet(_Model):
    id: str
    name: str
    country: str
    language: str = "en"
    type: str
    domains: list[str]
    enabled: bool = True


class SourcesConfig(_Model):
    feeds: list[FeedSource]
    gdelt_outlets: list[GdeltOutlet] = Field(default_factory=list)

    def by_id(self) -> dict[str, FeedSource | GdeltOutlet]:
        out: dict[str, FeedSource | GdeltOutlet] = {f.id: f for f in self.feeds}
        out.update({g.id: g for g in self.gdelt_outlets})
        return out


class Account(_Model):
    name: str
    category: str
    bluesky: str | None = None
    bluesky_active: bool = False


class HttpSettings(_Model):
    user_agent: str = "quiet-ai/0.1 (daily AI news digest; respects robots.txt)"
    robots_token: str = "quiet-ai"
    respect_robots: bool = True
    timeout_s: float = 20
    max_retries: int = 2
    backoff_base_s: float = 2
    max_retry_wait_s: float = 30
    min_interval_s: float = 1.0
    host_min_interval_s: dict[str, float] = Field(default_factory=dict)
    workers: int = 8


class IngestSettings(_Model):
    title_max_chars: int = 300
    summary_max_chars: int = 500
    max_age_days: int = 14


class GithubSettings(_Model):
    min_interval_s_unauthenticated: float = 6.5
    min_interval_s_token: float = 2.2
    per_page: int = 50
    created_within_days: int = 14
    topics: list[str] = Field(default_factory=lambda: ["llm"])
    established_topics: list[str] = Field(default_factory=list)
    established_min_stars: int = 1000
    established_pushed_within_days: int = 2
    clone_spam_min: int = 3


class HuggingFaceSettings(_Model):
    trending_limit: int = 50
    papers_days: int = 2
    posts_limit: int = 50
    collections_limit: int = 30


class HackerNewsSettings(_Model):
    window_hours: int = 48
    min_points: int = 20
    max_hits: int = 500


class BlueskySettings(_Model):
    posts_per_account: int = 30
    only_active: bool = True


class XInboxSettings(_Model):
    """X posts an outside agent posts to the X inbox server (fetchers/x_inbox.py, deploy/x-inbox/)."""
    enabled: bool = True
    url: str = ""                    # the inbox server's base URL; empty until it is deployed
    days: int = 2                    # read the runs the server received in the last N days
    desks: list[str] = Field(default_factory=lambda: ["ai"])  # posts for other desks stay in the inbox
    max_posts: int = 300             # per run file
    # A post linking one of these hosts (a paper, repository, model card, filing...) may start a story if it has some
    # reach: an account of one of `start_kinds`, or at least `start_min_likes` likes or `start_min_reposts` reposts
    # (quotes included). Others only join one.
    start_kinds: list[str] = Field(default_factory=lambda: ["lab", "company", "official"])
    start_min_likes: int = 20
    start_min_reposts: int = 5
    # An organisation's own announcement may start a story without a primary-source link once it is widely shared.
    org_start_kinds: list[str] = Field(default_factory=lambda: ["lab", "company", "official"])
    org_start_types: list[str] = Field(default_factory=lambda: ["announcement", "release", "product", "paper"])
    org_start_min_likes: int = 200
    org_start_min_reposts: int = 50
    primary_hosts: list[str] = Field(default_factory=lambda: [
        "arxiv.org", "biorxiv.org", "medrxiv.org", "doi.org", "openreview.net", "aclanthology.org", "proceedings.mlr.press",
        "proceedings.neurips.cc", "ssrn.com", "pubmed.ncbi.nlm.nih.gov", "clinicaltrials.gov",
        "nature.com/articles/s", "science.org/doi/", "cell.com", "thelancet.com/journals/", "nejm.org/doi/", "pnas.org/doi/",
        "jamanetwork.com/journals/", "bmj.com/content/", "journals.plos.org", "sciencedirect.com/science/article/",
        "link.springer.com/article/", "onlinelibrary.wiley.com/doi/", "academic.oup.com", "ieeexplore.ieee.org/document/",
        "dl.acm.org/doi/",
        "github.com", "huggingface.co", "modelscope.cn", "kaggle.com",
        "sec.gov", "courtlistener.com", "federalregister.gov", "eur-lex.europa.eu", "regulations.gov",
    ])


class OpenRouterSettings(_Model):
    max_age_days: int = 14


class ModelScopeSettings(_Model):
    models_limit: int = 100
    studios_limit: int = 50


class GdeltSettings(_Model):
    enabled: bool = True
    timespan: str = "1d"
    max_records: int = 250
    max_query_chars: int = 180
    source_lang: str | None = "english"
    terms: list[str] = Field(default_factory=lambda: ['"artificial intelligence"'])


class RelevanceSettings(_Model):
    always_kinds: list[str] = Field(default_factory=lambda: ["repo", "model", "dataset", "space", "paper", "launch"])
    always_sources: list[str] = Field(default_factory=lambda: ["hf_posts"])
    llm_batch_size: int = 25
    prompt: str = "relevance_v3"
    translate_prompt: str = "translate_v1"  # English titles the relevance call left empty


class EmbedSettings(_Model):
    model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    cache_dir: str = ".cache/fastembed"
    summary_chars: int = 300
    keep_days: int = 7


class ClusterSettings(_Model):
    window_hours: int = 72
    join_threshold: float = 0.62
    confident_threshold: float = 0.72
    strict_join_threshold: float = 0.8
    strict_kinds: list[str] = Field(default_factory=lambda: ["repo", "model", "dataset", "space", "paper", "launch"])
    join_only_kinds: list[str] = Field(default_factory=lambda: ["recap"])  # join a story, never start one
    merge_threshold: float = 0.76
    merge_min_median: float = 0.55  # 0 turns the members check off
    merge_min_median_small: float = 0.50  # when both stories are under big_story_size; 0: same as merge_min_median
    merge_sample: int = 60
    big_story_size: int = 30        # 0 turns the neighbour check off
    neighbours: int = 3
    neighbour_threshold: float = 0.70
    neighbour_sample: int = 200
    entity_boost: float = 0.03


class MomentumSettings(_Model):
    half_life_hours: float = 36
    weights: dict[str, float] = Field(default_factory=lambda: {
        "outlets": 0.25, "countries": 0.10, "hn_points": 0.15, "star_velocity": 0.10,
        "hf_trending": 0.10, "social": 0.10, "aggregators": 0.10, "digests": 0.10,
    })


class RisingSource(_Model):
    metric: str           # the figure whose growth per day ranks it (downloads, likes)
    unit: str             # how the signal names it ("downloads", "upvotes")
    where: str            # "ModelScope", "Hugging Face"
    quota: int = 2


class RisingSettings(_Model):
    window_hours: int = 48
    quota: dict[str, int] = Field(default_factory=lambda: {"repo": 10, "model": 5, "space": 3, "dataset": 3, "paper": 5})
    by_source: dict[str, RisingSource] = Field(default_factory=dict)


class AnalysisSettings(_Model):
    label_batch_size: int = 20
    news_prompt: str = "news_label_v3"
    builder_prompt: str = "builder_label_v1"
    summary_prompt: str = "story_summary_v6"
    weather_prompt: str = "weather_v5"
    recent_hours: float = 36         # story_summary_v6: a story older than this is summarized from its latest headlines...
    background_days: int = 8         # ...with one earlier headline a day, at most this many days, as background
    summarize_top: int = 12
    resummarize_new_items: int = 3   # re-summarize after at least this many new items...
    resummarize_growth: float = 0.3  # ...and the story grew by this share (outlets: two thirds of it)
    weather_min_hours: float = 6     # weather lines refresh at most this often, unless the top 3 change
    builder_label_top: int = 30      # label this many Rising candidates (plus builders in top stories)
    stance_kinds: list[str] = Field(default_factory=lambda: ["news", "newsletter"])
    top_stories: int = 12            # stories on the page


class DeskSettings(_Model):
    """One subject the site covers. Every desk is a full copy of the page: its own stories, sentiment, narratives
    and day's line. Stance always means stance toward that desk's subject, so desks are never averaged together.
    Prompts left empty fall back to `analysis` (the AI desk's)."""
    key: str                         # ai, energy, ...; also the folder (/energy/), except for the first desk (the front page)
    label: str                       # short name in the desk row ("Energy")
    name: str                        # full name ("Biotech & health tech")
    subject: str = ""                # one line for the prompts: what the desk is about
    stance: str = ""                 # what the stance measures, for the pages ("how alarmed or hopeful it is about ...")
    news_prompt: str | None = None
    summary_prompt: str | None = None
    weather_prompt: str | None = None
    builders: bool = False           # Rising and The gap (builder listings exist only for AI)
    enabled: bool = True


class PeriodSettings(_Model):
    key: str
    label: str
    hours: int
    half_life_hours: float           # momentum decay within this view
    merge: bool = False              # merge stories that recur within the period (longer views)


def _default_periods() -> list[PeriodSettings]:
    return [
        PeriodSettings(key="day", label="24 hours", hours=24, half_life_hours=36),
        PeriodSettings(key="week", label="7 days", hours=168, half_life_hours=96, merge=True),
        PeriodSettings(key="month", label="30 days", hours=720, half_life_hours=360, merge=True),
        PeriodSettings(key="year", label="1 year", hours=8760, half_life_hours=2160, merge=True),
    ]


class GapSettings(_Model):
    max_items: int = 5
    quiet_max_outlets: int = 1          # "builders are talking, press isn't": at most this many outlets...
    builder_min_rank: float = 0.85      # ...and a builder signal in the top 15% of stories in view...
    builder_floors: dict[str, float] = Field(default_factory=lambda: {   # ...that is also big in absolute terms
        "hn_points": 80, "star_velocity": 150, "hf_trending": 60})
    loud_min_outlets: int = 5           # "press is talking, builders aren't": at least this many outlets...
    builder_max_rank_quiet: float = 0.25  # ...and builder signals in the bottom quarter (usually none)


class SentimentSettings(_Model):
    confidence_weights: dict[str, float] = Field(default_factory=lambda: {"high": 1.0, "medium": 0.7})
    min_outlets: int = 3                # a track needs labels from this many outlets on a day to get a value
    recompute_days: int = 3             # late labels can still change the last few days


class NarrativeSettings(_Model):
    min_days: int = 4                   # press coverage on this many local days in a row makes a story a narrative
    ongoing_days: int = 1               # still "ongoing" when last covered today or up to this many days ago
    front_max: int = 6                  # ongoing narratives listed on the front page
    headlines_per_day: int = 3          # headlines shown per day on a narrative's page


class SiteSettings(_Model):
    out_dir: str = "site"
    editions_dir: str = "editions"
    timezone: str = "Europe/Stockholm"
    periods: list[PeriodSettings] = Field(default_factory=_default_periods)  # first one is the front page
    period_merge_threshold: float = 0.72
    period_merge_candidates: int = 300
    terms_count: int = 16
    term_aliases: dict[str, str] = Field(default_factory=dict)
    term_stopwords: list[str] = Field(default_factory=lambda: ["ai", "artificial intelligence"])


class ScheduleSettings(_Model):
    """Documents the workflow's timing for the site's text; .github/workflows/run.yml is what runs it."""
    collect_every_hours: int = 2
    publish_at: str = "06:30"
    timezone: str = "Europe/Stockholm"


class ModelPrice(_Model):
    input: float
    output: float
    cache_read: float = 0.0
    cache_write: float = 0.0


class LLMSettings(_Model):
    item_model: str = "claude-haiku-5-5"
    story_model: str = "claude-sonnet-5-5"
    monthly_budget_usd: float = 30
    prices: dict[str, ModelPrice] = Field(default_factory=dict)  # USD per million tokens


class BulletinSettings(_Model):
    """The spoken bulletin (pipeline/bulletin.py): made by every daily publish (qa run) unless `daily` is off."""
    daily: bool = True
    prompt: str = "bulletin_v2"
    tts_engine: str = "speechify"           # "speechify", "elevenlabs" or "ming" (on the Mac, free)
    speechify_model: str = "simba-3.5"
    speechify_voice_id: str = "wyatt_32"
    speechify_voice_name: str = "Wyatt"
    speechify_price_per_million_chars: float = 6.58  # USD, list price, for the cost log
    ming_model: str = "mlx-community/Ming-3.0-tts-0.5B-bf16"
    tts_model: str = "eleven_v4"            # ElevenLabs settings from here to price_per_million_chars
    voice_id: str = "JBFqnCBsd6RMkjVDRZzb"  # ElevenLabs "George"
    voice_name: str = "George"
    seed: int = 1201                        # the same for every paragraph: a steadier voice
    price_per_million_chars: float = 80     # USD, list price, for the cost log
    monthly_budget_usd: float = 10          # its own cap, separate from the LLM's
    audio_dir: str = "data/audio"           # bulletin-<date>.mp3/.txt/.json; the workflow keeps them as `audio` release assets
    pause_s: float = 0.7                    # silence between paragraphs
    section_pause_s: float = 1.5            # ... and between sections
    bitrate: str = "96k"


class PriceZone(_Model):
    code: str            # our name for the bidding zone, e.g. "SE3", "DE-LU"
    label: str           # shown on the page
    eic: str = ""        # ENTSO-E's EIC code for the zone
    energinet: str = ""  # Energinet's PriceArea, when it carries the zone (the fallback)
    show: bool = True    # listed but not shown: fetched only once shown


class EnergyDataSettings(_Model):
    """Figures beside the energy desk's news (pipeline/energy_data.py, docs/energy-data-plan.md). No model calls."""
    enabled: bool = True
    desk: str = "energy"
    entsoe_url: str = "https://web-api.tp.entsoe.eu/api"  # day-ahead prices are on ENTSO-E's list of data free to reuse
    token_env: str = "ENTSOE_API_TOKEN"                    # the key's environment variable (never in settings or git)
    prices_url: str = "https://api.energidataservice.dk/dataset/DayAheadPrices"  # Energinet, CC BY 4.0, the fallback
    price_zones: list[PriceZone] = Field(default_factory=list)
    days: int = 7             # sparkline length
    min_points: int = 88      # 15-minute prices in a day (92 on the short DST day); fewer marks the day partial


class Figure(_Model):
    code: str   # the API's product code or name, e.g. "BLTPAN", "BUTTER", "N (Nitrogen)"
    label: str  # shown on the page


class FoodDataSettings(_Model):
    """EU farm-gate prices beside the food desk's news (pipeline/food_data.py, docs/food-data-plan.md). No model calls."""
    enabled: bool = True
    desk: str = "food"
    api_url: str = "https://api.tech.ec.europa.eu/agrifood/api/"  # European Commission, CC BY 4.0
    cereals: list[Figure] = Field(default_factory=list)      # weekly, EUR per tonne; label = the API's product name
    dairy: list[Figure] = Field(default_factory=list)        # weekly, EUR per 100 kg
    fertiliser: list[Figure] = Field(default_factory=list)   # monthly, EUR per tonne
    points: int = 12          # sparkline length (weeks or months)
    change_weeks: int = 4     # the change shown for weekly figures; monthly ones compare with the month before


class ModelCompany(_Model):
    name: str              # shown on the page
    prefixes: list[str]    # OpenRouter's id prefixes, e.g. ["meta", "meta-llama"]


class ModelPricesSettings(_Model):
    """The AI desk's model prices (pipeline/model_prices.py): API price per token by model, by company. No model calls."""
    enabled: bool = True
    url: str = "https://openrouter.ai/api/v1/models"
    companies: list[ModelCompany] = Field(default_factory=list)
    per_company: int = 4       # the newest models of each company
    change_days: int = 30      # a price shows its change since the oldest snapshot this many days back
    # LMArena's text leaderboard (CC BY 4.0) through Hugging Face's dataset viewer; empty turns ranks off.
    rankings_url: str = "https://datasets-server.huggingface.co/filter"
    rankings_max: int = 600    # rows read at most (100 per request)
    # The dataset's config: "text_style_control" is the ranking arena.ai shows by default (answers' length and
    # formatting discounted); "text" is the raw one (2026-12-15).
    rankings_board: str = "text_style_control"
    value_tiers: list[int] = Field(default_factory=lambda: [10, 25, 50])  # "cheapest in the arena's top N"
    strip_size: int = 9        # the masthead strip: this many companies' best-ranked models
    move_periods: list[int] = Field(default_factory=lambda: [30, 91, 365, 0])  # price moves over these days; 0 = all time
    arena_top: int = 10        # the "Arena top 10" section: the leaderboard's best models, one row per model


class HarnessesSettings(_Model):
    """The AI desk's coding-agent harnesses (pipeline/harnesses.py): the Harness Leaderboard on Hugging Face
    (Apache-2.0), three keyless requests per publish. No model calls."""
    enabled: bool = True
    cells_url: str = "https://huggingface.co/buckets/harness-hub/harness-leaderboard/resolve/results/cells.csv"
    models_url: str = "https://huggingface.co/spaces/harness-hub/harness-leaderboard/resolve/main/hlb/data/models.json"
    harnesses_url: str = "https://huggingface.co/spaces/harness-hub/harness-leaderboard/resolve/main/hlb/data/harnesses.json"
    top: int = 10              # harnesses shown, by average score over the models


class ChartApp(_Model):
    """One app on the hand-kept list of AI apps (app_charts.apps): matched by App Store ID, or else by the start of
    its name's first part (for apps not yet seen in a chart, whose ID we don't have)."""
    ids: list[str] = Field(default_factory=list)
    names: list[str] = Field(default_factory=list)
    en: str = ""            # an English gloss, e.g. "Qwen"
    maker: str = ""         # the company behind it, e.g. "Alibaba"; shown only from here (a chart's developer may be a person)
    use: str = ""           # a key of app_charts.USES
    tier: str = "native"    # native: built around AI | branded: an older app that now leads with AI in its name
    note: str = ""          # shown on hover, e.g. why it counts


class ChartGenre(_Model):
    id: str          # Apple's genre ID, e.g. "6007"
    name: str        # e.g. "Productivity"


class AppChartsSettings(_Model):
    """The AI desk's "What China installs" (pipeline/app_charts.py): Apple's App Store charts for China and the
    countries it is compared with, from Apple's keyless marketing feed, plus category charts from apps.apple.com's
    chart pages; one request per chart per publish, a daily snapshot. The hand list sorts apps; Haiku sorts the rest
    once each, in the daily publish only (`sort`; Benjamin, 2026-12-22)."""
    enabled: bool = True
    url: str = "https://rss.marketingtools.apple.com/api/v2/{storefront}/apps/{chart}/{limit}/apps.json"
    storefront: str = "cn"
    charts: list[str] = Field(default_factory=lambda: ["top-free", "top-paid"])  # the main storefront's charts; the first is the section's main chart
    compare: list[str] = Field(default_factory=list)  # other storefronts: their first chart only, for the country table
    # Category charts (Apple's web chart pages: top free and top paid in one category, the first 25 named and the
    # App Store IDs of ranks 26-200), for these storefronts.
    genre_url: str = "https://apps.apple.com/{storefront}/iphone/charts/{genre}"
    genres: list[ChartGenre] = Field(default_factory=list)
    genre_storefronts: list[str] = Field(default_factory=list)
    limit: int = 100          # the feed's most
    move_days: int = 7        # rank moves against the snapshot this many days before
    trend_days: int = 30      # the AI-native share's sparkline
    many: int = 3             # "In many countries": apps on at least this many of the storefronts' main charts
    sort: bool = True         # Haiku sorts named chart apps the hand list doesn't know, once each (qa run only)
    sort_prompt: str = "app_sort_v1"
    sort_batch: int = 50
    apps: list[ChartApp] = Field(default_factory=list)


class GpuMachine(_Model):
    label: str            # short, e.g. "H100"
    name: str = ""        # shown on hover, e.g. "NVIDIA H100 SXM (8 per machine)"
    azure_sku: str = ""   # Azure's armSkuName
    gpus: int = 1         # GPUs in that machine (Azure's and AWS's)
    aws_type: str = ""    # AWS instance type, e.g. p5.48xlarge
    aws_gpus: int = 0     # GPUs in that AWS instance when it differs from `gpus` (0 = same as gpus)
    # Google Cloud bills a GPU machine in parts: the GPUs, the vCPUs and the memory (SKU descriptions matched as
    # substrings, "... running in <region>"). The price per GPU is the whole machine's (gcp_gpus GPUs, gcp_vcpus vCPUs,
    # gcp_ram_gb GB) divided by its GPUs, so it compares with Azure's and AWS's; without all three parts, no price.
    gcp_gpu_sku: str = ""
    gcp_core_sku: str = ""
    gcp_ram_sku: str = ""
    gcp_gpus: int = 8
    gcp_vcpus: int = 0
    gcp_ram_gb: float = 0
    # When a part's exact pattern finds nothing, the publish looks for it by machine family (e.g. "A3 Ultra": a
    # description with those words and "Core"/"Ram"; for the GPU, the label and "GPU") and names what it used in the
    # run log, so nobody has to probe Google's catalog by hand.
    gcp_family: str = ""
    verda_model: str = ""  # Verda's `model` (e.g. "H100", "A100 80GB"); its largest machine of that GPU
    ovh_model: str = ""    # OVHcloud's gpu model in the public catalog (e.g. "H100", "B300 HGX")
    e2e_slug: str = ""     # the end of E2E Networks' offer URL (e.g. "nvidia-h100")
    hetzner_gpu: str = ""  # the GPU as Hetzner's GPU server page names it, without ™ (e.g. "RTX PRO 6000")
    variant: str = ""      # the row's main version (e.g. "SXM"); a provider renting another one is labelled
    one_form: bool = False # the chip comes in one version only (L40S, MI300X): never "not stated"
    immers_key: str = ""   # Immers.cloud's rate key before "GPUPerHour" (e.g. "teslah100")
    vk_gpu: str = ""       # the GPU in VK Cloud's flavor names (e.g. "H200" in GPU-240-2048-H200-8)
    cloudru_gpu: str = ""  # the start of Cloud.ru's GPU text after "N GPU " (e.g. "H100 NVLink")
    gmi_gpu: str = ""      # GMI Cloud's GPU name after "NVIDIA " (e.g. "H100")
    latitude_gpu: str = "" # Latitude.sh's GPU text after "N x NVIDIA " starts with or contains this (e.g. "H100 80GB")
    nebius_gpu: str = ""   # Nebius's GPU name after "NVIDIA " / "NVIDIA HGX " (e.g. "H100", "L40S")
    hyperstack_gpu: str = ""  # Hyperstack's on-demand row name after "NVIDIA " (e.g. "H100 SXM")
    stackit_family: str = ""  # STACKIT's flavor family (n1 = A100 80GB, n2 = L40S, n3 = H100, per its docs)
    exoscale_key: str = ""    # Exoscale's opencompute key part (e.g. "rtx6000pro" in running_gpurtx6000pro_huge)
    cloudafrica_gpu: str = "" # CloudAfrica's package GPU (e.g. "H200" in CA-H200-DUAL); whole-GPU packages only
    hostafrica_gpu: str = ""  # HOSTAFRICA's GPU name (e.g. "RTX Pro 6000"); the package with the whole card
    coreweave_gpu: str = ""   # CoreWeave's machine name after "NVIDIA " (e.g. "HGX H100", "GB200 NVL72")
    lambda_gpu: str = ""      # Lambda's GPU name and GB of memory (e.g. "H100 80"), first (8-GPU) on-demand table
    alibaba_gpu: str = ""     # Alibaba Cloud's GPUSpec contains this (e.g. "A100"); its type with the most GPUs is priced
    tencent_gpu: str = ""     # Tencent Cloud: its GPU types whose Remark/TypeName contain this, or whose InstanceFamily is
    tencent_family: str = ""  # tencent_family (e.g. "GT4" = A100); the run log lists the GPU families Tencent has
    gcore_gpu: str = ""       # Gcore's GPU column heading (e.g. "H100") in its "GPU Cloud prices" table
    naver_gpu: str = ""       # NAVER Cloud's GPU section heading (e.g. "L40S" in "L40S (KVM기반)")


class GpuProvider(_Model):
    key: str              # azure | aws | gcp | verda | ovh | e2e; the gpu_prices.provider value
    name: str             # the column heading
    url: str = ""         # its price page
    note: str = ""        # shown when it has no prices yet, e.g. "needs a key"
    area: str = ""        # where the company is based (a heading over its columns), e.g. "Europe"
    # Where its GPUs are, for the location grid, when its price doesn't name a region it can be placed by (a cloud in
    # one place, e.g. Hetzner: Europe). Empty for clouds with one price across many places: "Location not stated".
    location: str = ""


class GpuVariant(_Model):
    """Which version of a chip a provider rents (SXM, PCIe, Max-Q ...). Empty `variant` = the row's main one."""
    provider: str
    gpus: list[str] = Field(default_factory=list)
    variant: str = ""
    why: str = ""         # the evidence, e.g. "its catalog lists HBM2e memory, the PCIe card's"


class GpuReserved(_Model):
    """A chip a provider rents only by reservation (no public hourly price), shown as "reserved" instead of a dash."""
    provider: str         # provider key, e.g. "gcp"
    gpu: str              # GPU label, e.g. "GB200"
    how: str              # e.g. "by reservation only (A4X)"
    url: str = ""         # the page that says so


class GpuGroup(_Model):
    name: str             # a column group of the grids, e.g. "Frontier"
    gpus: list[str] = Field(default_factory=list)  # GPU labels, in column order


class GpuPricesSettings(_Model):
    """The AI desk's GPU prices (pipeline/gpu_prices.py): rent per GPU-hour at the big clouds. No model calls."""
    enabled: bool = True
    azure_url: str = "https://prices.azure.com/api/retail/prices"   # official, keyless
    aws_url: str = "https://api.pricing.us-east-1.amazonaws.com/"     # Price List API, signed (SigV4) with a key
    gcp_url: str = "https://cloudbilling.googleapis.com/v1/services/6F81-5844-456A/skus"  # Compute Engine's catalog
    # The keys' environment variables (never in settings or git; Benjamin's .env and the GitHub secrets).
    aws_key_env: str = "AWS_ACCESS_KEY_ID"
    aws_secret_env: str = "AWS_SECRET_ACCESS_KEY"
    gcp_key_envs: list[str] = Field(default_factory=lambda: ["GOOGLE_CLOUD_API_KEY", "GOOGLE_CLOUD_API_TOKEN"])
    # Clouds based outside the US with keyless price lists (2026-11-29). Euro and rupee prices are converted to
    # dollars at the ECB's daily reference rate (one more request).
    verda_url: str = "https://api.verda.com/v1/instance-types"
    ovh_url: str = "https://eu.api.ovh.com/v1/order/catalog/public/cloud?ovhSubsidiary=FR"
    e2e_url: str = "https://www.e2enetworks.com/pricing"
    hetzner_url: str = "https://www.hetzner.com/dedicated-rootserver/matrix-gpu/"
    immers_url: str = "https://immers.cloud/apiv1/rate/actual/?currencyID=1&tariffID="
    vk_url: str = "https://cloud.vk.ru/pricelist/"
    cloudru_url: str = "https://cloud.ru/documents/tariffs/evolution/evolution-compute-gpu"
    gmi_url: str = "https://www.gmicloud.ai/en/pricing"
    latitude_url: str = "https://www.latitude.sh/pricing"
    # Roubles: the ECB stopped its rouble rate in 2022, so ExchangeRate-API's open endpoint (keyless, daily, credit
    # required) converts them.
    rub_url: str = "https://open.er-api.com/v6/latest/USD"
    ru_vat: float = 0.22   # Russian VAT, taken out of VK Cloud's prices (which include it) so they compare
    nebius_url: str = "https://nebius.com/prices"
    hyperstack_url: str = "https://www.hyperstack.cloud/gpu-pricing"
    stackit_url: str = "https://pim.api.stackit.cloud/v1/skus"
    exoscale_url: str = "https://portal.exoscale.com/api/pricing/opencompute"
    cloudafrica_url: str = "https://cloudafrica.net/gpu"
    hostafrica_url: str = "https://hostafrica.co.za/servers/gpu-servers/"
    coreweave_url: str = "https://www.coreweave.com/pricing"
    lambda_url: str = "https://lambda.com/pricing"
    # Alibaba Cloud (Benjamin's RAM user "qaiet", read-only; keys in .env and the GitHub secrets, 2026-11-30): the ECS
    # OpenAPI signed with ACS3-HMAC-SHA256, the AccessKey only in the Authorization header.
    alibaba_key_env: str = "ALIBABA_ACCESS_KEY_ID"
    alibaba_secret_env: str = "ALIBABA_ACCESS_KEY_SECRET"
    # Mainland China regions too (Benjamin, 2026-12-01: "if there's a local price that is what we should show").
    alibaba_regions: list[str] = Field(default_factory=lambda: ["ap-southeast-1", "cn-hongkong", "eu-central-1", "us-east-1", "ap-northeast-1",
                                                                "cn-hangzhou", "cn-beijing", "cn-shanghai", "cn-shenzhen"])
    # Tencent Cloud (Benjamin's sub-user "qaiet", CVM read-only; keys in .env and the GitHub secrets, 2026-11-30): CVM
    # DescribeZoneInstanceConfigInfos (which carries each pay-as-you-go price), signed with TC3-HMAC-SHA256.
    tencent_key_env: str = "TENCENT_SECRET_ID"
    tencent_secret_env: str = "TENCENT_SECRET_KEY"
    tencent_host: str = "cvm.tencentcloudapi.com"
    tencent_regions: list[str] = Field(default_factory=lambda: ["ap-singapore", "ap-hongkong", "eu-frankfurt", "na-siliconvalley", "ap-tokyo",
                                                                "ap-guangzhou", "ap-shanghai", "ap-beijing", "ap-chengdu"])
    # AWS without a key (2026-11-30): the price files behind its on-demand pricing page, one per region (~60 KB).
    aws_public_url: str = "https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/ec2-ondemand-without-sec-sel/{region}/Linux/index.json"
    aws_public_regions: list[str] = Field(default_factory=lambda: [
        "US East (N. Virginia)", "US East (Ohio)", "US West (Oregon)", "Europe (Frankfurt)", "Europe (Ireland)", "Europe (Stockholm)",
        "Asia Pacific (Tokyo)", "Asia Pacific (Singapore)", "Asia Pacific (Mumbai)", "South America (Sao Paulo)",
        # For the location grid (2026-12-01): AWS's other continents.
        "Africa (Cape Town)", "Asia Pacific (Hong Kong)", "Asia Pacific (Seoul)", "Asia Pacific (Jakarta)", "Asia Pacific (Sydney)",
        "Middle East (UAE)", "Canada (Central)", "Europe (London)"])
    gcore_url: str = "https://gcore.com/pricing/ai"
    naver_url: str = "https://www.ncloud.com/product/compute/gpuServer"
    month_hours: float = 730  # a monthly package's price per hour = monthly price / this (CloudAfrica, HOSTAFRICA)
    fx_url: str = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
    gpus: list[GpuMachine] = Field(default_factory=list)
    providers: list[GpuProvider] = Field(default_factory=list)  # the table's columns, in order
    groups: list[GpuGroup] = Field(default_factory=list)        # the grids' columns: chip classes, in order
    reserved: list[GpuReserved] = Field(default_factory=list)   # chips rented only by reservation (hand-kept, sourced)
    variants: list[GpuVariant] = Field(default_factory=list)    # what each provider rents; unlisted = "not stated"
    # The location grid's rows (where the data centre is) and the company-base grid's rows (provider `area`).
    locations: list[str] = Field(default_factory=lambda: ["North America", "South America", "Europe", "Russia", "Middle East",
                                                           "Africa", "Asia", "Oceania"])
    bases: list[str] = Field(default_factory=lambda: ["United States", "Europe", "Russia", "Asia", "South America", "Africa"])
    days: int = 30            # daily snapshots kept in the block
    move_periods: list[int] = Field(default_factory=lambda: [30, 91, 365, 0])  # statistics: price moves over these days; 0 = all time
    max_pages: int = 5        # Azure and AWS pages (100 rows each) read at most
    gcp_max_pages: int = 10   # Google catalog pages (5,000 SKUs each) read at most


class Settings(_Model):
    db_path: str = "data/quiet-ai.db"
    db_release_url: str = ""  # public URL of the gzipped database the workflow saves (qa pull)
    http: HttpSettings = Field(default_factory=HttpSettings)
    ingest: IngestSettings = Field(default_factory=IngestSettings)
    github: GithubSettings = Field(default_factory=GithubSettings)
    huggingface: HuggingFaceSettings = Field(default_factory=HuggingFaceSettings)
    hackernews: HackerNewsSettings = Field(default_factory=HackerNewsSettings)
    bluesky: BlueskySettings = Field(default_factory=BlueskySettings)
    x_inbox: XInboxSettings = Field(default_factory=XInboxSettings)
    openrouter: OpenRouterSettings = Field(default_factory=OpenRouterSettings)
    modelscope: ModelScopeSettings = Field(default_factory=ModelScopeSettings)
    gdelt: GdeltSettings = Field(default_factory=GdeltSettings)
    relevance: RelevanceSettings = Field(default_factory=RelevanceSettings)
    embed: EmbedSettings = Field(default_factory=EmbedSettings)
    cluster: ClusterSettings = Field(default_factory=ClusterSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    momentum: MomentumSettings = Field(default_factory=MomentumSettings)
    rising: RisingSettings = Field(default_factory=RisingSettings)
    analysis: AnalysisSettings = Field(default_factory=AnalysisSettings)
    site: SiteSettings = Field(default_factory=SiteSettings)
    schedule: ScheduleSettings = Field(default_factory=ScheduleSettings)
    gap: GapSettings = Field(default_factory=GapSettings)
    sentiment: SentimentSettings = Field(default_factory=SentimentSettings)
    narratives: NarrativeSettings = Field(default_factory=NarrativeSettings)
    bulletin: BulletinSettings = Field(default_factory=BulletinSettings)
    energy_data: EnergyDataSettings = Field(default_factory=EnergyDataSettings)
    food_data: FoodDataSettings = Field(default_factory=FoodDataSettings)
    model_prices: ModelPricesSettings = Field(default_factory=ModelPricesSettings)
    gpu_prices: GpuPricesSettings = Field(default_factory=GpuPricesSettings)
    harnesses: HarnessesSettings = Field(default_factory=HarnessesSettings)
    app_charts: AppChartsSettings = Field(default_factory=AppChartsSettings)
    desks: list[DeskSettings] = Field(default_factory=lambda: [DeskSettings(key="ai", label="AI", name="AI", builders=True)])

    @property
    def active_desks(self) -> list[DeskSettings]:
        """The enabled desks in display order; the first is the front page."""
        return [d for d in self.desks if d.enabled]

    def desk(self, key: str) -> DeskSettings:
        return next(d for d in self.desks if d.key == key)

    def news_prompt(self, desk: str) -> str:
        return self.desk(desk).news_prompt or self.analysis.news_prompt

    def summary_prompt(self, desk: str) -> str:
        return self.desk(desk).summary_prompt or self.analysis.summary_prompt

    def weather_prompt(self, desk: str) -> str:
        return self.desk(desk).weather_prompt or self.analysis.weather_prompt


def _yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env support: KEY=value lines; never overrides the real environment."""
    import os

    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value and key.strip() not in os.environ:
            os.environ[key.strip()] = value


def load_settings(config_dir: Path = CONFIG_DIR) -> Settings:
    return Settings.model_validate(_yaml(config_dir / "settings.yaml"))


def load_sources(config_dir: Path = CONFIG_DIR) -> SourcesConfig:
    raw = _yaml(config_dir / "sources.yaml")
    feeds = [
        FeedSource.model_validate({**entry, "kind": kind})
        for section, kind in FEED_SECTIONS.items()
        for entry in raw.get(section) or []
    ]
    ids = [f.id for f in feeds] + [g["id"] for g in raw.get("gdelt_outlets") or []]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate source ids in sources.yaml: {sorted(dupes)}")
    return SourcesConfig(feeds=feeds, gdelt_outlets=raw.get("gdelt_outlets") or [])


def load_accounts(config_dir: Path = CONFIG_DIR) -> list[Account]:
    return [Account.model_validate(a) for a in _yaml(config_dir / "accounts.yaml").get("accounts") or []]
