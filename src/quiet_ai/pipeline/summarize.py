"""Story summaries and the daily weather report, with Sonnet. Only the top stories are
summarized, and only again when they have grown since the last summary."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from quiet_ai.config import PeriodSettings, Settings, SourcesConfig
from quiet_ai.llm.client import LLM, LLMUnavailable, load_prompt
from quiet_ai.pipeline.edition import _stance_key, covered_hours, story_entry, story_members, weather_kind
from quiet_ai.pipeline.momentum import RisingItem, StoryScore
from quiet_ai.pipeline.stories import representative_title
from quiet_ai.store.db import Store, iso

log = logging.getLogger(__name__)
STANCE_WORD = {"-2": "strongly critical", "-1": "critical", "0": "neutral", "1": "positive", "2": "strongly positive",
               "unclear": "unclear", "unlabeled": "unlabeled"}


class Frame(BaseModel):
    frame: str          # how these outlets frame the story: a short verb phrase ("Report the ruling plainly")
    outlets: list[str]  # outlet names as given in the material


class StorySummary(BaseModel):
    headline: str
    track: Literal["technical", "political", "economic"]
    coverage: str | None
    frames: list[Frame]  # story_summary_v4: the coverage split as a list, each framing with its outlets
    builders: str | None


class StorySummaryV6(StorySummary):
    background: str | None  # story_summary_v6: what came before, one dated clause, for a story that has run for days


class Weather(BaseModel):
    sentence: str


@dataclass
class SummaryStats:
    summarized: int = 0
    unchanged: int = 0
    weather: bool = False
    notes: list[str] = field(default_factory=list)


def dated(summary_prompt: str) -> bool:
    """Whether a summary prompt reads the v5 material (story_summary_v5 and story_summary_desk_v2 on)."""
    return summary_prompt not in UNDATED_PROMPTS


UNDATED_PROMPTS = {"story_summary_v1", "story_summary_v2", "story_summary_v3", "story_summary_v4", "story_summary_desk_v1"}
# Prompts that read a long-running story as its latest headlines plus background (story_summary_v6, 2026-12-09), so
# the headline is what's new instead of how the story began (Nvidia's reinstated CEO led its card for a week).
RECENT_PROMPTS = {"story_summary_v6"}


def recent_split(store: Store, sources: SourcesConfig, story_ids: list[str], hours: float, background_days: int) -> dict | None:
    """A story that has run longer than `hours`, cut at `hours` before its newest press headline: each outlet's
    latest headline since then (`recent`, oldest first) and one earlier headline a day (`background`: the first day
    and the last `background_days` days before the cut). None for a story younger than that, or without press."""
    feeds = {f.id: f for f in sources.feeds}
    press = [m for m in story_members(store, story_ids) if m["kind"] in ("news", "newsletter") and m["published_at"]
             and not (m["kind"] == "newsletter" and feeds.get(m["source"]) and feeds[m["source"]].role == "digest")]
    if not press:
        return None
    newest = max(datetime.fromisoformat(m["published_at"]) for m in press)
    cut = newest - timedelta(hours=hours)
    if min(datetime.fromisoformat(m["published_at"]) for m in press) >= cut:
        return None
    recent: dict[str, dict] = {}
    for m in press:  # oldest first, so the last one an outlet filed wins
        if datetime.fromisoformat(m["published_at"]) >= cut:
            recent[m["source"]] = m
    earlier: dict[str, dict] = {}
    for m in press:
        if datetime.fromisoformat(m["published_at"]) < cut and (feeds.get(m["source"]) is None or feeds[m["source"]].llm):
            earlier.setdefault(m["published_at"][:10], m)  # each day's first headline whose text may go to a model
    days = sorted(earlier)
    keep = days[:1] + [d for d in days[-background_days:] if d != days[0]]
    return {"since": cut.isoformat(), "first": min(m["published_at"] for m in press)[:10], "newest": newest.isoformat(),
            "recent": sorted(recent.values(), key=lambda m: m["published_at"]), "background": [earlier[d] for d in keep],
            "typical": representative_title(store, story_ids[0], {f.id for f in sources.feeds if not f.llm})}  # the headline nearest the story's centre: its core event


def recent_material(entry: dict, split: dict, sources: SourcesConfig, max_headlines: int = 40, x: list[str] | None = None) -> str:
    """What Sonnet sees for a long-running story under story_summary_v6: the latest headlines (each outlet's latest
    since the cut, labeled, each stance its share when there are more than `max_headlines`), then the background, one
    headline a day. Outlets that opted out of AI input appear by name only, and never in the background."""
    feeds = {f.id: f for f in sources.feeds}
    names = {f.id: f.name for f in sources.feeds}
    countries = {f.id: f.country for f in sources.feeds} | {g.id: g.country for g in sources.gdelt_outlets}
    allowed = [m for m in split["recent"] if feeds.get(m["source"]) is None or feeds[m["source"]].llm]
    withheld = [names.get(m["source"], m["source"]) for m in split["recent"] if m not in allowed]
    groups: dict[str, list[dict]] = {}
    for m in allowed:
        groups.setdefault(_stance_key(m), []).append(m)
    group_list = list(groups.items())
    picked = sorted((m for st, items in group_list for m in items[-share(items, group_list, max_headlines):] if items),
                    key=lambda m: m["published_at"])
    lines = [f"Story covered by {entry['outlets']} outlets in {entry['countries']} countries; its first headline is from {split['first']}."]
    sample = f"; {len(picked)} of {len(allowed)} outlets shown, each stance in proportion" if len(picked) < len(allowed) else ""
    lines.append(f"Latest headlines, from {split['since'][:10]} to {split['newest'][:10]}, oldest first (one per outlet, its latest{sample}):")
    for m in picked:
        title = m["title"] + (f" (English: {m['title_en']})" if m["title_en"] and m["title_en"] != m["title"] else "")
        label = STANCE_WORD.get(_stance_key(m), _stance_key(m)) + (f", {m['frame']}" if m["frame"] else "")
        ev = (m["label"] or {}).get("evidence") or []
        ev_s = f'; evidence: "{ev[0]}"' if ev else ""
        lines.append(f"- {m['published_at'][:10]} {names.get(m['source'], m['source'])} ({countries.get(m['source']) or '?'}), {m['kind']}: {title} [{label}{ev_s}]")
    if withheld:
        lines.append(f"Also covered by (text withheld at the publisher's request): {', '.join(withheld)}")
    if split["background"]:
        lines.append("Background: earlier headlines on this story, one a day, oldest first. Use them only for the background field.")
        for m in split["background"]:
            title = m["title_en"] or m["title"]
            lines.append(f"- {m['published_at'][:10]} {names.get(m['source'], m['source'])}: {title}")
        if split.get("typical"):
            lines.append(f"The headline most typical of the whole story: {split['typical']}")
    return "\n".join(lines + builder_lines(entry, x))


def x_posts(store: Store, story_id: str, limit: int = 8) -> list[str]:
    """The story's X inbox posts for the summary material, oldest first: "@handle: text" (a story an X post started has
    no headlines, so these are all the model has to go on)."""
    rows = store.conn.execute(
        "SELECT author, title, title_en, summary FROM items WHERE story_id = ? AND source = 'x_inbox' AND relevant = 1 "
        "ORDER BY published_at, id LIMIT ?", (story_id, limit)).fetchall()
    out = []
    for r in rows:
        text = (r["summary"] or r["title"] or "")[:300]
        english = f" (English: {r['title_en']})" if r["title_en"] else ""
        out.append(f"@{r['author']}: {text}{english}")
    return out


def material(entry: dict, max_headlines: int = 40, with_dates: bool = False, x: list[str] | None = None) -> str:
    """What Sonnet sees for one story. Outlets that opted out of AI input appear by name only.
    `with_dates` (the v5 material) puts each headline's date first and lists them oldest first, so the
    model can tell what happened when instead of joining events from different days; and when a story
    has more outlets than `max_headlines`, each stance gets its share of them. Before, the groups were
    taken most critical first, so a big story's positive and neutral headlines never reached the model."""
    lines = [f"Story covered by {entry['outlets']} outlets in {entry['countries']} countries."]
    withheld = [c["outlet"] for g in entry["coverage"] for c in g["items"] if c["llm_opt_out"]]
    groups = [(g["stance"], [c for c in g["items"] if not c["llm_opt_out"]]) for g in entry["coverage"]]
    if with_dates:
        picked = [(s, c) for s, items in groups for c in items[:share(items, groups, max_headlines)]]
    else:
        picked = [(s, c) for s, items in groups for c in items][:max_headlines]
    if with_dates:
        days = sorted(d for _, c in picked if (d := (c.get("published_at") or "")[:10]))
        if days:
            span = days[0] if days[0] == days[-1] else f"{days[0]} to {days[-1]}"
            total = sum(len(i) for _, i in groups)
            sample = f"; {len(picked)} of {total} outlets shown, each stance in proportion" if len(picked) < total else ""
            lines.append(f"Headlines from {span}, oldest first (one per outlet, its first on the story{sample}).")
        picked.sort(key=lambda p: p[1].get("published_at") or "9999")
    for stance, c in picked:
        title = c["title"] + (f" (English: {c['title_en']})" if c["title_en"] and c["title_en"] != c["title"] else "")
        label = STANCE_WORD.get(stance, stance)
        if c["frame"]:
            label += f", {c['frame']}"
        ev = f'; evidence: "{c["evidence"][0]}"' if c["evidence"] else ""
        when = f"{(c.get('published_at') or '')[:10] or 'undated'} " if with_dates else ""
        lines.append(f"- {when}{c['outlet']} ({c['country'] or '?'}), {c['kind']}: {title} [{label}{ev}]")
    if withheld:
        lines.append(f"Also covered by (text withheld at the publisher's request): {', '.join(withheld)}")
    return "\n".join(lines + builder_lines(entry, x))


