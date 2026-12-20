"""The AI desk's coding-agent harnesses: the Harness Leaderboard's open results, stored per release."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
from typer.testing import CliRunner

from quiet_ai.cli import app

from quiet_ai.http import Http
from quiet_ai.pipeline import harnesses
from quiet_ai.store.db import Store

NOW = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
HEAD = ("harness,model,effort,benchmark,path,rate,ci_low,ci_high,n_tasks,n_tasks_expected,n_trials,n_scored,n_pass,n_infra,"
        "cost_usd,cost_per_trial,cost_per_pass,tokens_per_trial,calls_per_trial,agent_s_per_trial,setup_score,setup_ci_low,"
        "setup_ci_high,setup_rank,release")


def cells(rows, release="0.1.20"):
    """rows: (harness, model, effort, score, rank); each setup gets two benchmark rows, like the board's cells.csv."""
    out = [HEAD]
    for h, m, e, score, rank in rows:
        for b, rate in (("deep-swe", round(score - 0.05, 4)), ("terminal-bench-2.1", round(score + 0.05, 4))):
            out.append(f"{h},{m},{e},{b},results/x/,{rate},0,1,100,100,300,300,150,0,1,0.1,0.2,1e6,40,900,{score},{score - 0.05},{score + 0.05},{rank},{release}")
    return "\n".join(out) + "\n"


MODELS = {"models": {
    "zai-org/GLM-5.3-Flash": {"display": "GLM-5.3-Flash", "deprecated": None, "released": "0.1.0"},
    "RecursiveSI/flint": {"display": "Flint", "deprecated": None, "released": "0.1.0"},
    "ricursiveAI/Ripple-65B-Preview": {"display": "Ripple-65B-Preview", "deprecated": {"version": "0.1.17"}, "released": "0.1.7"},
}}
HARNESSES = {"_comment": "…", "ranked": [], "harnesses": {
    "claude-code": {"display": "Claude Code", "vendor": "Anthropic"},
    "codex": {"display": "Codex", "vendor": "OpenAI"},
    "oppi": {"display": "Oppi", "vendor": "Oppi"},
}}
ROWS = [
    # GLM at two efforts: Oppi best at low, Claude Code best at high.
    ("oppi", "zai-org/GLM-5.3-Flash", "low", 0.62, 1), ("claude-code", "zai-org/GLM-5.3-Flash", "low", 0.59, 1),
    ("codex", "zai-org/GLM-5.3-Flash", "low", 0.40, 3),
    ("oppi", "zai-org/GLM-5.3-Flash", "high", 0.60, 2), ("claude-code", "zai-org/GLM-5.3-Flash", "high", 0.70, 1),
    ("codex", "zai-org/GLM-5.3-Flash", "high", 0.50, 3),
    ("oppi", "RecursiveSI/flint", "default", 0.29, 1), ("claude-code", "RecursiveSI/flint", "default", 0.20, 2),
    ("codex", "RecursiveSI/flint", "default", 0.28, 1),
    # Deprecated: Codex would win here, but the board leaves this model out of its averages.
    ("codex", "ricursiveAI/Ripple-65B-Preview", "default", 0.99, 1), ("oppi", "ricursiveAI/Ripple-65B-Preview", "default", 0.10, 2),
    ("claude-code", "ricursiveAI/Ripple-65B-Preview", "default", 0.10, 2),
]


