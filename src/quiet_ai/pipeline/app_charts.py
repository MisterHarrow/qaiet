"""What China installs, for the AI desk: AI apps on Apple's App Store charts in China and the countries it is compared with.

From Apple's keyless marketing feed (rss.marketingtools.apple.com; robots.txt has no rules): the top free and top paid
iPhone apps, 100 rows at most, each with its App Store ID, name, developer and first release date. China gets both
charts, the countries in `compare` the first (top free). Category charts (Productivity, Photo & Video ...) come from
apps.apple.com's chart pages (robots.txt allows them; they are in Apple's own sitemaps): the first 25 apps of each chart
named, then the App Store IDs of ranks 26 to 200, so an app on the hand list is found that deep. One request per chart
(per category page) per publish (`qa data`), kept as a daily snapshot (app_charts), so rank moves need no other source.
Which apps are AI, what they are for and whether they are built around AI ("native") or are older apps that now lead
with AI in their name ("branded") comes from a hand-kept list (`app_charts.apps`, by App Store ID, the same in every
country). Every other app with a name on a chart is sorted once by Haiku (`sort_new`, Benjamin, 2026-12-22): only in
the daily publish (qa run), never in qa data or a deploy; the answers are kept in llm_cache by App Store ID and prompt
version, so an app is asked about once, and the page marks the model's sorting. The hand list always wins. An app the
model hasn't answered for yet that has AI in its name shows as not sorted yet. The figures are never labeled or part of
the sentiment index. A chart counts installs, not use, and iPhones only.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import logging

from pydantic import BaseModel

from quiet_ai.config import AppChartsSettings, ChartApp, Settings
from quiet_ai.http import FetchError, Http
from quiet_ai.llm.client import LLM, NO_THINKING, LLMUnavailable, load_prompt
from quiet_ai.store.db import Store, iso

log = logging.getLogger(__name__)
SORT_TASK = "app_sort"
TIERS = ("native", "branded", "none")

FEED_URL = "https://rss.marketingtools.apple.com/"
# What an app is for, in the order the page lists them.
USES = {
    "assistant": "Assistants", "office": "Office and agents", "creation": "Images and video", "drama": "AI drama",
    "companion": "Companions", "health": "Health", "education": "Learning", "recording": "Recording",
    "search": "Search and browser", "coding": "Coding", "music": "Music", "payments": "Payments", "other": "Other",
}
# Storefront names for the page; a code not listed shows in capitals.
PLACES = {
    "cn": "China", "us": "United States", "jp": "Japan", "kr": "South Korea", "in": "India", "br": "Brazil",
    "de": "Germany", "id": "Indonesia", "sa": "Saudi Arabia", "gb": "United Kingdom", "fr": "France", "mx": "Mexico",
    "tr": "Türkiye", "ae": "UAE", "ng": "Nigeria", "za": "South Africa", "vn": "Vietnam", "tw": "Taiwan",
    "hk": "Hong Kong", "sg": "Singapore", "eg": "Egypt", "ru": "Russia",
}
CHARTS = {"top-free": "free", "top-paid": "paid"}
# AI in an app's name: the Latin acronyms not inside a Latin word (Chinese characters may touch them; IA in Spanish,
# Portuguese and French, KI in German), or the terms in Chinese, Japanese, Korean and Arabic. 智能 alone is too wide
# (智能家居, 智能手表).
AI_NAME = re.compile(r"(?<![A-Za-z])(?:AI|Ai|IA|KI|GPT|Agent)(?![A-Za-z])|智能体|大模型|人工智能|人工知能|인공지능|الذكاء الاصطناعي")
_SERIALIZED = re.compile(r'<script[^>]*id="serialized-server-data"[^>]*>(.*?)</script>', re.S)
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


def parse_genre(body: bytes, storefront: str) -> dict[str, list[dict]]:
    """A category chart page's charts ({"top-free": rows, "top-paid": rows}), from the data the page carries for its
    own rendering: the first apps with name and developer, then the App Store IDs of the rest, in chart order."""
    m = _SERIALIZED.search(body.decode("utf-8", "replace"))
    if not m:
        return {}
    out = {}
    for page in json.loads(m.group(1)).get("data") or []:
        for seg in (page.get("data") or {}).get("segments") or []:
            chart, rows = seg.get("chart"), []
            if not chart:
                continue
            # Named apps carry their place ("ordinal"); the rest follow the last named place in order.
            for n, item in enumerate(i for shelf in seg.get("shelves") or [] for i in shelf.get("items") or []):
                if item.get("adamId") and item.get("title"):
                    rank = int(item["ordinal"]) if str(item.get("ordinal") or "").isdigit() else n + 1
                    rows.append({"rank": rank, "app_id": str(item["adamId"]), "name": str(item["title"]).strip(),
                                 "developer": item.get("developerName") or ""})
            after = int((seg.get("nextPage") or {}).get("highestOrdinal") or (rows[-1]["rank"] if rows else 0))
            for item in (seg.get("nextPage") or {}).get("remainingContent") or []:
                if item.get("id") and item.get("type", "apps") == "apps":
                    after += 1
                    rows.append({"rank": after, "app_id": str(item["id"]), "name": "", "developer": ""})
            seen, ranked = set(), []
            for r in rows:
                if r["app_id"] not in seen and r["rank"] not in {x["rank"] for x in ranked}:
                    seen.add(r["app_id"])
                    ranked.append({**r, "released": "", "url": f"https://apps.apple.com/{storefront}/app/id{r['app_id']}"})
            if ranked:
                out[chart] = ranked
    return out


def _save(store: Store, day: str, storefront: str, chart: str, rows: list[dict], now: datetime) -> None:
    with store.conn:
        store.conn.execute("DELETE FROM app_charts WHERE day = ? AND storefront = ? AND chart = ?", (day, storefront, chart))
        store.conn.executemany(
            "INSERT INTO app_charts(day, storefront, chart, rank, app_id, name, developer, released, url, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(day, storefront, chart, r["rank"], r["app_id"], r["name"], r["developer"], r["released"], r["url"], iso(now))
             for r in rows])


class _Sort(BaseModel):
    i: int
    tier: str
    use: str
    maker: str
    en: str


class _Sorts(BaseModel):
    items: list[_Sort]


def model_sorts(store: Store, cfg: AppChartsSettings) -> dict[str, dict]:
    """Haiku's answers so far, by App Store ID (llm_cache rows of the configured prompt version). Read without any
    model call, so qa data and a deploy use them too."""
    if not cfg.sort:
        return {}
    return {r["content_hash"]: json.loads(r["result"]) for r in store.conn.execute(
        "SELECT content_hash, result FROM llm_cache WHERE task = ? AND prompt_version = ?", (SORT_TASK, cfg.sort_prompt))}


def sort_new(store: Store, settings: Settings, llm: LLM) -> str:
    """Ask Haiku about every app with a name on a stored chart that neither the hand list nor an earlier answer
    sorts: `sort_batch` apps per call, each answered once. The daily publish only. Never raises; returns a line for
    the run log."""
    cfg = settings.app_charts
    if not cfg.enabled or not cfg.sort:
        return "off"
    known = model_sorts(store, cfg)
    todo: dict[str, dict] = {}
    for r in store.conn.execute(
            "SELECT app_id, name, developer, storefront FROM app_charts WHERE name != '' ORDER BY day DESC, storefront, chart, rank"):
        if r["app_id"] in known or r["app_id"] in todo:
            continue
        if _hand(dict(r), cfg.apps):
            continue
        todo[r["app_id"]] = dict(r)
    if not todo:
        return "nothing new"
    system = load_prompt(cfg.sort_prompt)
    model = settings.llm.item_model
    apps, done, ai, note = list(todo.values()), 0, 0, ""
    for start in range(0, len(apps), cfg.sort_batch):
        batch = apps[start : start + cfg.sort_batch]
        user = "\n".join(f"[{n}] {a['name']} | developer: {a['developer'] or 'unknown'} | storefront: {a['storefront']}"
                         for n, a in enumerate(batch))
        try:
            out = llm.parse(SORT_TASK, model, system, user, _Sorts, max_tokens=300 + 60 * len(batch), thinking=NO_THINKING)
        except LLMUnavailable as e:
            note = str(e)
            break
        except Exception as e:  # API errors: the rest wait for the next publish
            log.warning("app sorting batch failed: %s", e)
            note = f"LLM error: {type(e).__name__}"
            continue
        results = {}
        for t in out.items:
            if not 0 <= t.i < len(batch):
                continue
            a = batch[t.i]
            tier = t.tier if t.tier in TIERS else "none"
            results[a["app_id"]] = {
                "tier": tier, "use": t.use if t.use in USES and tier != "none" else "other",
                "maker": " ".join(t.maker.split())[:60], "en": " ".join(t.en.split())[:60], "name": a["name"]}
        llm.remember(SORT_TASK, cfg.sort_prompt, model, results)
        done += len(results)
        ai += sum(1 for r in results.values() if r["tier"] != "none")
    line = f"{done} of {len(apps)} new apps sorted, {ai} AI"
    return f"{line}; {note}" if note else line


def update(store: Store, http: Http, settings: Settings, now: datetime) -> str:
    """Fetch and store today's charts. Never raises: returns a line for the run log, naming apps with AI in their
    name that the hand list doesn't sort yet."""
    cfg = settings.app_charts
    if not cfg.enabled:
        return "off"
    day = now.astimezone(ZoneInfo(settings.site.timezone)).date().isoformat()
    notes: dict[str, list[str]] = {}
    unsorted: dict[str, str] = {}
    sorts = model_sorts(store, cfg)

    def keep(sf: str, label: str, rows: list[dict]) -> None:
        ai = [m for r in rows if (m := match(r, cfg.apps, sorts))]
        for r in rows:
            if (m := match(r, cfg.apps, sorts)) and m["tier"] == "unsorted":
                unsorted[r["app_id"]] = r["name"]
        notes.setdefault(sf, []).append(f"{label} {len(rows)}, {sum(1 for m in ai if m['tier'] != 'unsorted')} AI")

    jobs = [(cfg.storefront, c) for c in cfg.charts]
    if cfg.charts:
        jobs += [(sf, cfg.charts[0]) for sf in dict.fromkeys(cfg.compare) if sf != cfg.storefront]
    for sf, chart in jobs:
        url = cfg.url.format(storefront=sf, chart=chart, limit=cfg.limit)
        try:
            rows = parse(http.get(url, key=f"appcharts:{sf}:{chart}").content)
        except FetchError as e:
            notes.setdefault(sf, []).append(f"{chart} not updated ({e})")
            continue
        except Exception as e:  # a changed feed must not stop the publish
            notes.setdefault(sf, []).append(f"{chart} not updated ({type(e).__name__})")
            continue
        if not rows:
            notes.setdefault(sf, []).append(f"{chart} not updated (no rows)")
            continue
        _save(store, day, sf, chart, rows, now)
        keep(sf, chart, rows)
    for sf in dict.fromkeys(cfg.genre_storefronts):
        for g in cfg.genres:
            url = cfg.genre_url.format(storefront=sf, genre=g.id)
            try:
                charts = parse_genre(http.get(url, key=f"appcharts:{sf}:genre:{g.id}").content, sf)
            except FetchError as e:
                notes.setdefault(sf, []).append(f"{g.name} not updated ({e})")
                continue
            except Exception as e:  # a changed page must not stop the publish
                notes.setdefault(sf, []).append(f"{g.name} not updated ({type(e).__name__})")
                continue
            if not charts:
                notes.setdefault(sf, []).append(f"{g.name} not updated (no rows)")
                continue
            for chart, rows in charts.items():
                _save(store, day, sf, f"{g.id}/{chart}", rows, now)
            keep(sf, g.name, charts.get("top-free") or next(iter(charts.values())))
    line = " | ".join(f"{sf}: " + "; ".join(n) for sf, n in notes.items()) or "nothing to fetch"
    if unsorted:
        line += "; not sorted: " + ", ".join(f"{n} [{i}]" for i, n in unsorted.items())
    return line


