"""What China installs, for the AI desk: AI apps on Apple's App Store charts for one storefront (China by default).

From Apple's keyless marketing feed (rss.marketingtools.apple.com; robots.txt has no rules): the top free and top paid
iPhone apps, 100 rows at most, each with its App Store ID, name, developer and first release date. One request per
chart per publish (`qa data`), kept as a daily snapshot (app_charts), so rank moves need no other source. The feed has
no categories, so which apps are AI, what they are for and whether they are built around AI ("native") or are older
apps that now lead with AI in their name ("branded") comes from a hand-kept list (`app_charts.apps`; having
Haiku sort new apps would be a paid step, not taken without Benjamin's yes). An unlisted app with AI in its name shows as not sorted yet. No model calls; the
figures are never labeled or part of the sentiment index. A chart counts installs, not use.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from quiet_ai.config import ChartApp, Settings
from quiet_ai.http import FetchError, Http
from quiet_ai.store.db import Store, iso

FEED_URL = "https://rss.marketingtools.apple.com/"
# What an app is for, in the order the page lists them.
USES = {
    "assistant": "Assistants", "office": "Office and agents", "creation": "Images and video", "drama": "AI drama",
    "companion": "Companions", "health": "Health", "education": "Learning", "recording": "Recording",
    "search": "Search and browser", "payments": "Payments",
}
CHARTS = {"top-free": "free", "top-paid": "paid"}
# AI in an app's name: the Latin acronyms not inside a Latin word (Chinese characters may touch them), or the Chinese
# terms. 智能 alone is too wide (智能家居, 智能手表).
AI_NAME = re.compile(r"(?<![A-Za-z])(?:AI|GPT|Agent)(?![A-Za-z])|智能体|大模型|人工智能")
# A chart name's first part: "千问 - 阿里AI助手" -> "千问", "夸克-AI旗舰应用" -> "夸克". A hyphen or colon splits when
# spaced or touching a Chinese character, so "CLIFF: AI Drama" and "GPT-4o" stay whole.
_HEAD = re.compile(r"\s+[-–—:：|｜]\s*|\s*[–—|｜（(：]\s*|(?<=[^\x00-\x7f])\s*[-:]\s*|\s*[-:]\s*(?=[^\x00-\x7f])")


def head(name: str) -> str:
    return _HEAD.split(name.strip(), maxsplit=1)[0].strip()


def parse(body: bytes) -> list[dict]:
    """The feed's rows in chart order: rank, app ID, name, developer, release date, App Store URL."""
    results = (json.loads(body).get("feed") or {}).get("results") or []
    rows = []
    for i, a in enumerate(results):
        if not a.get("id") or not a.get("name"):
            continue
        rows.append({"rank": i + 1, "app_id": str(a["id"]), "name": str(a["name"]).strip(),
                     "developer": a.get("artistName") or "", "released": a.get("releaseDate") or "", "url": a.get("url") or ""})
    return rows


def update(store: Store, http: Http, settings: Settings, now: datetime) -> str:
    """Fetch and store today's charts. Never raises: returns a line for the run log, naming apps with AI in their
    name that the hand list doesn't sort yet."""
    cfg = settings.app_charts
    if not cfg.enabled:
        return "off"
    day = now.astimezone(ZoneInfo(settings.site.timezone)).date().isoformat()
    notes, unsorted = [], {}
    for chart in cfg.charts:
        url = cfg.url.format(storefront=cfg.storefront, chart=chart, limit=cfg.limit)
        try:
            rows = parse(http.get(url, key=f"appcharts:{cfg.storefront}:{chart}").content)
        except FetchError as e:
            notes.append(f"{chart} not updated ({e})")
            continue
        except Exception as e:  # a changed feed must not stop the publish
            notes.append(f"{chart} not updated ({type(e).__name__})")
            continue
        if not rows:
            notes.append(f"{chart} not updated (no rows)")
            continue
        with store.conn:
            store.conn.execute("DELETE FROM app_charts WHERE day = ? AND storefront = ? AND chart = ?", (day, cfg.storefront, chart))
            store.conn.executemany(
                "INSERT INTO app_charts(day, storefront, chart, rank, app_id, name, developer, released, url, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(day, cfg.storefront, chart, r["rank"], r["app_id"], r["name"], r["developer"], r["released"], r["url"], iso(now))
                 for r in rows])
        sorted_n = sum(1 for r in rows if (m := match(r, cfg.apps)) and m["tier"] != "unsorted")
        for r in rows:
            if (m := match(r, cfg.apps)) and m["tier"] == "unsorted":
                unsorted[r["app_id"]] = r["name"]
        notes.append(f"{chart} {len(rows)}, {sorted_n} AI")
    line = f"{cfg.storefront}: " + "; ".join(notes)
    if unsorted:
        line += "; not sorted: " + ", ".join(f"{n} [{i}]" for i, n in unsorted.items())
    return line


