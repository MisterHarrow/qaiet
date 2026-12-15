"""The AI desk's model prices: OpenRouter's list, a daily snapshot, the newest models per company."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
from typer.testing import CliRunner

from quiet_ai.cli import app
from quiet_ai.http import Http
from quiet_ai.pipeline import model_prices
from quiet_ai.site import build
from quiet_ai.store.db import Store

NOW = datetime(2026, 11, 29, 5, 30, tzinfo=timezone.utc)


def model(mid, name, inp, out, created=0, outputs=("text",), cache=None):
    pricing = {"prompt": str(inp), "completion": str(out)}
    if cache is not None:
        pricing["input_cache_read"] = str(cache)
    return {"id": mid, "name": name, "created": created, "context_length": 200000, "pricing": pricing,
            "architecture": {"output_modalities": list(outputs)}}


LIST = [
    model("anthropic/claude-fable-5.2", "Anthropic: Claude Fable 5.2", 0.000008, 0.00004, created=300, cache=0.0000002),
    model("anthropic/claude-haiku-5.5", "Anthropic: Claude Haiku 5.5", 0.0000001, 0.0000005, created=200),
    model("anthropic/claude-old", "Anthropic: Claude Old", 0.000003, 0.000015, created=100),
    model("anthropic/claude-fable-5.2:batch", "Anthropic: Claude Fable 5.2 (batch)", 0.000004, 0.00002, created=301),
    model("~anthropic/claude-latest", "Anthropic: Latest", 0.000008, 0.00004, created=302),
    model("openai/image-model", "OpenAI: Image Model", 0.00001, 0.00004, created=400, outputs=("image",)),
    model("openai/gpt-x", "OpenAI: GPT-X", 0.0000025, 0.00001, created=350),
    model("openrouter/auto", "Auto Router", -1, -1, created=500),
    model("meta-llama/llama-5", "Meta: Llama 5", 0.0000002, 0.0000006, created=250),
    model("unknownlab/model", "Unknown: Model", 0.000001, 0.000001, created=260),
    model("google/free-thing", "Google: Free", 0, 0, created=270),
]


def http(settings, data=LIST, status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(status, json={"data": data}) if status == 200 else httpx.Response(status)

    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_only_real_text_models_of_listed_companies(settings):
    got = {m["model_id"]: m for m in model_prices.models(LIST, settings)}
    assert set(got) == {"anthropic/claude-fable-5.2", "anthropic/claude-haiku-5.5", "anthropic/claude-old", "openai/gpt-x", "meta-llama/llama-5"}
    fable = got["anthropic/claude-fable-5.2"]
    assert (fable["company"], fable["name"], fable["input"], fable["output"], fable["cache_read"]) == ("Anthropic", "Claude Fable 5.2", 8.0, 40.0, 0.2)
    assert got["meta-llama/llama-5"]["company"] == "Meta"  # two prefixes, one company


def test_block_lists_the_newest_per_company_in_settings_order(settings):
    settings.model_prices.per_company = 2
    store = Store(":memory:")
    assert model_prices.update(store, http(settings), settings, NOW).startswith("5 models' prices from 3 companies")
    b = model_prices.block(store, settings)
    assert [c["name"] for c in b["companies"]] == ["Anthropic", "OpenAI", "Meta"]
    assert [m["name"] for m in b["companies"][0]["models"]] == ["Claude Fable 5.2", "Claude Haiku 5.5"]  # newest two
    assert b["day"] == "2026-11-29" and b["since"] is None and b["source"] == "OpenRouter"


def test_a_price_change_shows_what_it_was(settings):
    store = Store(":memory:")
    model_prices.update(store, http(settings), settings, NOW - timedelta(days=10))
    cheaper = [dict(m, pricing={"prompt": "0.000004", "completion": "0.00004"}) if m["id"] == "anthropic/claude-fable-5.2" else m for m in LIST]
    model_prices.update(store, http(settings, cheaper), settings, NOW)
    b = model_prices.block(store, settings)
    fable = b["companies"][0]["models"][0]
    assert fable["input"] == 4.0 and fable["was"] == {"input": 8.0, "output": 40.0}
    assert b["companies"][0]["models"][1]["was"] is None  # unchanged prices show nothing
    assert b["since"] == "2026-11-19"


def test_a_failed_fetch_keeps_the_last_snapshot(settings):
    store = Store(":memory:")
    model_prices.update(store, http(settings), settings, NOW - timedelta(days=1))
    assert model_prices.update(store, http(settings, status=503), settings, NOW).startswith("model prices not updated")
    assert model_prices.block(store, settings)["day"] == "2026-11-28"


def test_usd_format():
    assert [build.usd(v) for v in (15.0, 3.0, 0.15, 0.1, 0.5, 0.075, 0.253, 0.0375, 1234.5, None)] == \
        ["$15.00", "$3.00", "$0.15", "$0.10", "$0.50", "$0.075", "$0.253", "$0.0375", "$1,234.50", "–"]


def test_dry_run_build_shows_model_prices_on_the_ai_desk_only(tmp_path):
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    front = (tmp_path / "index.html").read_text()
    assert '<h2 id="mp-h">Model prices</h2>' in front and "Gemini 4 Neon" in front and "$15.00" in front
    assert "mp-h" in (tmp_path / "week" / "index.html").read_text()
    for desk in ("energy", "biotech"):
        assert "mp-h" not in (tmp_path / desk / "index.html").read_text()
    assert "OpenRouter's model list</a>" in (tmp_path / "about" / "index.html").read_text()


ARENA = [("Claude Opus 5.5 (High)", 4), ("Claude Fable 5.2 (Max)", 27), ("Claude Fable 5.2", 40), ("GPT-X", 12),
         ("Command A (03-2025)", 236), ("Llama 5 (thinking)", 50)]


def arena_page(rows, total=None, offset=0):
    return {"rows": [{"row_idx": offset + n, "row": {"model_name": name, "organization": "x", "rank": float(rank), "rating": 1500.0 - rank,
                                                    "vote_count": 1000.0, "category": "overall", "leaderboard_publish_date": "2026-11-22"}}
                     for n, (name, rank) in enumerate(rows)], "num_rows_total": total if total is not None else len(rows)}


def full_http(settings, arena_status=200, pages=None, seen=None):
    pages = pages or {0: arena_page(ARENA)}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if seen is not None:
            seen.append(request)
        if request.url.host == "datasets-server.huggingface.co":
            off = int(request.url.params.get("offset", "0"))
            return httpx.Response(arena_status, json=pages.get(off, {})) if arena_status == 200 and off in pages else httpx.Response(arena_status if arena_status != 200 else 500)
        return httpx.Response(200, json={"data": LIST})

    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_name_key_drops_the_setting_but_keeps_a_plus():
    k = model_prices.name_key
    assert k("Claude Opus 5.5 (High)") == k("claude-opus-5.5") == k("Claude Opus 5.5") == "claudeopus55"
    assert k("Qwen3.8-Max") == k("Qwen3.8 Max (0902)") == "qwen38max"
    assert k("Command A+") != k("Command A (03-2025)")


def test_models_take_their_best_arena_rank(settings):
    store = Store(":memory:")
    seen = []
    note = model_prices.update(store, full_http(settings, seen=seen), settings, NOW)
    assert note.endswith("arena ranks (text_style_control) of 2026-11-22 for 6 models")
    q = [r for r in seen if r.url.host == "datasets-server.huggingface.co"][0].url.params
    assert q["config"] == "text_style_control" and q["split"] == "latest" and q["where"] == "\"category\"='overall'"
    b = model_prices.block(store, settings)
    by = {m["name"]: m for c in b["companies"] for m in c["models"]}
    assert by["Claude Fable 5.2"]["rank"] == 27 and by["Claude Fable 5.2"]["arena_name"] == "Claude Fable 5.2 (Max)"
    assert by["GPT-X"]["rank"] == 12 and by["Llama 5"]["rank"] == 50
    assert by["Claude Haiku 5.5"]["rank"] is None  # not on the arena
    top = b["arena"].pop("top")
    assert b["arena"] == {"date": "2026-11-22", "models": 5, "url": model_prices.ARENA_URL, "style_control": True}  # Fable's two variants: one model
    # Arena top 10 (2026-12-08): one row per model at its best rank, the setting dropped from the name, the price
    # when OpenRouter lists it; no previous board yet, so no moves.
    assert [(m["rank"], m["name"]) for m in top] == [(4, "Claude Opus 5.5"), (12, "GPT-X"), (27, "Claude Fable 5.2"),
                                                     (50, "Llama 5"), (236, "Command A")]
    fable = top[2]
    assert fable["arena_name"] == "Claude Fable 5.2 (Max)" and fable["company"] == "Anthropic"
    assert (fable["input"], fable["output"]) == (by["Claude Fable 5.2"]["input"], by["Claude Fable 5.2"]["output"])
    assert top[0]["input"] is None and top[0]["company"] == "X"  # not on OpenRouter: the arena's organization
    assert all(m["was"] is None and not m["new"] for m in top)


def test_arena_top_shows_moves_against_the_board_before(settings):
    store = Store(":memory:")
    model_prices.update(store, full_http(settings), settings, NOW)
    with store.conn:  # an older board: GPT-X was 3rd, Llama 5 wasn't on it
        store.conn.executemany("INSERT INTO model_rankings(board, date, name, name_key, organization, rank, rating, votes, updated_at) "
                               "VALUES ('text_style_control', '2026-11-15', ?, ?, 'x', ?, 1400, 10, '2026-11-15')",
                               [(n, model_prices.name_key(n), r) for n, r in [("Claude Opus 5.5", 4), ("GPT-X", 3), ("Claude Fable 5.2 (High)", 30)]])
    top = model_prices.block(store, settings)["arena"]["top"]
    by = {m["name"]: m for m in top}
    assert by["GPT-X"]["was"] == 3 and by["Claude Fable 5.2"]["was"] == 30 and by["Llama 5"]["new"]
    settings.model_prices.arena_top = 2
    assert len(model_prices.block(store, settings)["arena"]["top"]) == 2


def test_ranks_come_from_the_configured_board_and_ignore_others(settings):
    """arena.ai shows the style-controlled board first (2026-12-15); ranks stored for another board don't mix in."""
    seen: list = []
    store = Store(":memory:")
    with store.conn:  # a newer raw board must not be picked over the configured one
        store.conn.execute("INSERT INTO model_rankings(board, date, name, name_key, organization, rank, rating, votes, updated_at) "
                           "VALUES ('text', '2026-12-01', 'GPT-X', 'gptx', 'x', 1, 1600, 10, '2026-12-01')")
    model_prices.update(store, full_http(settings, seen=seen), settings, NOW)
    arena = [r for r in seen if r.url.host == "datasets-server.huggingface.co"]
    assert arena and all(r.url.params["config"] == "text_style_control" for r in arena)
    b = model_prices.block(store, settings)
    assert b["arena"]["date"] == "2026-11-22" and b["arena"]["top"][0]["name"] == "Claude Opus 5.5"
    settings.model_prices.rankings_board = "text"
    assert model_prices.block(store, settings)["arena"]["style_control"] is False