def _hand(row: dict, apps: list[ChartApp]) -> ChartApp | None:
    """The hand list's entry for a chart row: by App Store ID, or for an entry without IDs by the start of the name's
    first part."""
    h = head(row["name"]) if row["name"] else ""
    for a in apps:
        if (row["app_id"] in a.ids) if a.ids else (h and any(h.startswith(n) for n in a.names)):
            return a
    return None


def match(row: dict, apps: list[ChartApp], sorts: dict[str, dict] | None = None) -> dict | None:
    """How a chart row is sorted: the hand list's entry (`by` "hand"), else the model's answer (`by` "model"; None
    when it found no AI), else tier "unsorted" when the name says AI, else None."""
    if a := _hand(row, apps):
        return {"en": a.en, "maker": a.maker, "use": a.use, "tier": a.tier, "note": a.note, "by": "hand", "known": ""}
    if (m := (sorts or {}).get(row["app_id"])) is not None:
        if m.get("tier") not in ("native", "branded"):
            return None
        return {"en": m.get("en") or "", "maker": m.get("maker") or "", "use": m.get("use") or "other", "tier": m["tier"],
                "note": "", "by": "model", "known": m.get("name") or ""}
    if row["name"] and AI_NAME.search(row["name"]):
        return {"en": "", "maker": "", "use": "", "tier": "unsorted", "note": "", "by": "", "known": ""}
    return None


