"""The AI desk's "What China installs": AI apps on Apple's App Store charts, sorted by a hand-kept list."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
from typer.testing import CliRunner

from quiet_ai.cli import app
from quiet_ai.config import ChartApp, ChartGenre, LLMSettings, ModelPrice
from quiet_ai.llm.client import LLM
from quiet_ai.http import Http
from quiet_ai.pipeline import app_charts
from quiet_ai.store.db import Store

NOW = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
APPS = [
    ChartApp(ids=["1"], en="Qwen", maker="Alibaba", use="assistant"),
    ChartApp(ids=["2"], en="Doubao", maker="ByteDance", use="assistant"),
    ChartApp(ids=["3"], en="Jimeng", maker="ByteDance", use="creation"),
    ChartApp(names=["元宝"], en="Yuanbao", maker="Tencent", use="assistant"),
    ChartApp(ids=["9"], en="Baidu", maker="Baidu", use="search", tier="branded"),
]
FREE = [("1", "千问 - 阿里AI助手"), ("50", "抖音商城-下单返积分"), ("2", "豆包 - 生活工作 AI 助手"), ("9", "百度-AI智能搜索"),
        ("10", "百度网盘"), ("77", "元宝 - 腾讯AI助手"), ("88", "Lumo - AI 记账")]
PAID = [("60", "小耳 - Watch全天录音智能体"), ("61", "Procreate Pocket")]


def feed(rows):
    return {"feed": {"title": "免费 App 排行", "country": "cn", "results": [
        {"id": i, "name": n, "artistName": "Dev", "releaseDate": "2025-01-01", "kind": "apps",
         "url": f"https://apps.apple.com/cn/app/id{i}"} for i, n in rows]}}


def http(settings, free=FREE, paid=PAID, status=200, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="# no rules\n")
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json=feed(paid if "top-paid" in request.url.path else free))

    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def configured(settings):
    """China only, with the test hand list (settings.yaml also compares other countries and categories)."""
    settings.app_charts.apps = APPS
    settings.app_charts.compare, settings.app_charts.genres, settings.app_charts.genre_storefronts = [], [], []
    return settings


def test_head_and_ai_names():
    assert app_charts.head("千问 - 阿里AI助手") == "千问"
    assert app_charts.head("夸克-AI旗舰应用") == "夸克"
    assert app_charts.head("CLIFF: AI Drama") == "CLIFF: AI Drama"  # a Latin colon with no space before it stays
    assert app_charts.head("小耳 - Watch全天录音智能体（原饭耳App") == "小耳"
    assert app_charts.head("美图秀秀:视频/图片") == "美图秀秀"
    assert app_charts.AI_NAME.search("Auday - Watch全天AI录音")  # AI touching Chinese characters
    assert not app_charts.AI_NAME.search("FAIRY 相机") and not app_charts.AI_NAME.search("智能家居")


def test_match_by_id_then_by_name_then_by_ai_in_the_name():
    row = lambda i, n: {"app_id": i, "name": n}  # noqa: E731
    assert app_charts.match(row("1", "千问 - 阿里AI助手"), APPS)["en"] == "Qwen"
    assert app_charts.match(row("77", "元宝 - 腾讯AI助手"), APPS)["maker"] == "Tencent"  # no ID yet: by name
    assert app_charts.match(row("10", "百度网盘"), APPS) is None  # Baidu has an ID, so its name doesn't catch the cloud drive
    assert app_charts.match(row("88", "Lumo - AI 记账"), APPS)["tier"] == "unsorted"
    assert app_charts.match(row("50", "抖音商城-下单返积分"), APPS) is None


def test_update_stores_both_charts_and_names_unsorted_apps(settings):
    store, seen = Store(":memory:"), []
    note = app_charts.update(store, http(configured(settings), seen=seen), settings, NOW)
    assert note == "cn: top-free 7, 4 AI; top-paid 2, 0 AI; not sorted: Lumo - AI 记账 [88], 小耳 - Watch全天录音智能体 [60]"
    assert {r.url.host for r in seen} == {"rss.marketingtools.apple.com"}
    assert [r.url.path for r in seen if r.url.path != "/robots.txt"] == [
        "/api/v2/cn/apps/top-free/100/apps.json", "/api/v2/cn/apps/top-paid/100/apps.json"]
    r = store.conn.execute("SELECT * FROM app_charts WHERE chart = 'top-free' AND rank = 3").fetchone()
    assert (r["day"], r["app_id"], r["name"], r["released"]) == ("2026-12-20", "2", "豆包 - 生活工作 AI 助手", "2025-01-01")
    # A second fetch the same day replaces that day's chart.
    app_charts.update(store, http(settings, free=FREE[:3]), settings, NOW + timedelta(hours=2))
    assert store.conn.execute("SELECT COUNT(*) FROM app_charts WHERE chart = 'top-free'").fetchone()[0] == 3


def test_a_failed_feed_keeps_what_was_stored(settings):
    store = Store(":memory:")
    configured(settings)
    assert app_charts.update(store, http(settings, status=503), settings, NOW).startswith("cn: top-free not updated")
    assert app_charts.block(store, settings) is None
    assert app_charts.update(store, http(settings, free=[]), settings, NOW).startswith("cn: top-free not updated (no rows)")
    settings.app_charts.enabled = False
    assert app_charts.update(store, http(settings), settings, NOW) == "off"


def test_block_first_day_has_no_moves(settings):
    store = Store(":memory:")
    app_charts.update(store, http(configured(settings)), settings, NOW)
    b = app_charts.block(store, settings)
    assert (b["day"], b["size"], b["native"], b["branded"], b["unsorted"]) == ("2026-12-20", 7, 3, 1, 1)
    assert [(a["rank"], a["head"], a["tier"]) for a in b["apps"]] == [
        (1, "千问", "native"), (3, "豆包", "native"), (4, "百度", "branded"), (6, "元宝", "native"), (7, "Lumo", "unsorted")]
    assert b["share"] == round(3 / 7, 4) and b["trend"] == [{"date": "2026-12-20", "value": 42.9}]
    assert b["uses"] == [{"key": "assistant", "label": "Assistants", "count": 3, "best": 1, "apps": ["Qwen", "Doubao", "Yuanbao"]}]
    assert b["since"] is None and b["new"] == [] and b["left"] == [] and all(a["was"] is None for a in b["apps"])
    assert b["second"]["label"] == "paid" and [a["head"] for a in b["second"]["apps"]] == ["小耳"]


def test_block_moves_new_entrants_and_leavers(settings):
    store = Store(":memory:")
    configured(settings)
    first = [("2", "豆包 - 生活工作 AI 助手"), ("1", "千问 - 阿里AI助手"), ("3", "即梦AI - 图片和视频"), ("50", "抖音商城")]
    app_charts.update(store, http(settings, free=first), settings, NOW - timedelta(days=9))
    app_charts.update(store, http(settings, free=first[::-1]), settings, NOW - timedelta(days=3))
    app_charts.update(store, http(settings), settings, NOW)
    b = app_charts.block(store, settings)
    assert b["since"] == "2026-12-11"  # the latest snapshot at least move_days (7) before today
    by = {a["head"]: a for a in b["apps"]}
    assert (by["千问"]["was"], by["豆包"]["was"], by["元宝"]["new"], by["千问"]["new"]) == (2, 1, True, False)
    assert b["left"] == [{"head": "即梦AI", "en": "Jimeng", "was": 3}]
    assert [t["date"] for t in b["trend"]] == ["2026-12-11", "2026-12-17", "2026-12-20"]
    # With fewer days stored than move_days, moves count from the first snapshot.
    settings.app_charts.move_days = 30
    assert app_charts.block(store, settings)["since"] == "2026-12-11"


def test_dry_run_build_shows_the_section_on_the_ai_desk_only(tmp_path):
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    front = (tmp_path / "index.html").read_text()
    assert '<h2 id="ac-h">What China installs</h2>' in front and "千问" in front and "Qwen" in front
    assert "Against 8 other countries" in front and "Saudi Arabia" in front and "Productivity:" in front
    for desk in ("energy", "biotech"):
        assert "ac-h" not in (tmp_path / desk / "index.html").read_text()
    assert "App Store charts" in (tmp_path / "about" / "index.html").read_text()


# Step 2 (2026-12-22): other countries' top free charts and category charts.

def genre_page(named, rest, chart="top-free"):
    """An App Store category chart page as apps.apple.com serves it: the data it renders from, in a script tag."""
    import json

    seg = {"chart": chart, "shelves": [{"items": [
        {"adamId": i, "title": n, "developerName": "Dev", "ordinal": str(k + 1)} for k, (i, n) in enumerate(named)]}],
        "nextPage": {"highestOrdinal": len(named), "remainingContent": [{"id": i, "type": "apps"} for i in rest]}}
    data = {"data": [{"intent": {}, "data": {"segments": [seg, {**seg, "chart": "top-paid", "shelves": [], "nextPage": {}}]}}]}
    return ('<html><body><script type="application/json" id="serialized-server-data">'
            + json.dumps(data, ensure_ascii=False) + "</script></body></html>").encode()


WORLD = {"us": [("1", "Qwen: AI"), ("40", "ChatGPT"), ("2", "Doubao"), ("41", "Seekee: Pesquisa IA")],
         "jp": [("40", "ChatGPT"), ("2", "Doubao"), ("50", "LINE")]}


def world_http(settings, world=WORLD, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="# no rules\n")
        if request.url.host == "apps.apple.com":
            return httpx.Response(200, content=genre_page([("2", "豆包 - AI 助手"), ("70", "百度网盘")], ["90", "1"]),
                                  headers={"content-type": "text/html"})
        sf = request.url.path.split("/")[3]
        if sf == "cn":
            return httpx.Response(200, json=feed(PAID if "top-paid" in request.url.path else FREE))
        return httpx.Response(200, json=feed(world[sf]))

    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def worldwide(settings):
    configured(settings)
    settings.app_charts.apps = APPS + [ChartApp(ids=["40"], en="ChatGPT", maker="OpenAI", use="assistant")]
    settings.app_charts.compare = ["us", "jp"]
    settings.app_charts.genres = [ChartGenre(id="6007", name="Productivity")]
    settings.app_charts.genre_storefronts = ["cn"]
    settings.app_charts.many = 2
    return settings


def test_parse_genre_ranks_named_apps_then_the_ids_after_them():
    charts = app_charts.parse_genre(genre_page([("2", "豆包"), ("70", "百度网盘")], ["90", "2", "1"]), "cn")
    assert [(r["rank"], r["app_id"], r["name"]) for r in charts["top-free"]] == [
        (1, "2", "豆包"), (2, "70", "百度网盘"), (3, "90", ""), (5, "1", "")]  # an ID seen twice counts once, its place stays
    assert charts["top-free"][2]["url"] == "https://apps.apple.com/cn/app/id90"
    assert "top-paid" not in charts  # an empty chart is left out
    assert app_charts.parse_genre(b"<html>no data</html>", "cn") == {}


def test_ai_names_in_other_languages():
    for name in ("Seekee: Pesquisa IA", "KI-Assistent", "Ai Photo Editor", "인공지능 비서", "مساعد الذكاء الاصطناعي"):
        assert app_charts.AI_NAME.search(name), name
    for name in ("KIKO Milano", "Kia Connect", "Tiara", "Aidea"):
        assert not app_charts.AI_NAME.search(name), name


def test_update_fetches_every_country_and_category(settings):
    store, seen = Store(":memory:"), []
    note = app_charts.update(store, world_http(worldwide(settings), seen=seen), settings, NOW)
    assert note.startswith("cn: top-free 7, 4 AI; top-paid 2, 0 AI; Productivity 4, 2 AI | us: top-free 4, 3 AI | jp: top-free 3, 2 AI")
    assert "Seekee: Pesquisa IA [41]" in note  # AI in a Portuguese name: not sorted yet
    paths = [f"{r.url.host}{r.url.path}" for r in seen if r.url.path != "/robots.txt"]
    assert paths == ["rss.marketingtools.apple.com/api/v2/cn/apps/top-free/100/apps.json",
                     "rss.marketingtools.apple.com/api/v2/cn/apps/top-paid/100/apps.json",
                     "rss.marketingtools.apple.com/api/v2/us/apps/top-free/100/apps.json",
                     "rss.marketingtools.apple.com/api/v2/jp/apps/top-free/100/apps.json",
                     "apps.apple.com/cn/iphone/charts/6007"]
    charts = {r[0] for r in store.conn.execute("SELECT DISTINCT storefront || ':' || chart FROM app_charts")}
    assert charts == {"cn:top-free", "cn:top-paid", "us:top-free", "jp:top-free", "cn:6007/top-free"}  # its paid chart was empty


def test_block_compares_countries(settings):
    store = Store(":memory:")
    worldwide(settings)
    app_charts.update(store, world_http(settings, world={"us": WORLD["us"], "jp": [("50", "LINE"), ("2", "Doubao")]}),
                      settings, NOW - timedelta(days=7))
    app_charts.update(store, world_http(settings), settings, NOW)
    b = app_charts.block(store, settings)
    by = {c["code"]: c for c in b["countries"]}
    assert [c["code"] for c in b["countries"]] == ["cn", "us", "jp"] and by["jp"]["name"] == "Japan"
    assert (by["us"]["native"], by["us"]["unsorted"], by["us"]["share"], by["us"]["top"]["en"]) == (3, 1, 0.75, "Qwen")
    assert [a["en"] for a in by["jp"]["new"]] == ["ChatGPT"] and by["jp"]["since"] == "2026-12-13"
    # On two or more charts: Doubao (cn, us, jp), Qwen (cn, us), ChatGPT (us, jp); most countries first.
    assert [(e["label"], e["count"]) for e in b["many"]] == [("Doubao", 3), ("Qwen", 2), ("ChatGPT", 2)]
    doubao = b["many"][0]["ranks"]
    assert (doubao["cn"]["rank"], doubao["jp"]["rank"], doubao["jp"]["was"]) == (3, 2, 2)
    assert [(m["maker"], m["places"], m["countries"]) for m in b["makers"]][:2] == [("ByteDance", 3, 3), ("Alibaba", 2, 2)]
    g = b["genres"][0]
    assert (g["name"], g["places"], g["sizes"]) == ("Productivity", ["cn"], {"cn": 4})
    # Rank 4 is an ID only, found because the hand list knows it; its name comes from the list.
    assert [(e["label"], e["ranks"]["cn"]["rank"]) for e in g["apps"]] == [("Doubao", 1), ("Qwen", 4)]
    # Without other countries there is no comparison.
    settings.app_charts.compare = []
    assert app_charts.block(store, settings)["countries"] == []


class FakeHaiku:
    """Answers app sorting: Lumo and 小耳 are AI, everything else isn't. Records each call's user message."""

    AI = {"Lumo": ("native", "other", "Lumo Labs", ""), "小耳": ("native", "recording", "", "Xiao'er")}

    def __init__(self):
        self.users = []
        self.messages = SimpleNamespace(parse=self._parse)

    def _parse(self, **kw):
        user = kw["messages"][0]["content"]
        self.users.append(user)
        items = []
        for n, name in re.findall(r"^\[(\d+)\] (.*?) \|", user, re.M):
            tier, use, maker, en = next((v for k, v in self.AI.items() if name.startswith(k)), ("none", "other", "", ""))
            items.append({"i": int(n), "tier": tier, "use": use, "maker": maker, "en": en})
        usage = SimpleNamespace(input_tokens=400, output_tokens=200, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        fmt = kw["output_format"]
        return SimpleNamespace(parsed_output=fmt.model_validate({"items": items}), usage=usage, stop_reason="end_turn", model=kw["model"])


def haiku(store, client, budget=30.0):
    return LLM(LLMSettings(monthly_budget_usd=budget, prices={"claude-haiku-5-5": ModelPrice(input=0.1, output=0.5)}),
               store, "run", client=client)


def test_sort_new_asks_once_about_each_app_the_hand_list_does_not_know(settings):
    store, fake = Store(":memory:"), FakeHaiku()
    app_charts.update(store, http(configured(settings)), settings, NOW)
    assert app_charts.sort_new(store, settings, haiku(store, fake)) == "5 of 5 new apps sorted, 2 AI"
    asked = re.findall(r"^\[\d+\] (.*?) \|", fake.users[0], re.M)
    # Not the hand list's apps (by ID, or 元宝 by name); the developer and storefront go with each name.
    assert sorted(asked) == sorted(["抖音商城-下单返积分", "百度网盘", "Lumo - AI 记账", "小耳 - Watch全天录音智能体", "Procreate Pocket"])
    assert "| developer: Dev | storefront: cn" in fake.users[0]
    assert store.conn.execute("SELECT COUNT(*) FROM llm_calls WHERE task = 'app_sort'").fetchone()[0] == 1
    # Asked once: a second publish has nothing to ask.
    assert app_charts.sort_new(store, settings, haiku(store, fake)) == "nothing new" and len(fake.users) == 1
    # The run log no longer names them, and the page shows the model's sorting, marked.
    assert "not sorted" not in app_charts.update(store, http(settings), settings, NOW)
    b = app_charts.block(store, settings)
    lumo = next(a for a in b["apps"] if a["app_id"] == "88")
    assert (lumo["tier"], lumo["maker"], lumo["by"], b["unsorted"], b["native"]) == ("native", "Lumo Labs", "model", 0, 4)
    assert next(a for a in b["apps"] if a["app_id"] == "1")["by"] == "hand"
    assert [(a["head"], a["en"], a["use_label"]) for a in b["second"]["apps"]] == [("小耳", "Xiao'er", "Recording")]
    assert b["by_model"] == 2
    # Turned off: no call, and the answers so far aren't used.
    settings.app_charts.sort = False
    assert app_charts.sort_new(store, settings, haiku(store, fake)) == "off"
    assert app_charts.block(store, settings)["unsorted"] == 1


def test_the_hand_list_wins_and_a_model_no_overrules_ai_in_the_name():
    row = lambda i, n: {"app_id": i, "name": n}  # noqa: E731
    sorts = {"1": {"tier": "none"}, "88": {"tier": "none"},
             "90": {"tier": "native", "use": "office", "maker": "", "en": "", "name": "Notes AI - 笔记"}}
    assert app_charts.match(row("1", "千问 - 阿里AI助手"), APPS, sorts)["en"] == "Qwen"
    assert app_charts.match(row("88", "Lumo - AI 记账"), APPS, sorts) is None
    # A category row past rank 25 has only its ID: the name the model was shown fills in.
    [a] = app_charts._ai([{"app_id": "90", "name": "", "rank": 30}], APPS, sorts)
    assert (a["head"], a["name"], a["by"]) == ("Notes AI", "Notes AI - 笔记", "model")


def test_sort_new_stops_at_the_budget_and_never_raises(settings):
    store, fake = Store(":memory:"), FakeHaiku()
    app_charts.update(store, http(configured(settings)), settings, NOW)
    line = app_charts.sort_new(store, settings, haiku(store, fake, budget=0))
    assert line.startswith("0 of 5 new apps sorted, 0 AI; monthly LLM budget") and fake.users == []
