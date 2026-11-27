"""Figures beside the energy desk's news: today's day-ahead power price per bidding zone, with a week of daily means.

Prices come from the ENTSO-E Transparency Platform (day-ahead prices are on its list of data free to reuse; key in
ENTSOE_API_TOKEN, sent as a header so it is in no URL or fixture): one request per shown zone per publish. Energinet's
Energi Data Service (CC BY 4.0, no key) is the fallback for the zones it carries, when ENTSO-E has no key or fails.
docs/energy-data-plan.md has the probes. The figures are stored as daily values (energy_daily), frozen into the energy
desk's editions, and never labeled, sent to a model or counted in the sentiment index. A failed fetch never stops the
publish: the page keeps the last day it has, dated.
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from quiet_ai.config import PriceZone, Settings
from quiet_ai.http import FetchError, Http
from quiet_ai.store.db import Store, iso

ENTSOE, ENERGINET = "entsoe", "energinet"
SOURCES = {  # name and page shown in the strip
    ENTSOE: ("ENTSO-E", "https://transparency.entsoe.eu/"),
    ENERGINET: ("Energinet", "https://www.energidataservice.dk/tso-electricity/DayAheadPrices"),
}
FIXTURE_KEY = "energy:energinet:dayahead"
# Energinet's start and end are Danish local time, the same zone as Stockholm's.
DK = ZoneInfo("Europe/Copenhagen")
_DURATION = re.compile(r"^PT(\d+)M$")


def _window(settings: Settings, now: datetime) -> tuple[datetime, datetime]:
    """From the first sparkline day to the end of tomorrow (tomorrow's prices appear after the early-afternoon
    auction), in Stockholm time."""
    tz = ZoneInfo(settings.site.timezone)
    today = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=settings.energy_data.days - 1), today + timedelta(days=2)


# -- ENTSO-E ----------------------------------------------------------------------------------------------------------

def parse_entsoe(xml: bytes) -> list[tuple[datetime, float]]:
    """(UTC start, EUR/MWh) per quarter-hour (or hour) of a day-ahead price document.

    Only the day-ahead auction counts: `contract_MarketAgreement.type` A01 (Spain also sends intraday auctions, A07),
    and where a zone has more than one day-ahead series (DE-LU, AT), classification sequence 1, the one that matches
    the coupled market price. A position missing from a Period carries the previous price (curve type A03)."""
    root = ET.fromstring(xml)
    ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
    if root.tag.endswith("Acknowledgement_MarketDocument"):
        return []
    out: dict[datetime, float] = {}
    for ts in root.iter(f"{ns}TimeSeries"):
        if (ts.findtext(f"{ns}contract_MarketAgreement.type") or "A01") != "A01":
            continue
        seq = ts.findtext(f"{ns}classificationSequence_AttributeInstanceComponent.position")
        if seq not in (None, "1"):
            continue
        for per in ts.iter(f"{ns}Period"):
            m = _DURATION.match(per.findtext(f"{ns}resolution") or "")
            start = per.findtext(f"{ns}timeInterval/{ns}start")
            end = per.findtext(f"{ns}timeInterval/{ns}end")
            if not (m and start and end):
                continue
            step = timedelta(minutes=int(m.group(1)))
            t0 = datetime.fromisoformat(start.replace("Z", "+00:00"))
            slots = int((datetime.fromisoformat(end.replace("Z", "+00:00")) - t0) / step)
            prices = {int(p.findtext(f"{ns}position")): float(p.findtext(f"{ns}price.amount"))
                      for p in per.findall(f"{ns}Point")}
            last = None
            for pos in range(1, slots + 1):
                last = prices.get(pos, last)
                if last is not None:
                    out[t0 + step * (pos - 1)] = last
    return sorted(out.items())


def fetch_entsoe(http: Http, settings: Settings, zone: PriceZone, now: datetime, token: str) -> list[tuple[datetime, float]]:
    start, end = _window(settings, now)
    fmt = lambda d: d.astimezone(timezone.utc).strftime("%Y%m%d%H%M")  # noqa: E731
    r = http.get(settings.energy_data.entsoe_url, key=f"energy:entsoe:prices:{zone.code}", headers={"SECURITY_TOKEN": token},
                 params={"documentType": "A44", "in_Domain": zone.eic, "out_Domain": zone.eic,
                         "periodStart": fmt(start), "periodEnd": fmt(end)})
    return parse_entsoe(r.content)


# -- Energinet (fallback) ---------------------------------------------------------------------------------------------

def fetch_prices(http: Http, settings: Settings, now: datetime, areas: list[str]) -> list[dict]:
    """Energinet's 15-minute day-ahead prices for the given areas over the same window."""
    start, end = _window(settings, now)
    r = http.get(settings.energy_data.prices_url, key=FIXTURE_KEY, params={
        "start": start.astimezone(DK).strftime("%Y-%m-%dT%H:%M"),
        "end": end.astimezone(DK).strftime("%Y-%m-%dT%H:%M"),
        "filter": json.dumps({"PriceArea": areas}, separators=(",", ":")),
        "sort": "TimeUTC asc",
        "limit": 20000,
    })
    return r.json().get("records") or []


def energinet_points(records: list[dict]) -> dict[str, list[tuple[datetime, float]]]:
    out: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    for rec in records:
        area, t, price = rec.get("PriceArea"), rec.get("TimeUTC"), rec.get("DayAheadPriceEUR")
        if area and t and price is not None:
            out[area].append((datetime.fromisoformat(t).replace(tzinfo=timezone.utc), float(price)))
    return out


