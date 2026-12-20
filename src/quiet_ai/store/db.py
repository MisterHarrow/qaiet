"""SQLite store: plain sqlite3 plus a small repository layer."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from quiet_ai.store.models import Item

SCHEMA_VERSION = 6

# Applied in order to databases older than the version key. SCHEMA below is version 1.
MIGRATIONS: dict[int, list[str]] = {
    2: [
        "ALTER TABLE items ADD COLUMN title_en TEXT",        # English title (translation for non-English items)
        "ALTER TABLE items ADD COLUMN relevant INTEGER",     # 1 about AI, 0 not, NULL undecided
        "ALTER TABLE items ADD COLUMN relevance_by TEXT",    # kind | source | keyword | ambiguous | llm
        "ALTER TABLE items ADD COLUMN dup_of TEXT",          # near-duplicate of another item from the same source
        "ALTER TABLE items ADD COLUMN story_id TEXT",
        "CREATE INDEX IF NOT EXISTS items_story ON items(story_id)",
        "CREATE INDEX IF NOT EXISTS items_relevant ON items(relevant)",
        """CREATE TABLE IF NOT EXISTS embeddings (
            item_id    TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
            model      TEXT NOT NULL,
            vector     BLOB NOT NULL,               -- float32, L2-normalized
            created_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS stories (
            id            TEXT PRIMARY KEY,         -- derived from the founding item, stable across runs
            created_at    TEXT NOT NULL,
            updated_at    TEXT NOT NULL,
            first_item_at TEXT,
            last_item_at  TEXT,
            item_count    INTEGER NOT NULL DEFAULT 0,
            centroid      BLOB,
            model         TEXT,
            merged_into   TEXT)""",
        """CREATE TABLE IF NOT EXISTS llm_cache (
            task           TEXT NOT NULL,
            prompt_version TEXT NOT NULL,
            content_hash   TEXT NOT NULL,
            model          TEXT NOT NULL,
            result         TEXT NOT NULL,
            created_at     TEXT NOT NULL,
            PRIMARY KEY (task, prompt_version, content_hash))""",
        """CREATE TABLE IF NOT EXISTS llm_calls (
            id                 INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id             TEXT,
            task               TEXT NOT NULL,
            model              TEXT NOT NULL,
            input_tokens       INTEGER NOT NULL DEFAULT 0,
            output_tokens      INTEGER NOT NULL DEFAULT 0,
            cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
            cache_write_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd           REAL NOT NULL DEFAULT 0,
            error              TEXT,
            created_at         TEXT NOT NULL)""",
    ],
    3: [
        """CREATE TABLE IF NOT EXISTS item_labels (
            item_id        TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
            task           TEXT NOT NULL,           -- news | builder
            prompt_version TEXT NOT NULL,
            model          TEXT NOT NULL,
            track          TEXT,                    -- news: technical | political | economic
            track2         TEXT,
            frame          TEXT,
            stance         INTEGER,                 -- -2..+2
            confidence     TEXT,                    -- low | medium | high
            data           TEXT NOT NULL,           -- full label JSON (evidence, rationale, entities | what, why, kind)
            created_at     TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS item_labels_track ON item_labels(track)",
        """CREATE TABLE IF NOT EXISTS story_summaries (
            story_id       TEXT PRIMARY KEY,
            prompt_version TEXT NOT NULL,
            model          TEXT NOT NULL,
            data           TEXT NOT NULL,           -- headline, track, coverage, builders
            item_count     INTEGER NOT NULL,        -- story size when summarized
            outlet_count   INTEGER NOT NULL,
            created_at     TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS reports (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            kind           TEXT NOT NULL,           -- weather
            prompt_version TEXT,
            model          TEXT,
            data           TEXT NOT NULL,
            created_at     TEXT NOT NULL)""",
        "ALTER TABLE stories ADD COLUMN momentum REAL",
        "ALTER TABLE stories ADD COLUMN features TEXT",
        "ALTER TABLE stories ADD COLUMN scored_at TEXT",
    ],
    4: [
        # The front-page edition as last built on each local date; frozen to editions/<date>.json once the date is over.
        """CREATE TABLE IF NOT EXISTS editions (
            date       TEXT PRIMARY KEY,
            data       TEXT NOT NULL,
            updated_at TEXT NOT NULL)""",
    ],
    5: [
        # Daily sentiment index: mean stance per track ("all" = every track) per local date.
        """CREATE TABLE IF NOT EXISTS sentiment_daily (
            date       TEXT NOT NULL,
            track      TEXT NOT NULL,
            value      REAL NOT NULL,
            outlets    INTEGER NOT NULL,
            labels     INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (date, track))""",
    ],
    6: [
        # Desks (2026-11-26): the site covers more subjects than AI. An item and its story belong to one desk;
        # everything collected so far was AI. Editions and the sentiment index are kept per desk.
        "ALTER TABLE items ADD COLUMN desk TEXT",            # ai | energy | biotech | space | food; NULL when not relevant
        "UPDATE items SET desk = 'ai' WHERE relevant = 1",
        "ALTER TABLE stories ADD COLUMN desk TEXT",
        "UPDATE stories SET desk = 'ai'",
        """CREATE TABLE sentiment_daily_desk (
            desk       TEXT NOT NULL DEFAULT 'ai',
            date       TEXT NOT NULL,
            track      TEXT NOT NULL,
            value      REAL NOT NULL,
            outlets    INTEGER NOT NULL,
            labels     INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (desk, date, track))""",
        "INSERT INTO sentiment_daily_desk SELECT 'ai', date, track, value, outlets, labels, updated_at FROM sentiment_daily",
        "DROP TABLE sentiment_daily",
        "ALTER TABLE sentiment_daily_desk RENAME TO sentiment_daily",
        """CREATE TABLE editions_desk (
            desk       TEXT NOT NULL DEFAULT 'ai',
            date       TEXT NOT NULL,
            data       TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (desk, date))""",
        "INSERT INTO editions_desk SELECT 'ai', date, data, updated_at FROM editions",
        "DROP TABLE editions",
        "ALTER TABLE editions_desk RENAME TO editions",
        # Items of the last three days that the AI filter turned away are sorted again, now that other desks can
        # take them (one relevance call per 25 items).
        "UPDATE items SET relevant = NULL, relevance_by = NULL WHERE relevant = 0 AND first_seen_at >= strftime('%Y-%m-%dT%H:%M:%S', 'now', '-3 days')",
    ],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id            TEXT PRIMARY KEY,
    source        TEXT NOT NULL,
    kind          TEXT NOT NULL,
    url           TEXT NOT NULL,
    title         TEXT NOT NULL,
    original_title TEXT,
    lang          TEXT,
    published_at  TEXT,
    author        TEXT,
    summary       TEXT,
    metrics       TEXT NOT NULL DEFAULT '{}',
    extra         TEXT NOT NULL DEFAULT '{}',
    content_hash  TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS items_source ON items(source);
CREATE INDEX IF NOT EXISTS items_kind_published ON items(kind, published_at);
CREATE INDEX IF NOT EXISTS items_first_seen ON items(first_seen_at);
CREATE INDEX IF NOT EXISTS items_url ON items(url);

-- One row per item per run where it had metrics: star velocity, points growth, etc.
CREATE TABLE IF NOT EXISTS metric_snapshots (
    item_id     TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    observed_at TEXT NOT NULL,
    metrics     TEXT NOT NULL,
    PRIMARY KEY (item_id, observed_at)
);

-- Conditional GET state per feed URL.
CREATE TABLE IF NOT EXISTS fetch_state (
    url           TEXT PRIMARY KEY,
    etag          TEXT,
    last_modified TEXT,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    command     TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    dry_run     INTEGER NOT NULL DEFAULT 0
);

-- Source health: one row per source per run.
CREATE TABLE IF NOT EXISTS source_runs (
    run_id      TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    fetcher     TEXT NOT NULL,
    status      TEXT NOT NULL,   -- ok | not_modified | error | robots_blocked | no_fixture | disabled
    http_status INTEGER,
    items_seen  INTEGER NOT NULL DEFAULT 0,
    items_new   INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    duration_s  REAL,
    PRIMARY KEY (run_id, source)
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- Figures beside a desk's news (pipeline/energy_data.py): one daily value per source, metric and zone.
CREATE TABLE IF NOT EXISTS energy_daily (
    source     TEXT NOT NULL,   -- energinet
    metric     TEXT NOT NULL,   -- price_mean | price_min | price_max (EUR/MWh)
    zone       TEXT NOT NULL,   -- price area, e.g. SE3
    day        TEXT NOT NULL,   -- Stockholm date
    value      REAL NOT NULL,
    points     INTEGER NOT NULL, -- 15-minute values behind it
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source, metric, zone, day)
);

-- The AI desk's model prices (pipeline/model_prices.py): one snapshot per day, USD per million tokens.
CREATE TABLE IF NOT EXISTS model_prices (
    day        TEXT NOT NULL,   -- Stockholm date of the snapshot
    model_id   TEXT NOT NULL,   -- OpenRouter's id, e.g. anthropic/claude-fable-5.2
    company    TEXT NOT NULL,
    name       TEXT NOT NULL,
    created    INTEGER,         -- when OpenRouter added it (unix seconds)
    input      REAL NOT NULL,
    output     REAL NOT NULL,
    cache_read REAL,
    context    INTEGER,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (day, model_id)
);

-- LMArena's leaderboard (pipeline/model_prices.py): one row per model per published leaderboard.
CREATE TABLE IF NOT EXISTS model_rankings (
    board      TEXT NOT NULL,   -- text
    date       TEXT NOT NULL,   -- the leaderboard's publish date
    name       TEXT NOT NULL,   -- as the arena writes it, e.g. "Claude Opus 5.5 (High)"
    name_key   TEXT NOT NULL,   -- model_prices.name_key: letters and digits, no setting
    organization TEXT,
    rank       INTEGER NOT NULL,
    rating     REAL,
    votes      REAL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (board, date, name)
);

-- The Harness Leaderboard (pipeline/harnesses.py): one row per harness, model and effort per release of the board.
CREATE TABLE IF NOT EXISTS harness_board (
    release      TEXT NOT NULL,   -- the board's release, e.g. 0.1.20
    harness      TEXT NOT NULL,   -- the board's key, e.g. claude-code
    model        TEXT NOT NULL,   -- Hugging Face id, e.g. zai-org/GLM-5.3-Flash
    effort       TEXT NOT NULL,   -- low | high | max | default
    harness_name TEXT NOT NULL,   -- Claude Code
    vendor       TEXT,
    model_name   TEXT NOT NULL,   -- GLM-5.3-Flash
    score        REAL NOT NULL,   -- share of tasks solved, averaged over the benchmarks (the board's macro)
    ci_low       REAL,
    ci_high      REAL,
    rank         INTEGER NOT NULL, -- among the harnesses for this model and effort; tied harnesses share a rank
    deprecated   INTEGER NOT NULL DEFAULT 0,
    rates        TEXT,            -- JSON {benchmark: pass rate}
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (release, harness, model, effort)
);

-- Apple's App Store charts (pipeline/app_charts.py): one row per day, storefront, chart and rank; a later fetch the
-- same day replaces that day's chart.
CREATE TABLE IF NOT EXISTS app_charts (
    day          TEXT NOT NULL,   -- Stockholm date
    storefront   TEXT NOT NULL,   -- cn
    chart        TEXT NOT NULL,   -- top-free | top-paid
    rank         INTEGER NOT NULL,
    app_id       TEXT NOT NULL,   -- App Store ID
    name         TEXT NOT NULL,   -- as the chart gives it, e.g. 千问 - 阿里AI助手
    developer    TEXT,
    released     TEXT,            -- the app's first release date
    url          TEXT,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (day, storefront, chart, rank)
);

-- The AI desk's GPU prices (pipeline/gpu_prices.py): per day, provider and GPU, the cheapest region's price.
CREATE TABLE IF NOT EXISTS gpu_prices (
    day          TEXT NOT NULL,
    provider     TEXT NOT NULL,   -- azure
    gpu          TEXT NOT NULL,   -- H100 | H200 | GB200 | MI300X | A100
    sku          TEXT NOT NULL,
    region       TEXT,
    machine_hour REAL NOT NULL,   -- USD per machine-hour
    gpus         INTEGER NOT NULL,
    per_gpu      REAL NOT NULL,   -- USD per GPU-hour
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (day, provider, gpu)
);

-- Every region's GPU price per day (pipeline/gpu_prices.py): the regional view under the GPU table.
CREATE TABLE IF NOT EXISTS gpu_region_prices (
    day          TEXT NOT NULL,
    provider     TEXT NOT NULL,
    gpu          TEXT NOT NULL,
    region       TEXT NOT NULL,
    machine_hour REAL NOT NULL,
    per_gpu      REAL NOT NULL,
    PRIMARY KEY (day, provider, gpu, region)
);

-- Weekly or monthly figures beside a desk's news (pipeline/food_data.py): one value per metric and period.
CREATE TABLE IF NOT EXISTS desk_figures (
    desk       TEXT NOT NULL,   -- food
    metric     TEXT NOT NULL,   -- cereal:BLTPAN | dairy:BUTTER | fertiliser:N (Nitrogen)
    period     TEXT NOT NULL,   -- first day of the week or month (ISO date)
    value      REAL NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (desk, metric, period)
);
"""


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.migrate()

    def close(self) -> None:
        self.conn.close()

    def migrate(self) -> None:
        with self.conn:
            self.conn.executescript(SCHEMA)
            row = self.conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            current = int(row["value"]) if row else 1
            for version in sorted(v for v in MIGRATIONS if v > current):
                for stmt in MIGRATIONS[version]:
                    self.conn.execute(stmt)
            self.conn.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(SCHEMA_VERSION),),
            )

    # -- runs ----------------------------------------------------------------------------

    def start_run(self, command: str, dry_run: bool, now: datetime) -> str:
        run_id = now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
        with self.conn:
            self.conn.execute(
                "INSERT INTO runs(run_id, command, started_at, dry_run) VALUES (?, ?, ?, ?)",
                (run_id, command, iso(now), int(dry_run)),
            )
        return run_id

    def finish_run(self, run_id: str, now: datetime) -> None:
        with self.conn:
            self.conn.execute("UPDATE runs SET finished_at = ? WHERE run_id = ?", (iso(now), run_id))

    def record_source_run(
        self,
        run_id: str,
        source: str,
        fetcher: str,
        status: str,
        http_status: int | None,
        items_seen: int,
        items_new: int,
        error: str | None,
        duration_s: float | None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO source_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, source, fetcher, status, http_status, items_seen, items_new, error, duration_s),
            )

    # -- items ---------------------------------------------------------------------------

    def upsert_items(self, items: Iterable[Item], observed_at: datetime) -> int:
        """Insert new items, refresh existing ones. Returns how many were new."""
        items = list({it.id: it for it in items}.values())
        if not items:
            return 0
        seen = iso(observed_at)
        existing = self._existing_ids([it.id for it in items])
        with self.conn:
            for it in items:
                metrics = it.metrics.nonempty()
                self.conn.execute(
                    """
                    INSERT INTO items (id, source, kind, url, title, original_title, title_en, lang, published_at, author,
                                       summary, metrics, extra, content_hash, first_seen_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        title        = excluded.title,
                        original_title = COALESCE(excluded.original_title, items.original_title),
                        title_en     = COALESCE(items.title_en, excluded.title_en),
                        summary      = COALESCE(excluded.summary, items.summary),
                        author       = COALESCE(items.author, excluded.author),
                        published_at = COALESCE(items.published_at, excluded.published_at),
                        metrics      = excluded.metrics,
                        extra        = excluded.extra,
                        content_hash = excluded.content_hash,
                        last_seen_at = excluded.last_seen_at
                    """,
                    (
                        it.id, it.source, it.kind, it.url, it.title, it.original_title, it.title_en, it.lang,
                        iso(it.published_at), it.author, it.summary, json.dumps(metrics, sort_keys=True),
                        json.dumps(it.extra, sort_keys=True, default=str), it.content_hash, seen, seen,
                    ),
                )
                if metrics:
                    self.conn.execute(
                        "INSERT OR REPLACE INTO metric_snapshots(item_id, observed_at, metrics) VALUES (?, ?, ?)",
                        (it.id, seen, json.dumps(metrics, sort_keys=True)),
                    )
        return sum(1 for it in items if it.id not in existing)

    def _existing_ids(self, ids: list[str]) -> set[str]:
        out: set[str] = set()
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            rows = self.conn.execute(f"SELECT id FROM items WHERE id IN ({','.join('?' * len(chunk))})", chunk)
            out.update(r["id"] for r in rows)
        return out

    def urls_for_sources(self, sources: list[str]) -> set[str]:
        if not sources:
            return set()
        rows = self.conn.execute(f"SELECT url FROM items WHERE source IN ({','.join('?' * len(sources))})", sources)
        return {r["url"] for r in rows}

    def count_items(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT kind, COUNT(*) AS n FROM items GROUP BY kind ORDER BY n DESC")
        return {r["kind"]: r["n"] for r in rows}

    # -- conditional GET state -----------------------------------------------------------

    def load_fetch_state(self) -> dict[str, dict]:
        rows = self.conn.execute("SELECT url, etag, last_modified FROM fetch_state")
        return {r["url"]: {"etag": r["etag"], "last_modified": r["last_modified"]} for r in rows}

    def save_fetch_state(self, updates: dict[str, dict], now: datetime) -> None:
        with self.conn:
            for url, st in updates.items():
                self.conn.execute(
                    "INSERT INTO fetch_state(url, etag, last_modified, updated_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(url) DO UPDATE SET etag = excluded.etag, "
                    "last_modified = excluded.last_modified, updated_at = excluded.updated_at",
                    (url, st.get("etag"), st.get("last_modified"), iso(now)),
                )