def _rows(store: Store, day: str, storefront: str, chart: str) -> list[dict]:
    return [dict(r) for r in store.conn.execute(
        "SELECT * FROM app_charts WHERE day = ? AND storefront = ? AND chart = ? ORDER BY rank", (day, storefront, chart))]


def _ai(rows: list[dict], apps: list[ChartApp], sorts: dict[str, dict] | None = None) -> list[dict]:
    out = []
    for r in rows:
        if m := match(r, apps, sorts):
            name = r["name"] or m["known"] or m["en"]  # a category row past rank 25 has only its ID
            out.append({**r, **m, "head": head(name) if name else m["en"], "name": name,
                        "use_label": USES.get(m["use"], "")})
    return out


def _since(days: list[str], day: str, move_days: int) -> str | None:
    """The snapshot moves count from: the latest at least move_days before `day`, or the first one before that many
    days are stored (None with a single day)."""
    target = (datetime.fromisoformat(day) - timedelta(days=move_days)).date().isoformat()
    before = [d for d in days if d <= target]
    return before[-1] if before else (days[0] if len(days) > 1 else None)


def _view(store: Store, settings: Settings, storefront: str, chart: str, sorts: dict[str, dict] | None = None) -> dict | None:
    """One storefront's chart on its latest day: every row, its AI apps with their moves, and what left."""
    cfg = settings.app_charts
    days = [r["day"] for r in store.conn.execute(
        "SELECT DISTINCT day FROM app_charts WHERE storefront = ? AND chart = ? ORDER BY day", (storefront, chart))]
    if not days:
        return None
    day = days[-1]
    rows = _rows(store, day, storefront, chart)
    ai = _ai(rows, cfg.apps, sorts)
    since = _since(days, day, cfg.move_days)
    then_rows = _rows(store, since, storefront, chart) if since else []
    then = {r["app_id"]: r["rank"] for r in then_rows}
    today_ids = {r["app_id"] for r in rows}
    for a in ai:
        a["was"] = then.get(a["app_id"])
        a["new"] = bool(since) and a["app_id"] not in then
    native = [a for a in ai if a["tier"] == "native"]
    return {"days": days, "day": day, "rows": rows, "ai": ai, "native": native, "since": since,
            "left": [{"head": a["head"], "en": a["en"], "was": a["rank"]}
                     for a in _ai(then_rows, cfg.apps, sorts) if a["app_id"] not in today_ids]}