def test_rankings_page_through_and_a_failed_later_page_keeps_the_first(settings):
    settings.model_prices.rankings_max = 1000
    pages = {0: arena_page(ARENA[:3], total=6), 3: arena_page(ARENA[3:], total=6, offset=3)}
    assert len(model_prices.fetch_rankings(full_http(settings, pages=pages), settings)) == 6
    assert len(model_prices.fetch_rankings(full_http(settings, pages={0: pages[0]}), settings)) == 3


def test_prices_stay_when_the_arena_fails(settings):
    store = Store(":memory:")
    note = model_prices.update(store, full_http(settings, arena_status=503), settings, NOW)
    assert note.startswith("5 models' prices") and "rankings not updated" in note
    b = model_prices.block(store, settings)
    assert b["arena"] is None and all(m["rank"] is None for c in b["companies"] for m in c["models"])


def test_dry_run_build_has_ranks_and_a_hidden_sort(tmp_path):
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    front = (tmp_path / "index.html").read_text()
    assert '<nav class="filters mp-sort" aria-label="Sort model prices" hidden>' in front
    assert 'data-sort="input"' in front and 'data-sort="output"' in front and 'data-sort="rank"' in front
    assert '<table class="mp mp-all" hidden>' in front and 'data-rank="3" data-name="Gemini 4 Neon"' in front
    assert "LMArena's text leaderboard</a>" in front


