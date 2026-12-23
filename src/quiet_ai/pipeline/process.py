"""The M2 chain: relevance -> embed -> cluster."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from quiet_ai.config import ROOT, Settings, SourcesConfig
from quiet_ai.llm.client import LLM
from quiet_ai.pipeline import app_charts, classify, cluster, edition, embed, energy_data, food_data, gap, gpu_prices, harnesses, model_prices, momentum, narratives, relevance, sentiment, summarize
from quiet_ai.regions import REGIONS
from quiet_ai.store.db import Store, iso


@dataclass
class ClusterRun:
    relevance: relevance.RelevanceStats
    embedded: int
    cluster: cluster.ClusterStats
    embedder: str


def default_embedder(settings: Settings, offline: bool = False) -> embed.Embedder:
    """The configured model; in offline mode only if it is already downloaded."""
    cache = ROOT / settings.embed.cache_dir
    downloaded = cache.exists() and any(settings.embed.model.split("/")[-1].lower() in p.name.lower() for p in cache.iterdir())
    if offline and not downloaded:
        return embed.HashEmbedder()
    return embed.FastEmbedder(settings.embed)


def run_cluster(store: Store, settings: Settings, sources: SourcesConfig, now: datetime, llm: LLM | None, embedder: embed.Embedder) -> ClusterRun:
    since = iso(now - timedelta(hours=settings.cluster.window_hours))
    rstats = relevance.run(store, settings, sources, llm, since)
    n = embed.embed_pending(store, embedder, since, settings.embed.summary_chars, now)
    cstats = cluster.run(store, embedder.name, settings.cluster, now)
    embed.prune(store, now, settings.embed.keep_days)
    return ClusterRun(rstats, n, cstats, embedder.name)


@dataclass
class PeriodView:
    period: object
    scores: list[momentum.StoryScore]
    rising: list[momentum.RisingItem]


@dataclass
class AnalysisRun:
    views: dict[str, PeriodView]  # the first desk's (AI's) views
    desk_views: dict[str, dict[str, PeriodView]]  # desk -> its views
    news: classify.LabelStats
    builders: classify.LabelStats
    summaries: summarize.SummaryStats
    weather: summarize.SummaryStats
    notes: list[str]

    @property
    def front(self) -> PeriodView:
        return next(iter(self.views.values()))

    @property
    def scores(self) -> list[momentum.StoryScore]:
        return self.front.scores

    @property
    def rising(self) -> list[momentum.RisingItem]:
        return self.front.rising


def period_views(store: Store, settings: Settings, sources: SourcesConfig, now: datetime, desk: str = "ai") -> dict[str, PeriodView]:
    """One desk's views. Rising (builder listings) belongs to the desks with builders: AI."""
    builders = settings.desk(desk).builders if any(d.key == desk for d in settings.desks) else desk == "ai"
    return {
        p.key: PeriodView(p, momentum.score_stories(store, settings, sources, now, p, desk),
                          momentum.rising(store, settings, now, p.hours) if builders else [])
        for p in settings.site.periods
    }


def all_views(store: Store, settings: Settings, sources: SourcesConfig, now: datetime) -> dict[str, dict[str, PeriodView]]:
    return {d.key: period_views(store, settings, sources, now, d.key) for d in settings.active_desks}


def run_analysis(store: Store, settings: Settings, sources: SourcesConfig, now: datetime, llm: LLM | None) -> AnalysisRun:
    """Labels (Haiku), then for every view (24 hours, 7 days, ...): ranking, Rising, summaries
    of its top stories and its weather line (Sonnet). Without an LLM, or once the budget is
    spent, the LLM steps are skipped and everything else still runs."""
    a = settings.analysis
    since = iso(now - timedelta(hours=settings.cluster.window_hours))
    use_llm = llm is not None and llm.available
    notes = [] if use_llm else ["no ANTHROPIC_API_KEY: no labels, summaries or weather this run"]
    news = classify.label_news(store, settings, sources, llm, since) if use_llm else classify.LabelStats()
    for d in settings.active_desks:
        sentiment.compute(store, settings, now, sentiment.waiting(sources), d.key)
    desk_views = all_views(store, settings, sources, now)  # after labels: merging uses their names
    views = desk_views[settings.active_desks[0].key]
    builder_ids: list[str] = []
    for v in views.values():
        builder_ids += [r.item_id for r in v.rising]
        members = [sid for s in v.scores[: a.summarize_top] for sid in s.members]
        if members:
            builder_ids += [r["id"] for r in store.conn.execute(
                f"SELECT id FROM items WHERE story_id IN ({','.join('?' * len(members))}) AND kind IN ('repo','model','dataset','space','paper')",
                members,
            )]
    builders = classify.label_builders(store, settings, llm, list(dict.fromkeys(builder_ids))) if use_llm else classify.LabelStats()
    sums, wx = summarize.SummaryStats(), summarize.SummaryStats()
    if use_llm:
        for desk, dviews in desk_views.items():
            for v in dviews.values():
                st = summarize.summarize_top(store, settings, sources, llm, v.scores, now, desk)
                sums.summarized += st.summarized
                sums.unchanged += st.unchanged
                sums.notes += [n for n in st.notes if n not in sums.notes]
                w = summarize.weather(store, settings, sources, llm, v.scores, v.rising, a.top_stories, now, v.period, desk)
                wx.weather = wx.weather or w.weather
                wx.notes += [n for n in w.notes if n not in wx.notes]
    for st in (news, builders, sums, wx):
        notes += [n for n in st.notes if n not in notes]
    return AnalysisRun(views, desk_views, news, builders, sums, wx, notes)


