"""The AI desk's "What China installs": AI apps on Apple's App Store charts, sorted by a hand-kept list."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
from typer.testing import CliRunner

from quiet_ai.cli import app
from quiet_ai.config import ChartApp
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
    settings.app_charts.apps = APPS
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
    for desk in ("energy", "biotech"):
        assert "ac-h" not in (tmp_path / desk / "index.html").read_text()
    assert "App Store charts" in (tmp_path / "about" / "index.html").read_text()
