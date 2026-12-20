"""Coding-agent harnesses for the AI desk: which harness gets the most out of the same model.

From the Harness Leaderboard on Hugging Face (harness-hub/harness-leaderboard, Apache-2.0): it runs the same open
models, at the same reasoning effort, in many coding-agent harnesses (Claude Code, Codex, OpenCode ...) on
Terminal-Bench 2.1 and DeepSWE, three attempts per task. Its numbers are published as open files in a public bucket,
rebuilt with every release of the board. Three keyless requests per publish (`qa data`): the bucket's `cells.csv`
(one row per harness, model, effort and benchmark, with the setup's score, 95% CI and rank), and from the Space's
repository its model list (display names, which models are deprecated) and harness list (display names, makers).
Stored per release (harness_board), so a release can be compared with the one before. No model calls; the figures
are never labeled or part of the sentiment index.
"""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from datetime import datetime
from statistics import mean, median

from quiet_ai.config import Settings
from quiet_ai.http import FetchError, Http
from quiet_ai.store.db import Store, iso

BOARD_URL = "https://huggingface.co/spaces/harness-hub/harness-leaderboard"
DATA_URL = "https://huggingface.co/buckets/harness-hub/harness-leaderboard/tree/results"
BENCHMARKS = {"terminal-bench-2.1": "Terminal-Bench 2.1", "deep-swe": "DeepSWE"}
EFFORT_ORDER = {"low": 0, "medium": 1, "high": 2, "max": 3, "default": 4}


def _version(release: str) -> tuple:
    return tuple(int(p) if p.isdigit() else 0 for p in str(release).split("."))


def setups(cells_csv: str, models: dict, harnesses: dict) -> list[dict]:
    """One row per (harness, model, effort) from the board's cells: the setup's score over the benchmarks (`macro`),
    its 95% CI, its rank among the harnesses for that model and effort (tied harnesses share a rank), and each
    benchmark's pass rate."""
    out: dict[tuple, dict] = {}
    for r in csv.DictReader(io.StringIO(cells_csv)):
        try:
            key = (r["harness"], r["model"], r["effort"] or "default")
            score = float(r["setup_score"])
            rank = int(float(r["setup_rank"]))
        except (KeyError, TypeError, ValueError):
            continue
        m = models.get(r["model"]) or {}
        h = harnesses.get(r["harness"]) or {}
        row = out.setdefault(key, {
            "release": r.get("release") or "", "harness": key[0], "model": key[1], "effort": key[2],
            "harness_name": h.get("display") or key[0], "vendor": h.get("vendor") or "",
            "model_name": m.get("display") or key[1].split("/")[-1],
            "score": score, "ci_low": _float(r.get("setup_ci_low")), "ci_high": _float(r.get("setup_ci_high")),
            "rank": rank, "deprecated": bool(m.get("deprecated")), "rates": {}})
        if (rate := _float(r.get("rate"))) is not None and r.get("benchmark"):
            row["rates"][r["benchmark"]] = rate
    return list(out.values())


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _get(http: Http, url: str, key: str) -> bytes:
    return http.get(url, key=key).content


def update(store: Store, http: Http, settings: Settings, now: datetime) -> str:
    """Fetch and store the board's current release. Never raises: returns a line for the run log."""
    cfg = settings.harnesses
    if not cfg.enabled:
        return "off"
    try:
        cells = _get(http, cfg.cells_url, "harnesses:cells").decode("utf-8")
        models = json.loads(_get(http, cfg.models_url, "harnesses:models")).get("models") or {}
        harnesses = json.loads(_get(http, cfg.harnesses_url, "harnesses:harnesses")).get("harnesses") or {}
        rows = setups(cells, models, harnesses)
    except FetchError as e:
        return f"harnesses not updated ({e})"
    except Exception as e:  # a changed file must not stop the publish
        return f"harnesses not updated ({type(e).__name__})"
    rows = [r for r in rows if r["release"]]
    if not rows:
        return "harnesses not updated (no rows)"
    with store.conn:
        store.conn.executemany(
            "INSERT INTO harness_board(release, harness, model, effort, harness_name, vendor, model_name, score, ci_low, "
            "ci_high, rank, deprecated, rates, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(release, harness, model, effort) DO UPDATE SET harness_name = excluded.harness_name, "
            "vendor = excluded.vendor, model_name = excluded.model_name, score = excluded.score, ci_low = excluded.ci_low, "
            "ci_high = excluded.ci_high, rank = excluded.rank, deprecated = excluded.deprecated, rates = excluded.rates, "
            "updated_at = excluded.updated_at",
            [(r["release"], r["harness"], r["model"], r["effort"], r["harness_name"], r["vendor"], r["model_name"],
              r["score"], r["ci_low"], r["ci_high"], r["rank"], int(r["deprecated"]), json.dumps(r["rates"]), iso(now))
             for r in rows],
        )
    release = max((r["release"] for r in rows), key=_version)
    return (f"harness board v{release}: {len({r['harness'] for r in rows})} harnesses, "
            f"{len({(r['model'], r['effort']) for r in rows})} model settings")