def with_prices(fable=(0.000008, 0.00004), haiku=(0.0000001, 0.0000005)):
    out = []
    for m in LIST:
        if m["id"] == "anthropic/claude-fable-5.2":
            m = dict(m, pricing={"prompt": str(fable[0]), "completion": str(fable[1])})
        if m["id"] == "anthropic/claude-haiku-5.5":
            m = dict(m, pricing={"prompt": str(haiku[0]), "completion": str(haiku[1])})
        out.append(m)
    return out


def test_statistics_cover_every_listed_model(settings):
    settings.model_prices.per_company = 1  # the statistics still count all five
    store = Store(":memory:")
    model_prices.update(store, full_http(settings), settings, NOW)
    st = model_prices.block(store, settings)["stats"]
    mk = st["market"]
    assert (mk["models"], mk["companies"]) == (5, 3)
    assert mk["median_input"] == 2.5 and mk["median_output"] == 10.0  # of 8, 0.1, 3, 2.5, 0.2 and 40, 0.5, 15, 10, 0.6
    assert mk["cheapest"]["name"] == "Claude Haiku 5.5" and mk["dearest"]["name"] == "Claude Fable 5.2"
    assert mk["output_ratio"] == 5.0  # ratios 5, 5, 5, 4, 3
    anthropic = st["companies"][0]
    assert (anthropic["name"], anthropic["models"], anthropic["cheapest"]["name"]) == ("Anthropic", 3, "Claude Haiku 5.5")
    # Ranked here: GPT-X 12, Fable 27, Llama 5 50. No model in the top 10, so that tier is left out.
    assert [(v["top"], v["name"], v["rank"]) for v in st["value"]] == [(25, "GPT-X", 12), (50, "Llama 5", 50)]