def http(settings, body=None, status=200, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if status != 200:
            return httpx.Response(status)
        if request.url.path.endswith("cells.csv"):
            return httpx.Response(200, text=body if body is not None else cells(ROWS))
        if request.url.path.endswith("models.json"):
            return httpx.Response(200, json=MODELS)
        return httpx.Response(200, json=HARNESSES)

    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_update_stores_the_release_and_reads_names(settings):
    store = Store(":memory:")
    seen = []
    note = harnesses.update(store, http(settings, seen=seen), settings, NOW)
    assert note == "harness board v0.1.20: 3 harnesses, 4 model settings"
    assert {r.url.host for r in seen} == {"huggingface.co"} and len([r for r in seen if r.url.path != "/robots.txt"]) == 3
    r = store.conn.execute("SELECT * FROM harness_board WHERE harness = 'claude-code' AND effort = 'high'").fetchone()
    assert (r["harness_name"], r["vendor"], r["model_name"], r["score"], r["rank"]) == ("Claude Code", "Anthropic", "GLM-5.3-Flash", 0.70, 1)
    assert json.loads(r["rates"]) == {"deep-swe": 0.65, "terminal-bench-2.1": 0.75}
    assert store.conn.execute("SELECT deprecated FROM harness_board WHERE model LIKE '%Ripple%' LIMIT 1").fetchone()[0] == 1


def test_block_averages_each_model_once_and_skips_deprecated(settings):
    store = Store(":memory:")
    harnesses.update(store, http(settings), settings, NOW)
    b = harnesses.block(store, settings)
    # Oppi: GLM (0.62 + 0.60) / 2 = 0.61, Flint 0.29 -> 0.45; Claude Code: 0.645, 0.20 -> 0.4225; Codex: 0.45, 0.28 -> 0.365.
    assert [(h["name"], h["score"]) for h in b["top"]] == [("Oppi", 0.45), ("Claude Code", 0.4225), ("Codex", 0.365)]
    oppi = b["top"][0]
    assert (oppi["top_group"], oppi["setups"], oppi["vendor"]) == (2, 3, "Oppi")  # rank 1 at GLM low and Flint
    assert oppi["best"] == {"model": "GLM-5.3-Flash", "effort": "low", "score": 0.62}
    assert b["deprecated"] == ["Ripple-65B-Preview"] and b["models"] == ["Flint", "GLM-5.3-Flash"]
    assert (b["release"], b["harnesses"], b["setups"]) == ("0.1.20", 3, 3)
    assert b["benchmarks"] == ["Terminal-Bench 2.1", "DeepSWE"]
    assert [(m["model"], m["effort"], m["best"]["name"], m["tied"]) for m in b["per_model"]] == [
        ("Flint", "default", "Oppi", 2), ("GLM-5.3-Flash", "low", "Oppi", 2), ("GLM-5.3-Flash", "high", "Claude Code", 1)]
    assert all(h["was"] is None and not h["new"] for h in b["top"])  # one release: no moves yet


def test_a_new_release_shows_moves(settings):
    store = Store(":memory:")
    harnesses.update(store, http(settings), settings, NOW)
    later = [(h, m, e, 0.9 if h == "codex" else s, r) for h, m, e, s, r in ROWS]
    harnesses.update(store, http(settings, body=cells(later, release="0.1.21")), settings, NOW)
    b = harnesses.block(store, settings)
    assert b["release"] == "0.1.21"  # 0.1.21 sorts after 0.1.20 (and 0.1.100 would after both)
    assert [(h["key"], h["was"]) for h in b["top"]] == [("codex", 3), ("oppi", 1), ("claude-code", 2)]
    settings.harnesses.top = 2
    assert len(harnesses.block(store, settings)["top"]) == 2


def test_a_failed_or_changed_source_keeps_what_was_stored(settings):
    store = Store(":memory:")
    assert harnesses.update(store, http(settings, status=503), settings, NOW).startswith("harnesses not updated")
    assert harnesses.block(store, settings) is None
    assert harnesses.update(store, http(settings, body="something,else\n1,2\n"), settings, NOW) == "harnesses not updated (no rows)"
    settings.harnesses.enabled = False
    assert harnesses.update(store, http(settings), settings, NOW) == "off"


def test_dry_run_build_shows_the_section_on_the_ai_desk_only(tmp_path):
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    front = (tmp_path / "index.html").read_text()
    assert '<h2 id="hb-h">Coding-agent harnesses</h2>' in front and "Claude Code" in front and "release v0.1.20" in front
    assert "Ripple-65B-Preview is left out" in front  # the deprecated model, named once
    for desk in ("energy", "biotech"):
        assert "hb-h" not in (tmp_path / desk / "index.html").read_text()
    assert "Harness Leaderboard</a> on Hugging Face" in (tmp_path / "about" / "index.html").read_text()