# -- storage ----------------------------------------------------------------------------------------------------------

def daily(points: list[tuple[datetime, float]], tz: str) -> dict[str, list[float]]:
    """Local date -> that day's prices."""
    zone = ZoneInfo(tz)
    out: dict[str, list[float]] = defaultdict(list)
    for t, price in points:
        out[t.astimezone(zone).date().isoformat()].append(price)
    return out


def save(store: Store, source: str, zone: str, days: dict[str, list[float]], now: datetime) -> int:
    rows = []
    for day, prices in days.items():
        for metric, value in (("price_mean", sum(prices) / len(prices)), ("price_min", min(prices)), ("price_max", max(prices))):
            rows.append((source, metric, zone, day, round(value, 2), len(prices), iso(now)))
    with store.conn:
        store.conn.executemany(
            "INSERT INTO energy_daily(source, metric, zone, day, value, points, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(source, metric, zone, day) DO UPDATE SET value = excluded.value, points = excluded.points, "
            "updated_at = excluded.updated_at",
            rows,
        )
    return len(days)


def update(store: Store, http: Http, settings: Settings, now: datetime) -> str:
    """Fetch and store the shown zones' prices: ENTSO-E first, Energinet for what that leaves out. Never raises:
    returns a line for the run log."""
    cfg = settings.energy_data
    zones = [z for z in cfg.price_zones if z.show]
    if not cfg.enabled or not zones:
        return "off"
    tz = settings.site.timezone
    token = os.environ.get(cfg.token_env, "") or ("replay" if http.mode == "replay" else "")
    done, notes, n = set(), [], 0
    if token and cfg.entsoe_url:
        for z in zones:
            if not z.eic:
                continue
            try:
                days = daily(fetch_entsoe(http, settings, z, now, token), tz)
            except FetchError as e:
                notes.append(f"{z.code}: {e}")
                continue
            except Exception as e:  # a changed response must not stop the publish
                notes.append(f"{z.code}: {type(e).__name__}")
                continue
            if days:
                n += save(store, ENTSOE, z.code, days, now)
                done.add(z.code)
    else:
        notes.append(f"no {cfg.token_env}")
    fallback = [z for z in zones if z.code not in done and z.energinet]
    if fallback and cfg.prices_url:
        try:
            by_area = energinet_points(fetch_prices(http, settings, now, [z.energinet for z in fallback]))
            for z in fallback:
                if by_area.get(z.energinet):
                    n += save(store, ENERGINET, z.code, daily(by_area[z.energinet], tz), now)
                    done.add(z.code)
        except Exception as e:
            notes.append(f"Energinet: {e if isinstance(e, FetchError) else type(e).__name__}")
    missing = [z.code for z in zones if z.code not in done]
    line = f"{n} zone-days of day-ahead prices ({len(done)} of {len(zones)} zones)"
    if missing:
        line += f"; not updated: {', '.join(missing)}"
    return line + (f" [{'; '.join(notes)}]" if notes else "")


def block(store: Store, settings: Settings, now: datetime) -> dict | None:
    """The edition's `energy_data`: each shown zone's latest day up to today (mean, min, max) and its daily means
    over the sparkline's days. ENTSO-E's figure wins where both sources have a day. None until there is data."""
    cfg = settings.energy_data
    zones = [z for z in cfg.price_zones if z.show]
    if not cfg.enabled or not zones:
        return None
    today = now.astimezone(ZoneInfo(settings.site.timezone)).date().isoformat()
    rows = store.conn.execute(
        "SELECT source, metric, zone, day, value, points FROM energy_daily WHERE day <= ? ORDER BY day", (today,)
    ).fetchall()
    found: dict[tuple[str, str, str], dict] = defaultdict(dict)  # (source, zone, day) -> metrics
    for r in rows:
        f = found[(r["source"], r["zone"], r["day"])]
        f[r["metric"]], f["points"], f["source"] = r["value"], r["points"], r["source"]
    by: dict[str, dict[str, dict]] = defaultdict(dict)
    for z in zones:
        # Energinet rows stored before ENTSO-E (2026-11-27) carry Energinet's area code ("DE" for DE-LU).
        candidates = [(ENTSOE, z.code), (ENERGINET, z.code), (ENERGINET, z.energinet)]
        for day in sorted({d for (s, zc, d) in found if (s, zc) in candidates}):
            best = next((found[(s, zc, day)] for s, zc in candidates if (s, zc, day) in found and "price_mean" in found[(s, zc, day)]), None)
            if best:
                by[z.code][day] = best
    days = sorted({d for z in zones for d in by.get(z.code, {})})
    if not days:
        return None
    latest = days[-1]
    areas, used = [], set()
    for z in zones:
        zd = by.get(z.code, {})
        if latest not in zd:
            continue
        d = zd[latest]
        used.add(d["source"])
        series = [{"date": day, "value": zd[day]["price_mean"]} for day in days[-cfg.days:] if day in zd]
        areas.append({"code": z.code, "label": z.label, "mean": d["price_mean"], "min": d["price_min"], "max": d["price_max"],
                      "partial": d["points"] < cfg.min_points, "source": d["source"], "series": series})
    if not areas:
        return None
    sources = [{"key": s, "name": SOURCES[s][0], "url": SOURCES[s][1]} for s in (ENTSOE, ENERGINET) if s in used]
    return {"kind": "day_ahead_prices", "day": latest, "unit": "EUR/MWh", "sources": sources,
            "source": sources[0]["name"], "url": sources[0]["url"], "days": cfg.days, "areas": areas}
