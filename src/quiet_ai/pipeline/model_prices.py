"""Model prices for the AI desk: what each company's API charges per token, model by model.

One request per publish to OpenRouter's model list (keyless; the site already reads it for new models). OpenRouter
lists, for every model it serves, the price per input (prompt) and output (completion) token in US dollars, usually
the provider's own list price. A daily snapshot is stored (model_prices), so the page can show when a price moved.
Each model also carries its rank on LMArena's text leaderboard (people compare two answers and vote; CC BY 4.0,
published as a Hugging Face dataset every few days, read through the dataset viewer's JSON API: a few requests per
publish). The board is `rankings_board`: style-controlled by default, the view arena.ai shows first.
Arena names add a setting ("Claude Opus 5.5 (High)"); a model takes the best rank of its variants.
No model calls; the figures are never labeled or part of the sentiment index.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from quiet_ai.config import Settings
from quiet_ai.http import FetchError, Http
from quiet_ai.store.db import Store, iso

FIXTURE_KEY = "openrouter:models"  # the same request and fixture as the new-models fetcher
SOURCE_URL = "https://openrouter.ai/models"
PER_MILLION = 1_000_000
ARENA_URL = "https://arena.ai/leaderboard/text"
_SUFFIX = re.compile(r"\s*\([^)]*\)\s*$")


def name_key(name: str) -> str:
    """'Claude Opus 5.5 (High)', 'claude-opus-5.5' and 'Claude Opus 5.5' -> 'claudeopus55'. A '+' stays ('plus'):
    Command A+ is not Command A."""
    while _SUFFIX.search(name):
        name = _SUFFIX.sub("", name)
    return re.sub(r"[^a-z0-9]", "", name.lower().replace("+", "plus"))


def fetch_rankings(http: Http, settings: Settings) -> list[dict]:
    """LMArena's overall text ranking, best first: [{name, organization, rank, rating, votes, date}]."""
    cfg = settings.model_prices
    out, offset = [], 0
    while True:
        try:
            page = http.get(cfg.rankings_url, key=f"lmarena:{cfg.rankings_board}:{offset}", params={
                "dataset": "lmarena-ai/leaderboard-dataset", "config": cfg.rankings_board, "split": "latest",
                "where": "\"category\"='overall'", "orderby": "\"rank\"", "offset": offset, "length": 100}).json()
        except FetchError:
            if not out:
                raise
            return out  # a later page failed: the ranks read so far still stand (they come best first)
        rows = [r["row"] for r in page.get("rows") or []]
        out += [{"name": r["model_name"], "organization": r.get("organization"), "rank": int(r["rank"]),
                 "rating": r.get("rating"), "votes": r.get("vote_count"), "date": r.get("leaderboard_publish_date")}
                for r in rows if r.get("model_name") and r.get("rank") is not None]
        offset += len(rows)
        if not rows or offset >= (page.get("num_rows_total") or 0) or offset >= cfg.rankings_max:
            return out


def update_rankings(store: Store, http: Http, settings: Settings, now: datetime) -> str:
    try:
        rows = fetch_rankings(http, settings)
    except FetchError as e:
        return f"rankings not updated ({e})"
    except Exception as e:
        return f"rankings not updated ({type(e).__name__})"
    if not rows:
        return "rankings not updated (no rows)"
    with store.conn:
        store.conn.executemany(
            "INSERT INTO model_rankings(board, date, name, name_key, organization, rank, rating, votes, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(board, date, name) DO UPDATE SET rank = excluded.rank, "
            "rating = excluded.rating, votes = excluded.votes, updated_at = excluded.updated_at",
            [(settings.model_prices.rankings_board, r["date"], r["name"], name_key(r["name"]), r["organization"], r["rank"], r["rating"], r["votes"], iso(now)) for r in rows],
        )
    return f"arena ranks ({settings.model_prices.rankings_board}) of {rows[0]['date']} for {len(rows)} models"


def _price(v) -> float | None:
    try:
        p = float(v)
    except (TypeError, ValueError):
        return None
    return p if p >= 0 else None  # routers list -1