def _releases(store: Store) -> list[str]:
    return sorted((r["release"] for r in store.conn.execute("SELECT DISTINCT release FROM harness_board")), key=_version)


def _ordered(rows) -> list[dict]:
    """Harnesses by their average score over the models (each model's efforts averaged first, so every model weighs
    the same, as in the board's "All models" view), best first. Only harnesses run on every model are ordered; the
    board leaves deprecated models out of its averages and so does this."""
    active = [r for r in rows if not r["deprecated"]]
    models = {r["model"] for r in active}
    per: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in active:
        per[r["harness"]][r["model"]].append(r["score"])
    avg = {h: mean(mean(s) for s in by_model.values()) for h, by_model in per.items() if set(by_model) == models}
    return sorted(({"harness": h, "score": a} for h, a in avg.items()), key=lambda x: (-x["score"], x["harness"]))


def block(store: Store, settings: Settings) -> dict | None:
    """The AI edition's `harnesses`: the board's latest stored release, the harnesses by average score (top `top`),
    how often each is in the board's top group (rank 1: the board can't tell it apart from the best), and per model
    setting the best harnesses."""
    cfg = settings.harnesses
    if not cfg.enabled:
        return None
    releases = _releases(store)
    if not releases:
        return None
    release = releases[-1]
    rows = [dict(r) for r in store.conn.execute("SELECT * FROM harness_board WHERE release = ?", (release,))]
    for r in rows:
        r["rates"] = json.loads(r["rates"] or "{}")
    active = [r for r in rows if not r["deprecated"]]
    order = _ordered(rows)
    if not order:
        return None
    before = {}
    if len(releases) > 1:
        prev = [dict(r) for r in store.conn.execute("SELECT * FROM harness_board WHERE release = ?", (releases[-2],))]
        before = {o["harness"]: i + 1 for i, o in enumerate(_ordered(prev))}
    by_h: dict[str, list[dict]] = defaultdict(list)
    for r in active:
        by_h[r["harness"]].append(r)
    n_setups = len({(r["model"], r["effort"]) for r in active})
    top = []
    for i, o in enumerate(order[: cfg.top]):
        hs = by_h[o["harness"]]
        best = max(hs, key=lambda r: r["score"])
        top.append({"pos": i + 1, "key": o["harness"], "name": hs[0]["harness_name"], "vendor": hs[0]["vendor"],
                    "score": round(o["score"], 4), "top_group": sum(1 for r in hs if r["rank"] == 1), "setups": len(hs),
                    "best": {"model": best["model_name"], "effort": best["effort"], "score": best["score"]},
                    "was": before.get(o["harness"]), "new": bool(before) and o["harness"] not in before})
    by_setup: dict[tuple, list[dict]] = defaultdict(list)
    for r in active:
        by_setup[(r["model"], r["effort"])].append(r)
    per_model = []
    for (model, effort), rs in sorted(by_setup.items(), key=lambda kv: (kv[1][0]["model_name"].lower(), EFFORT_ORDER.get(kv[0][1], 9))):
        rs.sort(key=lambda r: (r["rank"], -r["score"]))
        lead = [r for r in rs if r["rank"] == 1]
        per_model.append({"model": rs[0]["model_name"], "effort": effort, "harnesses": len(rs),
                          "best": {"name": rs[0]["harness_name"], "score": rs[0]["score"]},
                          "tied": len(lead), "median": round(median(r["score"] for r in rs), 4),
                          "worst": min(r["score"] for r in rs)})
    benches = sorted({b for r in active for b in r["rates"]}, key=lambda b: list(BENCHMARKS).index(b) if b in BENCHMARKS else 9)
    return {"release": release, "url": BOARD_URL, "data_url": DATA_URL,
            "benchmarks": [BENCHMARKS.get(b, b) for b in benches],
            "models": sorted({r["model_name"] for r in active}, key=str.lower),
            "deprecated": sorted({r["model_name"] for r in rows if r["deprecated"]}, key=str.lower),
            "harnesses": len(order), "setups": n_setups, "top": top, "per_model": per_model}