def match(row: dict, apps: list[ChartApp]) -> dict | None:
    """The hand list's entry for a chart row (by App Store ID; an entry without IDs by the start of the name's first
    part), or tier "unsorted" when only the name says AI, or None."""
    h = head(row["name"])
    for a in apps:
        if (row["app_id"] in a.ids) if a.ids else any(h.startswith(n) for n in a.names):
            return {"en": a.en, "maker": a.maker, "use": a.use, "tier": a.tier, "note": a.note}
    if AI_NAME.search(row["name"]):
        return {"en": "", "maker": "", "use": "", "tier": "unsorted", "note": ""}
    return None


def _rows(store: Store, day: str, storefront: str, chart: str) -> list[dict]:
    return [dict(r) for r in store.conn.execute(
        "SELECT * FROM app_charts WHERE day = ? AND storefront = ? AND chart = ? ORDER BY rank", (day, storefront, chart))]


def _ai(rows: list[dict], apps: list[ChartApp]) -> list[dict]:
    out = []
    for r in rows:
        if m := match(r, apps):
            out.append({**r, **m, "head": head(r["name"]), "use_label": USES.get(m["use"], "")})
    return out


def block(store: Store, settings: Settings) -> dict | None:
    """The AI edition's `app_charts`: the main chart's AI apps today with their moves over `move_days` (or since the
    first snapshot, before that many days are stored), new entrants and leavers, the count per use, the AI-native share
    of the chart with its trend over `trend_days`, and the second chart's AI apps."""
    cfg = settings.app_charts
    if not cfg.enabled or not cfg.charts:
        return None
    main = cfg.charts[0]
    days = [r["day"] for r in store.conn.execute(
        "SELECT DISTINCT day FROM app_charts WHERE storefront = ? AND chart = ? ORDER BY day", (cfg.storefront, main))]
    if not days:
        return None
    day = days[-1]
    rows = _rows(store, day, cfg.storefront, main)
    ai = _ai(rows, cfg.apps)
    target = (datetime.fromisoformat(day) - timedelta(days=cfg.move_days)).date().isoformat()
    before = [d for d in days if d <= target]
    since = before[-1] if before else (days[0] if len(days) > 1 else None)
    then = {}
    then_ai = []
    if since:
        then_rows = _rows(store, since, cfg.storefront, main)
        then = {r["app_id"]: r["rank"] for r in then_rows}
        then_ai = _ai(then_rows, cfg.apps)
    today_ids = {r["app_id"] for r in rows}
    for a in ai:
        a["was"] = then.get(a["app_id"])
        a["new"] = bool(since) and a["app_id"] not in then
    native = [a for a in ai if a["tier"] == "native"]
    uses = []
    for key, label in USES.items():
        hits = [a for a in native if a["use"] == key]
        if hits:
            uses.append({"key": key, "label": label, "count": len(hits), "best": hits[0]["rank"],
                         "apps": [a["en"] or a["head"] for a in hits]})
    since_trend = (datetime.fromisoformat(day) - timedelta(days=cfg.trend_days - 1)).date().isoformat()
    trend = []
    for d in (d for d in days if d >= since_trend):
        rs = _rows(store, d, cfg.storefront, main)
        if rs:
            n = sum(1 for a in _ai(rs, cfg.apps) if a["tier"] == "native")
            trend.append({"date": d, "value": round(100 * n / len(rs), 1)})
    second = None
    if len(cfg.charts) > 1:
        rs = _rows(store, day, cfg.storefront, cfg.charts[1])
        if rs:
            second = {"chart": cfg.charts[1], "label": CHARTS.get(cfg.charts[1], cfg.charts[1]), "size": len(rs),
                      "apps": _ai(rs, cfg.apps)}
    return {
        "day": day, "storefront": cfg.storefront, "chart": main, "label": CHARTS.get(main, main), "size": len(rows),
        "feed_url": FEED_URL, "apps": ai, "native": len(native), "branded": sum(1 for a in ai if a["tier"] == "branded"),
        "unsorted": sum(1 for a in ai if a["tier"] == "unsorted"),
        "share": round(len(native) / len(rows), 4) if rows else None, "trend": trend, "since": since,
        "new": [a for a in ai if a["new"]],
        "left": [{"head": a["head"], "en": a["en"], "was": a["rank"]} for a in then_ai if a["app_id"] not in today_ids],
        "uses": uses, "second": second,
    }