def models(data: list[dict], settings: Settings) -> list[dict]:
    """The configured companies' text models with a real price: no variants (':batch', ':free'), no aliases ('~')."""
    company = {p: c.name for c in settings.model_prices.companies for p in c.prefixes}
    out = []
    for m in data:
        mid = m.get("id") or ""
        prefix = mid.split("/")[0]
        if ":" in mid or prefix not in company:
            continue
        outputs = ((m.get("architecture") or {}).get("output_modalities")) or ["text"]
        if "text" not in outputs:
            continue
        pr = m.get("pricing") or {}
        inp, outp = _price(pr.get("prompt")), _price(pr.get("completion"))
        if inp is None or outp is None or (inp == 0 and outp == 0):
            continue
        name = (m.get("name") or mid).split(": ", 1)[-1]  # "Anthropic: Claude Fable 5.2" -> "Claude Fable 5.2"
        out.append({"model_id": mid, "company": company[prefix], "name": name, "created": int(m.get("created") or 0),
                    "input": round(inp * PER_MILLION, 4), "output": round(outp * PER_MILLION, 4),
                    "cache_read": round(c * PER_MILLION, 4) if (c := _price(pr.get("input_cache_read"))) is not None else None,
                    "context": m.get("context_length")})
    return out


def update(store: Store, http: Http, settings: Settings, now: datetime) -> str:
    """Fetch and store today's prices. Never raises: returns a line for the run log."""
    cfg = settings.model_prices
    if not cfg.enabled or not cfg.companies:
        return "off"
    try:
        rows = models(http.get(cfg.url, key=FIXTURE_KEY).json().get("data") or [], settings)
    except FetchError as e:
        return f"model prices not updated ({e})"
    except Exception as e:  # a changed response must not stop the publish
        return f"model prices not updated ({type(e).__name__})"
    day = now.astimezone(ZoneInfo(settings.site.timezone)).date().isoformat()
    with store.conn:
        store.conn.executemany(
            "INSERT INTO model_prices(day, model_id, company, name, created, input, output, cache_read, context, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(day, model_id) DO UPDATE SET company = excluded.company, "
            "name = excluded.name, input = excluded.input, output = excluded.output, cache_read = excluded.cache_read, "
            "context = excluded.context, updated_at = excluded.updated_at",
            [(day, r["model_id"], r["company"], r["name"], r["created"], r["input"], r["output"], r["cache_read"], r["context"], iso(now))
             for r in rows],
        )
    line = f"{len(rows)} models' prices from {len({r['company'] for r in rows})} companies"
    return line + ("; " + update_rankings(store, http, settings, now) if cfg.rankings_url else "")


def blended(inp: float, out: float) -> float:
    """One price to compare models by: three parts input to one part output, a common mix for chat and RAG work."""
    return (3 * inp + out) / 4


def _rank_of(ranks: dict[str, dict], name: str, model_id: str) -> dict | None:
    return ranks.get(name_key(name)) or ranks.get(name_key(model_id.split("/", 1)[-1]))


def moves(rows, then: dict) -> dict | None:
    """Price cuts and rises (blended price) between an earlier snapshot and today, among models in both."""
    out = {"cuts": 0, "raises": 0, "compared": 0, "biggest_cut": None, "biggest_rise": None}
    for r in rows:
        old = then.get(r["model_id"])
        if not old:
            continue
        out["compared"] += 1
        b0, b1 = blended(old["input"], old["output"]), blended(r["input"], r["output"])
        if b0 <= 0 or b0 == b1:
            continue
        pct = round(100 * (b1 - b0) / b0, 1)
        item = {"name": r["name"], "company": r["company"], "pct": pct, "was": round(b0, 4), "now": round(b1, 4)}
        if b1 < b0:
            out["cuts"] += 1
            if out["biggest_cut"] is None or pct < out["biggest_cut"]["pct"]:
                out["biggest_cut"] = item
        else:
            out["raises"] += 1
            if out["biggest_rise"] is None or pct > out["biggest_rise"]["pct"]:
                out["biggest_rise"] = item
    return out if out["compared"] else None