def test_moves_show_a_period_only_once_the_snapshots_cover_it(settings):
    store = Store(":memory:")
    model_prices.update(store, full_http(settings), settings, NOW)
    assert model_prices.block(store, settings)["stats"]["moves"] == []  # one snapshot: nothing to compare

    store = Store(":memory:")
    def day(n, **kw):
        def handler(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            if request.url.host == "datasets-server.huggingface.co":
                return httpx.Response(200, json=arena_page(ARENA))
            return httpx.Response(200, json={"data": with_prices(**kw)})
        model_prices.update(store, Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None), settings, NOW - timedelta(days=n))
    day(400, fable=(0.00001, 0.00005))                 # 13 months ago: Fable dearer
    day(60, fable=(0.000008, 0.00004))                 # 2 months ago: Fable cut
    day(20, haiku=(0.0000002, 0.000001))               # 20 days ago: Haiku dearer
    day(0)                                             # today: Haiku cut back
    moves = {m["days"]: m for m in model_prices.block(store, settings)["stats"]["moves"]}
    assert set(moves) == {30, 91, 365, 0}
    assert (moves[30]["since"], moves[30]["cuts"], moves[30]["raises"]) == ("2026-11-09", 1, 0)   # Haiku back down
    assert moves[30]["biggest_cut"]["name"] == "Claude Haiku 5.5" and moves[30]["biggest_cut"]["pct"] == -50.0
    assert (moves[91]["cuts"], moves[91]["raises"]) == (0, 0)   # 2 months ago and today: the same prices
    assert (moves[365]["cuts"], moves[0]["cuts"]) == (0, 1)     # a year: from 2 months ago; all time: from 13 months
    assert moves[0]["since"] == "2025-10-25" and moves[0]["biggest_cut"]["name"] == "Claude Fable 5.2"


def test_young_history_doesnt_pass_for_a_year(settings):
    store = Store(":memory:")
    model_prices.update(store, full_http(settings), settings, NOW - timedelta(days=10))
    model_prices.update(store, full_http(settings), settings, NOW)
    assert [m["days"] for m in model_prices.block(store, settings)["stats"]["moves"]] == [0]  # only all time


def test_usd_short_drops_cents_on_whole_dollars():
    assert [build.usd_short(v) for v in (2.0, 10.0, 1.5, 0.192, 0.07, 1000.0, None)] == ["$2", "$10", "$1.50", "$0.192", "$0.07", "$1,000", "–"]