def build_all_editions(store: Store, settings: Settings, sources: SourcesConfig, now: datetime,
                       desk_views: dict[str, dict[str, PeriodView]] | None = None, narr: dict[str, list[dict]] | None = None) -> dict[str, list[dict]]:
    """Every desk's editions: desk -> one edition per view (in display order)."""
    desk_views = desk_views or {}
    narr = narr or {}
    return {d.key: build_editions(store, settings, sources, now, desk_views.get(d.key), narr.get(d.key), d.key) for d in settings.active_desks}


def all_narratives(store: Store, settings: Settings, sources: SourcesConfig, now: datetime) -> dict[str, list[dict]]:
    return {d.key: narratives.detect(store, settings, sources, now, d.key) for d in settings.active_desks}


def build_editions(store: Store, settings: Settings, sources: SourcesConfig, now: datetime, views: dict[str, PeriodView] | None = None,
                   narr: list[dict] | None = None, desk: str = "ai") -> list[dict]:
    """One desk's editions, one per view, with The gap (desks with builders), the desk's sentiment index for that
    period and its ongoing narratives."""
    import math

    views = views or period_views(store, settings, sources, now, desk)
    builders = settings.desk(desk).builders if any(d.key == desk for d in settings.desks) else desk == "ai"
    hist = sentiment.history(store, desk=desk)
    view_days = {k: max(1, math.ceil(v.period.hours / 24)) for k, v in views.items()}
    # The index per region and per country, for the story filter by place (app.js swaps the line's figures).
    outlet_country = {f.id: f.country for f in sources.feeds} | {g.id: g.country for g in sources.gdelt_outlets}
    places = dict(REGIONS) | {c: [c] for _, codes in REGIONS for c in codes}
    days_all = [p["date"] for p in hist.get("all") or []]
    by_place = (sentiment.by_place(store, settings, outlet_country, places, days_all[-max(view_days.values()):][0], sentiment.waiting(sources), desk)
                if days_all else {})
    narr = narratives.detect(store, settings, sources, now, desk) if narr is None else narr
    ongoing = [narratives.compact(n) for n in narr if n["ongoing"]][: settings.narratives.front_max]
    member_of = narratives.by_story(narr)
    since = narratives.tracked_since(store, settings)
    energy_block = energy_data.block(store, settings, now) if desk == settings.energy_data.desk else None
    food_block = food_data.block(store, settings) if desk == settings.food_data.desk else None
    prices_block = model_prices.block(store, settings) if desk == "ai" else None
    gpu_block = gpu_prices.block(store, settings) if desk == "ai" else None
    harness_block = harnesses.block(store, settings) if desk == "ai" else None
    chart_block = app_charts.block(store, settings) if desk == "ai" else None
    rising_all = edition.rising_views(store, sources, [(v.period, v.rising) for v in views.values()], now) if builders else []
    out = []
    for v in views.values():
        ed = edition.build(store, settings, sources, v.scores, v.rising, now, settings.analysis.top_stories, v.period, desk)
        ed["narratives"] = {"min_days": settings.narratives.min_days, "total": len(narr), "items": ongoing, "since": since}
        for st, sc in zip(ed["stories"], v.scores):  # which narrative a story (or a merged group) is part of
            st["narrative"] = next((member_of[m] for m in sc.members if m in member_of), None)
        ed["gap"] = gap.compute(store, settings, sources, v.scores) if builders else {}
        if rising_all:
            ed["rising_views"] = rising_all
        if desk == settings.energy_data.desk:
            ed["energy_data"] = energy_block
        if desk == settings.food_data.desk:
            ed["food_data"] = food_block
        if prices_block:
            ed["model_prices"] = prices_block
        if gpu_block:
            ed["gpu_prices"] = gpu_block
        if harness_block:
            ed["harnesses"] = harness_block
        if chart_block:
            ed["app_charts"] = chart_block
        days = view_days[v.period.key]
        values = sentiment.period_value(hist, days)
        latest = hist["all"][-1]["date"] if hist.get("all") else None
        ed["sentiment"] = {"values": values, "words": sentiment.describe(values.get("all")), "days": days, "latest": latest,
                           "outlets": hist["all"][-1]["outlets"] if hist.get("all") else None,
                           "places": {k: sentiment.place_value(daily, days_all[-days:]) for k, daily in by_place.items()},
                           "min_outlets": settings.sentiment.min_outlets}
        out.append(ed)
    return out