def stats(rows, ranks: dict[str, dict], tiers: list[int]) -> dict:
    """Figures over every priced model of the listed companies (not only the newest shown): the market's medians and
    extremes, each company's, and the cheapest model (blended price) in each top-N of the arena."""
    rows = list(rows)
    if not rows:
        return {}
    def pick(r):
        return {"name": r["name"], "company": r["company"], "input": r["input"], "output": r["output"],
                "blended": round(blended(r["input"], r["output"]), 4)}
    ins, outs = [r["input"] for r in rows], [r["output"] for r in rows]
    ratios = [r["output"] / r["input"] for r in rows if r["input"] > 0]
    by_blend = sorted(rows, key=lambda r: (blended(r["input"], r["output"]), r["name"]))
    market = {"models": len(rows), "companies": len({r["company"] for r in rows}),
              "median_input": round(median(ins), 4), "median_output": round(median(outs), 4),
              "output_ratio": round(median(ratios), 1) if ratios else None,
              "cheapest": pick(by_blend[0]), "dearest": pick(by_blend[-1])}
    companies = []
    for name in dict.fromkeys(r["company"] for r in rows):
        cr = [r for r in rows if r["company"] == name]
        cb = min(cr, key=lambda r: (blended(r["input"], r["output"]), r["name"]))
        companies.append({"name": name, "models": len(cr), "median_input": round(median(r["input"] for r in cr), 4),
                          "median_output": round(median(r["output"] for r in cr), 4), "cheapest": pick(cb)})
    ranked = [(rk["rank"], r) for r in rows if (rk := _rank_of(ranks, r["name"], r["model_id"]))]
    value = []
    for n in tiers:
        tier = [r for rank, r in ranked if rank <= n]
        if tier:
            best = min(tier, key=lambda r: (blended(r["input"], r["output"]), r["name"]))
            value.append({"top": n, "models": len(tier), "rank": next(rank for rank, r in ranked if r is best), **pick(best)})
    return {"market": market, "companies": companies, "value": value}


def period_moves(store: Store, rows, day: str, periods: list[int]) -> list[dict]:
    """Price moves over each period (days; 0 = all time), against the oldest snapshot inside the period. A period shows
    only once the snapshots cover it (within two days), so a young history doesn't pass for a year; all time shows
    from the second snapshot on."""
    first = store.conn.execute("SELECT MIN(day) d FROM model_prices").fetchone()["d"]
    if not first or first >= day:
        return []
    out = []
    for n in periods:
        if n:
            start = (datetime.fromisoformat(day) - timedelta(days=n)).date()
            if datetime.fromisoformat(first).date() > start + timedelta(days=2):
                continue
            then_day = store.conn.execute("SELECT MIN(day) d FROM model_prices WHERE day >= ? AND day < ?",
                                          (start.isoformat(), day)).fetchone()["d"]
        else:
            then_day = first
        if not then_day:
            continue
        then = {r["model_id"]: r for r in store.conn.execute("SELECT * FROM model_prices WHERE day = ?", (then_day,))}
        m = moves(rows, then)
        if m:
            out.append({"days": n, "since": then_day, **m})
    return out


def arena_top(store: Store, settings: Settings, board: str | None, rows, n: int) -> list[dict]:
    """The leaderboard's best `n` models, one row per model (its settings, "(High)" and "(Max)", count once, at the
    best rank): arena name, company, rank, rating, votes, the API price when OpenRouter lists the model, and the rank
    on the board before (`was`), once there is one."""
    if not board or n <= 0:
        return []
    company = {p.lower(): c.name for c in settings.model_prices.companies for p in c.prefixes}
    priced: dict[str, object] = {}
    for r in rows:
        for k in (name_key(r["name"]), name_key(r["model_id"].split("/", 1)[-1])):
            priced.setdefault(k, r)
    kind = settings.model_prices.rankings_board
    prev = store.conn.execute("SELECT MAX(date) d FROM model_rankings WHERE board = ? AND date < ?", (kind, board)).fetchone()["d"]
    before: dict[str, int] = {}
    if prev:
        for r in store.conn.execute("SELECT name_key, MIN(rank) rank FROM model_rankings WHERE board = ? AND date = ? GROUP BY name_key", (kind, prev)):
            before[r["name_key"]] = r["rank"]
    out, seen = [], set()
    for r in store.conn.execute("SELECT name, name_key, organization, rank, rating, votes FROM model_rankings WHERE board = ? AND date = ? "
                                "ORDER BY rank, votes DESC, name", (kind, board)):
        if r["name_key"] in seen:
            continue
        seen.add(r["name_key"])
        org = (r["organization"] or "").strip()
        p = priced.get(r["name_key"])
        out.append({"rank": r["rank"], "name": _SUFFIX.sub("", r["name"]), "arena_name": r["name"],
                    "company": company.get(org.lower()) or (p["company"] if p else None) or (org[:1].upper() + org[1:] if org else ""),
                    "rating": round(r["rating"]) if r["rating"] else None, "votes": int(r["votes"]) if r["votes"] else None,
                    "input": p["input"] if p else None, "output": p["output"] if p else None,
                    "was": before.get(r["name_key"]) if prev else None, "new": bool(prev) and r["name_key"] not in before})
        if len(out) >= n:
            break
    return out