def _country(code: str, v: dict) -> dict:
    sorted_ai = [a for a in v["ai"] if a["tier"] != "unsorted"]
    top = (v["native"] or sorted_ai or [None])[0]
    return {
        "code": code, "name": PLACES.get(code, code.upper()), "day": v["day"], "size": len(v["rows"]),
        "native": len(v["native"]), "branded": sum(1 for a in v["ai"] if a["tier"] == "branded"),
        "unsorted": sum(1 for a in v["ai"] if a["tier"] == "unsorted"),
        "share": round(len(v["native"]) / len(v["rows"]), 4) if v["rows"] else None,
        "top": top, "since": v["since"], "new": [a for a in sorted_ai if a["new"]],
    }


def _label(a: dict) -> str:
    return a["en"] or a["head"]


def block(store: Store, settings: Settings) -> dict | None:
    """The AI edition's `app_charts`: the main chart's AI apps today with their moves over `move_days` (or since the
    first snapshot, before that many days are stored), new entrants and leavers, the count per use, the AI-native share
    of the chart with its trend over `trend_days`, and the second chart's AI apps. Then the comparison: each country's
    AI share and highest AI app, the apps on `many` or more countries' charts with their rank in each, the makers with
    the most chart places, and the category charts' AI apps."""
    cfg = settings.app_charts
    if not cfg.enabled or not cfg.charts:
        return None
    main = cfg.charts[0]
    sorts = model_sorts(store, cfg)
    v = _view(store, settings, cfg.storefront, main, sorts)
    if not v:
        return None
    day, rows, ai, native, since = v["day"], v["rows"], v["ai"], v["native"], v["since"]
    uses = []
    for key, label in USES.items():
        hits = [a for a in native if a["use"] == key]
        if hits:
            uses.append({"key": key, "label": label, "count": len(hits), "best": hits[0]["rank"],
                         "apps": [_label(a) for a in hits]})
    since_trend = (datetime.fromisoformat(day) - timedelta(days=cfg.trend_days - 1)).date().isoformat()
    trend = []
    for d in (d for d in v["days"] if d >= since_trend):
        rs = _rows(store, d, cfg.storefront, main)
        if rs:
            n = sum(1 for a in _ai(rs, cfg.apps, sorts) if a["tier"] == "native")
            trend.append({"date": d, "value": round(100 * n / len(rs), 1)})
    second = None
    if len(cfg.charts) > 1:
        rs = _rows(store, day, cfg.storefront, cfg.charts[1])
        if rs:
            second = {"chart": cfg.charts[1], "label": CHARTS.get(cfg.charts[1], cfg.charts[1]), "size": len(rs),
                      "apps": _ai(rs, cfg.apps, sorts)}

    # The comparison: the main storefront first, then the others in the order configured.
    views = {cfg.storefront: v}
    for sf in cfg.compare:
        if sf not in views and (cv := _view(store, settings, sf, main, sorts)):
            views[sf] = cv
    countries = [_country(sf, cv) for sf, cv in views.items()]
    across: dict[str, dict] = {}
    makers: dict[str, dict] = {}
    for sf, cv in views.items():
        for a in cv["ai"]:
            if a["tier"] == "unsorted":
                continue
            e = across.setdefault(a["app_id"], {
                "app_id": a["app_id"], "label": _label(a), "name": a["name"], "maker": a["maker"], "use_label": a["use_label"],
                "tier": a["tier"], "note": a["note"], "by": a["by"], "url": a["url"], "ranks": {}})
            e["ranks"][sf] = {"rank": a["rank"], "was": a["was"], "new": a["new"]}
            if a["maker"]:
                mk = makers.setdefault(a["maker"], {"maker": a["maker"], "apps": [], "countries": set(), "places": 0})
                if _label(a) not in mk["apps"]:
                    mk["apps"].append(_label(a))
                mk["countries"].add(sf)
                mk["places"] += 1
    many = sorted((e for e in across.values() if len(e["ranks"]) >= cfg.many),
                  key=lambda e: (-len(e["ranks"]), sorted(r["rank"] for r in e["ranks"].values())))
    for e in many:
        e["count"] = len(e["ranks"])
    maker_rows = sorted(({**m, "countries": len(m["countries"])} for m in makers.values()),
                        key=lambda m: (-m["places"], -m["countries"], m["maker"]))

    genres = []
    for g in cfg.genres:
        apps: dict[str, dict] = {}
        places, sizes, gday = [], {}, None
        for sf in dict.fromkeys(cfg.genre_storefronts):
            gv = _view(store, settings, sf, f"{g.id}/top-free", sorts)
            if not gv:
                continue
            places.append(sf)
            sizes[sf] = len(gv["rows"])
            gday = max(gday or gv["day"], gv["day"])
            for a in gv["ai"]:
                e = apps.setdefault(a["app_id"], {"app_id": a["app_id"], "label": _label(a), "name": a["name"], "maker": a["maker"],
                                                   "use_label": a["use_label"], "tier": a["tier"], "note": a["note"], "by": a["by"],
                                                   "url": a["url"], "ranks": {}})
                e["ranks"][sf] = {"rank": a["rank"], "was": a["was"], "new": a["new"]}
        if apps:
            genres.append({"id": g.id, "name": g.name, "day": gday, "places": places, "sizes": sizes,
                           "apps": sorted(apps.values(), key=lambda e: [e["ranks"].get(sf, {"rank": 999})["rank"] for sf in places])})

    return {
        "day": day, "storefront": cfg.storefront, "chart": main, "label": CHARTS.get(main, main), "size": len(rows),
        "feed_url": FEED_URL, "apps": ai, "native": len(native), "branded": sum(1 for a in ai if a["tier"] == "branded"),
        "unsorted": sum(1 for a in ai if a["tier"] == "unsorted"),
        "share": round(len(native) / len(rows), 4) if rows else None, "trend": trend, "since": since,
        "new": [a for a in ai if a["new"]], "left": v["left"], "uses": uses, "second": second,
        "countries": countries if len(countries) > 1 else [], "many": many if len(countries) > 1 else [],
        "many_min": cfg.many, "makers": maker_rows if len(countries) > 1 else [], "genres": genres,
        "places": {c["code"]: c["name"] for c in countries},
        "by_model": len({a["app_id"] for cv in views.values() for a in cv["ai"] if a["by"] == "model"}
                        | {a["app_id"] for a in (second or {}).get("apps", []) if a["by"] == "model"}
                        | {e["app_id"] for g in genres for e in g["apps"] if e["by"] == "model"}),
    }