def builder_lines(entry: dict, x: list[str] | None = None) -> list[str]:
    """The builder signals at the end of a story's material."""
    lines = []
    b = entry["builders"]
    lines.append("Builder signals:")
    for h in b["hn"][:3]:
        lines.append(f"- Hacker News: {h['title']} ({h['points']} points, {h['comments']} comments)")
    for r in b["repos"][:5]:
        lines.append(f"- GitHub repo {r['title']} ({r['stars']} stars)")
    for m in b["models"][:5]:
        lines.append(f"- {m['source']}: {m['title']}")
    for p in b["papers"][:3]:
        lines.append(f"- Paper: {p['title']}")
    for o in b["official"][:2]:
        lines.append(f"- Official post ({o['source']}): {o['title']}")
    if b["social"]:
        lines.append(f"- {b['social']} posts on Bluesky / Hugging Face")
    for post in x or []:
        lines.append(f"- X post {post}")
    if not any((b["hn"], b["repos"], b["models"], b["papers"], b["social"], x)):
        lines.append("- none")
    return lines


def share(items: list, groups: list, cap: int) -> int:
    """How many of one stance group's headlines fit when `cap` are shared out by group size:
    at least one per group, rounded down, so the total never passes `cap` by more than the groups' count."""
    total = sum(len(i) for _, i in groups)
    if total <= cap:
        return len(items)
    return max(1, cap * len(items) // total) if items else 0


def needs_refresh(prev, entry: dict, a, summary_prompt: str | None = None, news_prompt: str | None = None) -> bool:
    """Re-summarize when the story grew by about 30%, gained about 20% more outlets, or its labels
    changed underneath the summary (new label prompt, or stance counts moved by 20% / at least 3)."""
    summary_prompt, news_prompt = summary_prompt or a.summary_prompt, news_prompt or a.news_prompt
    if prev["prompt_version"] != summary_prompt:
        return True
    grow_items = max(a.resummarize_new_items, math.ceil(prev["item_count"] * a.resummarize_growth))
    grow_outlets = max(1, math.ceil(prev["outlet_count"] * a.resummarize_growth * 2 / 3))
    if entry["items"] >= prev["item_count"] + grow_items or entry["outlets"] >= prev["outlet_count"] + grow_outlets:
        return True
    basis = json.loads(prev["data"]).get("basis") or {}
    if basis.get("news_prompt") != news_prompt:
        return True
    old = basis.get("stance") or {}
    # Half the L1 distance = how many labels changed bucket (each move counts out of one, into another).
    moved = sum(abs(entry["stance"].get(k, 0) - old.get(k, 0)) for k in set(old) | set(entry["stance"])) / 2
    return moved >= max(3, 0.2 * sum(old.values()))


def desk_line(settings: Settings, desk: str) -> str:
    """The first line of the material on desks other than AI (whose prompts were written for AI alone)."""
    d = settings.desk(desk)
    return f"Desk: {d.name}" + (f" ({d.subject})" if d.subject else "") + "\n"


def summarize_top(store: Store, settings: Settings, sources: SourcesConfig, llm: LLM, scores: list[StoryScore], now: datetime,
                  desk: str = "ai") -> SummaryStats:
    a = settings.analysis
    stats = SummaryStats()
    summary_prompt, news_prompt = settings.summary_prompt(desk), settings.news_prompt(desk)
    system = load_prompt(summary_prompt)
    head = desk_line(settings, desk) if desk != "ai" else ""
    for n, score in enumerate(scores[: a.summarize_top], 1):
        entry = story_entry(store, sources, score, n)
        prev = store.conn.execute("SELECT item_count, outlet_count, prompt_version, data FROM story_summaries WHERE story_id = ?", (score.story_id,)).fetchone()
        if prev and not needs_refresh(prev, entry, a, summary_prompt, news_prompt):
            stats.unchanged += 1
            continue
        x = x_posts(store, score.story_id)
        split = (recent_split(store, sources, score.members, a.recent_hours, a.background_days)
                 if summary_prompt in RECENT_PROMPTS else None)
        text = recent_material(entry, split, sources, x=x) if split else material(entry, with_dates=dated(summary_prompt), x=x)
        schema = StorySummaryV6 if summary_prompt in RECENT_PROMPTS else StorySummary
        try:
            out = llm.parse("story_summary", settings.llm.story_model, system, head + text, schema, max_tokens=2000, fallbacks=True)
        except LLMUnavailable as e:
            stats.notes.append(str(e))
            break
        except Exception as e:
            log.warning("summary failed for %s: %s", score.story_id, e)
            stats.notes.append(f"summary: {type(e).__name__}")
            continue
        data = out.model_dump()
        data["basis"] = {"news_prompt": news_prompt, "stance": entry["stance"]}  # what the summary was written from
        if split:  # the card's coverage then lists each outlet's latest headline, the ones the summary was written from
            data["recent_since"] = split["since"]
        with store.conn:
            store.conn.execute(
                "INSERT OR REPLACE INTO story_summaries(story_id, prompt_version, model, data, item_count, outlet_count, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (score.story_id, summary_prompt, settings.llm.story_model, json.dumps(data), entry["items"], entry["outlets"], iso(now)),
            )
        stats.summarized += 1
    return stats


# Weather prompts that get builder projects by name only; from weather_v5 on, each comes with its
# signal and what it is, so the line can name projects instead of a category ("agent tooling").
BARE_BUILDER_WEATHER = {"weather_v1", "weather_v2", "weather_v3", "weather_v4"}


def rising_detail(store: Store, r: RisingItem) -> str:
    """` (+412 stars/day): what it is`, from its builder label, else its own description."""
    row = store.conn.execute(
        "SELECT i.summary, l.data FROM items i LEFT JOIN item_labels l ON l.item_id = i.id WHERE i.id = ?", (r.item_id,)
    ).fetchone()
    what = None
    if row and row["data"]:
        what = json.loads(row["data"]).get("what")
    if not what and row and row["summary"]:
        what = " ".join(row["summary"].split())[:200]
    return (f" ({r.signal})" if r.signal else "") + (f": {what}" if what else "")


def weather(store: Store, settings: Settings, sources: SourcesConfig, llm: LLM, scores: list[StoryScore], rising: list[RisingItem], top: int,
            now: datetime, period: PeriodSettings | None = None, desk: str = "ai") -> SummaryStats:
    """One sentence per view: regenerated when the view's top 3 stories change, or when the
    rest of the top list changed and the line is older than `weather_min_hours`."""
    stats = SummaryStats()
    period = period or settings.site.periods[0]
    kind = weather_kind(period.key, desk)
    prompt = settings.weather_prompt(desk)
    top_ids = [s.story_id for s in scores[:top]]
    last = store.conn.execute("SELECT data, prompt_version, created_at FROM reports WHERE kind = ? ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
    if last and last["prompt_version"] == prompt:
        prev_ids = json.loads(last["data"]).get("story_ids") or []
        age_h = (now - datetime.fromisoformat(last["created_at"])).total_seconds() / 3600
        top3_same = set(prev_ids[:3]) == set(top_ids[:3])
        if prev_ids == top_ids or (top3_same and age_h < settings.analysis.weather_min_hours):
            return stats
    if not top_ids:
        return stats
    lines = ([desk_line(settings, desk).strip()] if desk != "ai" else []) + [f"Period: the last {period.label}."]
    covered = covered_hours(store, now)
    if covered is not None and covered < period.hours:
        span = "about the last day" if covered < 36 else f"about the last {covered / 24:.0f} days"
        lines.append(f"Data covers only {span} of this period (collection started recently).")
    lines.append("Top stories:")
    for n, s in enumerate(scores[:top], 1):
        e = story_entry(store, sources, s, n)
        lines.append(f"- {e['headline']} [{e['track'] or 'unknown angle'}; {e['outlets']} outlets]")
    if settings.desk(desk).builders:
        lines.append("Rising builder projects:")
        detailed = prompt not in BARE_BUILDER_WEATHER
        for r in rising[:10]:
            lines.append(f"- {r.kind}: {r.title}" + (rising_detail(store, r) if detailed else ""))
    try:
        out = llm.parse("weather", settings.llm.story_model, load_prompt(prompt), "\n".join(lines), Weather, max_tokens=600, fallbacks=True)
    except LLMUnavailable as e:
        stats.notes.append(str(e))
        return stats
    except Exception as e:
        stats.notes.append(f"weather: {type(e).__name__}")
        return stats
    with store.conn:
        store.conn.execute(
            "INSERT INTO reports(kind, prompt_version, model, data, created_at) VALUES (?, ?, ?, ?, ?)",
            (kind, prompt, settings.llm.story_model, json.dumps({"sentence": out.sentence, "story_ids": top_ids}), iso(now)),
        )
    stats.weather = True
    return stats