def block(store: Store, settings: Settings) -> dict | None:
    """The AI edition's `model_prices`: per company (in settings order), its newest models with their input and
    output price per million tokens, and the change since the oldest snapshot in the last `change_days` days."""
    cfg = settings.model_prices
    if not cfg.enabled:
        return None
    row = store.conn.execute("SELECT MAX(day) d FROM model_prices").fetchone()
    if not row or not row["d"]:
        return None
    day = row["d"]
    since = (datetime.fromisoformat(day) - timedelta(days=cfg.change_days)).date().isoformat()
    then_day = store.conn.execute("SELECT MIN(day) d FROM model_prices WHERE day >= ? AND day < ?", (since, day)).fetchone()["d"]
    then = {r["model_id"]: r for r in store.conn.execute("SELECT * FROM model_prices WHERE day = ?", (then_day,))} if then_day else {}
    kind = cfg.rankings_board
    board = store.conn.execute("SELECT MAX(date) d FROM model_rankings WHERE board = ?", (kind,)).fetchone()["d"]
    ranks: dict[str, dict] = {}
    for r in store.conn.execute("SELECT name, name_key, rank, rating, votes FROM model_rankings WHERE board = ? AND date = ? "
                                "ORDER BY rank", (kind, board)):
        ranks.setdefault(r["name_key"], {"rank": r["rank"], "rating": round(r["rating"]) if r["rating"] else None,
                                         "arena_name": r["name"]})
    of = len({r["name_key"] for r in store.conn.execute("SELECT name_key FROM model_rankings WHERE board = ? AND date = ?", (kind, board))})
    companies = []
    for c in cfg.companies:
        rows = store.conn.execute(
            "SELECT * FROM model_prices WHERE day = ? AND company = ? ORDER BY created DESC, model_id LIMIT ?",
            (day, c.name, cfg.per_company),
        ).fetchall()
        if not rows:
            continue
        ms = []
        for r in rows:
            old = then.get(r["model_id"])
            rk = _rank_of(ranks, r["name"], r["model_id"])
            ms.append({"id": r["model_id"], "name": r["name"], "input": r["input"], "output": r["output"],
                       "rank": rk["rank"] if rk else None, "rating": rk["rating"] if rk else None,
                       "arena_name": rk["arena_name"] if rk else None,
                       "cache_read": r["cache_read"], "context": r["context"],
                       "released": datetime.fromtimestamp(r["created"]).date().isoformat() if r["created"] else None,
                       "was": ({"input": old["input"], "output": old["output"]}
                               if old and (old["input"], old["output"]) != (r["input"], r["output"]) else None)})
        companies.append({"name": c.name, "models": ms})
    if not companies:
        return None
    order = {c.name: i for i, c in enumerate(cfg.companies)}
    all_rows = sorted(store.conn.execute("SELECT * FROM model_prices WHERE day = ?", (day,)).fetchall(),
                      key=lambda r: (order.get(r["company"], 99), r["model_id"]))
    # The masthead strip: each company's best-ranked model among all its listed models (not only the newest shown),
    # best first; companies with no ranked model are left out.
    best: dict[str, tuple[int, object]] = {}
    for r in all_rows:
        if (rk := _rank_of(ranks, r["name"], r["model_id"])) and (r["company"] not in best or rk["rank"] < best[r["company"]][0]):
            best[r["company"]] = (rk["rank"], r)
    leaders = sorted(({"company": co, "name": r["name"], "rank": rank, "input": r["input"], "output": r["output"]}
                      for co, (rank, r) in best.items()), key=lambda m: m["rank"])
    return {"day": day, "since": then_day, "unit": "USD per million tokens", "source": "OpenRouter", "url": SOURCE_URL,
            "per_company": cfg.per_company, "companies": companies, "leaders": leaders[: cfg.strip_size],
            "stats": {**stats(all_rows, ranks, cfg.value_tiers if board else []),
                      "moves": period_moves(store, all_rows, day, cfg.move_periods)},
            "arena": {"date": board, "models": of, "url": ARENA_URL, "style_control": kind.endswith("_style_control"),
                      "top": arena_top(store, settings, board, all_rows, cfg.arena_top)} if board else None}
