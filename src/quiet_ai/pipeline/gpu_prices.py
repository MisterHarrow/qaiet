"""GPU prices for the AI desk: what renting the AI accelerators costs per GPU-hour at the big clouds.

Each provider's on-demand Linux price of each configured machine, every region; the table shows the cheapest
region's machine price divided by its GPUs.
- Microsoft Azure: the Retail Prices API, official and keyless (one filtered request).
- AWS: the Price List API, signed with Benjamin's key (SigV4; one request per instance type). The key and the
  signature travel in headers only, so they are in no URL, log or fixture.
- Google Cloud: the Billing Catalog of Compute Engine, with Benjamin's API key in the X-goog-api-key header. Google
  bills a GPU machine in parts (GPUs, vCPUs, memory), so a price needs all three in one region.
Each provider is fetched on its own: one failing, or without its key, leaves the others. A daily snapshot is kept
(gpu_prices). No model calls; never labeled or part of the sentiment index.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from quiet_ai.config import GpuProvider, Settings
from quiet_ai.http import FetchError, Http
from quiet_ai.store.db import Store, iso

AZURE, AWS, GCP = "azure", "aws", "gcp"
SOURCES = {AZURE: ("Microsoft Azure", "https://azure.microsoft.com/pricing/details/virtual-machines/linux/")}


# -- AWS ----------------------------------------------------------------------------------------------------------

def sigv4(method: str, host: str, path: str, query: str, headers: dict[str, str], body: bytes, region: str, service: str,
          key_id: str, secret: str, amz_date: str) -> str:
    """The Authorization header of AWS Signature Version 4. `headers` are the signed ones (lowercase names), including
    host and x-amz-date. Checked against AWS's published test case (tests/test_gpu_prices.py)."""
    names = sorted(headers)
    canonical = "\n".join([method, path, query] + [f"{h}:{headers[h].strip()}" for h in names] + ["", ";".join(names),
                           hashlib.sha256(body).hexdigest()])
    day = amz_date[:8]
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = hmac.new(f"AWS4{secret}".encode(), day.encode(), hashlib.sha256).digest()
    for part in (region, service, "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={';'.join(names)}, Signature={sig}"


def aws_rows(http: Http, settings: Settings, key_id: str, secret: str, itype: str, now: datetime | None = None) -> list[tuple[str, float]]:
    """(region, USD per instance-hour): on-demand Linux, shared tenancy, no pre-installed software, every region."""
    cfg = settings.gpu_prices
    host = cfg.aws_url.split("//", 1)[1].strip("/")
    out, token, page = [], None, 0
    while page < cfg.max_pages:
        req = {"ServiceCode": "AmazonEC2", "FormatVersion": "aws_v1", "MaxResults": 100, "Filters": [
            {"Type": "TERM_MATCH", "Field": f, "Value": v} for f, v in (
                ("instanceType", itype), ("operatingSystem", "Linux"), ("tenancy", "Shared"),
                ("preInstalledSw", "NA"), ("capacitystatus", "Used"))]}
        if token:
            req["NextToken"] = token
        body = json.dumps(req).encode()
        amz_date = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
        signed = {"content-type": "application/x-amz-json-1.1", "host": host, "x-amz-date": amz_date,
                  "x-amz-target": "AWSPriceListService.GetProducts"}
        auth = sigv4("POST", host, "/", "", signed, body, "us-east-1", "pricing", key_id, secret, amz_date)
        data = http.post(cfg.aws_url, key=f"gpu:aws:{itype}:{page}", body=body, headers={
            "Content-Type": signed["content-type"], "X-Amz-Date": amz_date, "X-Amz-Target": signed["x-amz-target"],
            "Authorization": auth}).json()
        for raw in data.get("PriceList") or []:
            p = json.loads(raw) if isinstance(raw, str) else raw
            attrs = (p.get("product") or {}).get("attributes") or {}
            region = attrs.get("location") or attrs.get("regionCode")
            for term in ((p.get("terms") or {}).get("OnDemand") or {}).values():
                for dim in (term.get("priceDimensions") or {}).values():
                    usd = float((dim.get("pricePerUnit") or {}).get("USD") or 0)
                    if usd > 0 and dim.get("unit") == "Hrs":
                        out.append((region, usd))
        token, page = data.get("NextToken"), page + 1
        if not token:
            break
    return out


def aws_best(http: Http, settings: Settings, key_id: str, secret: str, now: datetime | None = None) -> list[dict]:
    out = []
    for g in settings.gpu_prices.gpus:
        if not g.aws_type:
            continue
        rows = aws_rows(http, settings, key_id, secret, g.aws_type, now)
        if rows:
            region, usd = min(rows, key=lambda r: (r[1], r[0] or ""))
            out.append({"gpu": g.label, "provider": AWS, "sku": g.aws_type, "region": region, "machine_hour": round(usd, 4),
                        "gpus": g.gpus, "per_gpu": round(usd / g.gpus, 4)})
    return out


# -- Google Cloud ---------------------------------------------------------------------------------------------------

def gcp_skus(http: Http, settings: Settings, api_key: str) -> list[dict]:
    """Compute Engine's on-demand SKUs whose description holds any configured part (GPU, core, RAM)."""
    cfg = settings.gpu_prices
    wanted = {w.lower() for g in cfg.gpus for w in (g.gcp_gpu_sku, g.gcp_core_sku, g.gcp_ram_sku) if w}
    out, token, page = [], None, 0
    while page < cfg.gcp_max_pages:
        params = {"currencyCode": "USD", "pageSize": 5000}
        if token:
            params["pageToken"] = token
        data = http.get(cfg.gcp_url, key=f"gpu:gcp:{page}", params=params, headers={"X-goog-api-key": api_key}).json()
        for s in data.get("skus") or []:
            d = (s.get("description") or "").lower()
            if (s.get("category") or {}).get("usageType") == "OnDemand" and any(w in d for w in wanted):
                out.append(s)
        token, page = data.get("nextPageToken"), page + 1
        if not token:
            break
    return out


def _gcp_price(sku: dict) -> float | None:
    for pi in sku.get("pricingInfo") or []:
        rates = (pi.get("pricingExpression") or {}).get("tieredRates") or []
        if rates:
            up = rates[-1].get("unitPrice") or {}
            return int(up.get("units") or 0) + (up.get("nanos") or 0) / 1e9
    return None


def gcp_best(skus: list[dict], settings: Settings) -> tuple[list[dict], list[str]]:
    """Per configured GPU: the cheapest region where its GPU, core and RAM SKUs are all priced; the machine's price
    per hour divided by its GPUs. Also notes for the run log: what was missing, so the patterns can be tuned."""
    out, notes = [], []
    for g in settings.gpu_prices.gpus:
        if not (g.gcp_gpu_sku and g.gcp_core_sku and g.gcp_ram_sku and g.gcp_vcpus and g.gcp_ram_gb):
            continue
        parts: dict[str, dict[str, float]] = {"gpu": {}, "core": {}, "ram": {}}
        for s in skus:
            d = (s.get("description") or "").lower()
            price = _gcp_price(s)
            if price is None:
                continue
            for part, pattern in (("gpu", g.gcp_gpu_sku), ("core", g.gcp_core_sku), ("ram", g.gcp_ram_sku)):
                if pattern.lower() in d and not any(x in d for x in ("spot", "preemptible", "commit", "dws", "calendar", "reserv")):
                    for region in s.get("serviceRegions") or []:
                        cur = parts[part].get(region)
                        parts[part][region] = price if cur is None else min(cur, price)
        regions = set(parts["gpu"]) & set(parts["core"]) & set(parts["ram"])
        if not regions:
            notes.append(f"{g.label}: no region with all of " + ", ".join(f"{k} ({len(v)} regions)" for k, v in parts.items()))
            continue
        def machine(r):
            return parts["gpu"][r] * g.gcp_gpus + parts["core"][r] * g.gcp_vcpus + parts["ram"][r] * g.gcp_ram_gb
        region = min(sorted(regions), key=machine)
        hour = machine(region)
        out.append({"gpu": g.label, "provider": GCP, "sku": f"{g.gcp_gpus}x {g.gcp_gpu_sku}", "region": region,
                    "machine_hour": round(hour, 4), "gpus": g.gcp_gpus, "per_gpu": round(hour / g.gcp_gpus, 4)})
    return out, notes


# -- Azure ----------------------------------------------------------------------------------------------------------


def azure_rows(http: Http, settings: Settings) -> list[dict]:
    """Azure's on-demand Linux prices of the configured machines, every region (following NextPageLink)."""
    cfg = settings.gpu_prices
    skus = [g.azure_sku for g in cfg.gpus if g.azure_sku]
    flt = ("serviceName eq 'Virtual Machines' and priceType eq 'Consumption' and ("
           + " or ".join(f"armSkuName eq '{s}'" for s in skus) + ")")
    url, params, out, pages = cfg.azure_url, {"$filter": flt}, [], 0
    while url and pages < cfg.max_pages:
        data = http.get(url, key=f"gpu:azure:{pages}", params=params).json()
        out += data.get("Items") or []
        url, params, pages = data.get("NextPageLink"), None, pages + 1
    return [r for r in out if usable(r)]


def usable(r: dict) -> bool:
    """An on-demand Linux price per hour: not Windows, spot or low-priority capacity."""
    return (r.get("unitOfMeasure") == "1 Hour" and "Windows" not in (r.get("productName") or "")
            and "Spot" not in (r.get("skuName") or "") and "Low Priority" not in (r.get("skuName") or "")
            and (r.get("retailPrice") or 0) > 0)


def cheapest(rows: list[dict], settings: Settings) -> list[dict]:
    """Per configured GPU: the cheapest region's on-demand Linux machine price and the price per GPU-hour."""
    out = []
    for g in settings.gpu_prices.gpus:
        mine = [r for r in rows if r.get("armSkuName") == g.azure_sku and usable(r)]
        if not mine:
            continue
        best = min(mine, key=lambda r: (r["retailPrice"], r.get("armRegionName") or ""))
        out.append({"gpu": g.label, "provider": AZURE, "sku": g.azure_sku, "region": best.get("location") or best.get("armRegionName"),
                    "machine_hour": round(best["retailPrice"], 4), "gpus": g.gpus,
                    "per_gpu": round(best["retailPrice"] / g.gpus, 4), "regions": len({r.get("armRegionName") for r in mine})})
    return out


def _save(store: Store, settings: Settings, rows: list[dict], now: datetime) -> None:
    day = now.astimezone(ZoneInfo(settings.site.timezone)).date().isoformat()
    with store.conn:
        store.conn.executemany(
            "INSERT INTO gpu_prices(day, provider, gpu, sku, region, machine_hour, gpus, per_gpu, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(day, provider, gpu) DO UPDATE SET sku = excluded.sku, region = excluded.region, machine_hour = excluded.machine_hour, "
            "gpus = excluded.gpus, per_gpu = excluded.per_gpu, updated_at = excluded.updated_at",
            [(day, b["provider"], b["gpu"], b["sku"], b["region"], b["machine_hour"], b["gpus"], b["per_gpu"], iso(now)) for b in rows],
        )


def _line(name: str, rows: list[dict]) -> str:
    return f"{name} " + (", ".join(f"{r['gpu']} ${r['per_gpu']:.2f} ({r['region']})" for r in rows) if rows else "no prices")


def update(store: Store, http: Http, settings: Settings, now: datetime) -> str:
    """Fetch and store today's prices, each provider on its own. Never raises: returns a line for the run log, naming
    what each provider gave (prices, regions, missing parts; never a key)."""
    cfg = settings.gpu_prices
    if not cfg.enabled or not cfg.gpus:
        return "off"
    replay = http.mode == "replay"
    lines = []
    try:
        rows = cheapest(azure_rows(http, settings), settings)
        _save(store, settings, rows, now)
        lines.append(_line("Azure", rows))
    except FetchError as e:
        lines.append(f"Azure not updated ({e})")
    except Exception as e:  # a changed response must not stop the publish
        lines.append(f"Azure not updated ({type(e).__name__})")
    key_id, secret = os.environ.get(cfg.aws_key_env, "").strip(), os.environ.get(cfg.aws_secret_env, "").strip()
    if (key_id and secret) or replay:
        try:
            rows = aws_best(http, settings, key_id or "replay", secret or "replay", now)
            _save(store, settings, rows, now)
            lines.append(_line("AWS", rows))
        except FetchError as e:
            lines.append(f"AWS not updated ({e})")
        except Exception as e:
            lines.append(f"AWS not updated ({type(e).__name__})")
    else:
        lines.append("AWS: no key")
    api_key = next((os.environ.get(n, "").strip() for n in cfg.gcp_key_envs if os.environ.get(n, "").strip()), "")
    if api_key or replay:
        try:
            rows, notes = gcp_best(gcp_skus(http, settings, api_key or "replay"), settings)
            _save(store, settings, rows, now)
            lines.append(_line("Google Cloud", rows) + (f" [{'; '.join(notes)}]" if notes else ""))
        except FetchError as e:
            lines.append(f"Google Cloud not updated ({e})")
        except Exception as e:
            lines.append(f"Google Cloud not updated ({type(e).__name__})")
    else:
        lines.append("Google Cloud: no key")
    return "; ".join(lines)


def block(store: Store, settings: Settings) -> dict | None:
    """The AI edition's `gpu_prices`: a table with one row per configured GPU and one column per configured provider.
    A cell is that provider's latest price per GPU-hour (cheapest region), with the region and machine for its hover
    text, or None. A provider with no prices at all carries its note ("needs a key"). None until there is data."""
    cfg = settings.gpu_prices
    if not cfg.enabled:
        return None
    day = store.conn.execute("SELECT MAX(day) d FROM gpu_prices").fetchone()["d"]
    if not day:
        return None
    since = (datetime.fromisoformat(day) - timedelta(days=cfg.days - 1)).date().isoformat()
    providers = cfg.providers or [GpuProvider(key=AZURE, name=SOURCES[AZURE][0], url=SOURCES[AZURE][1])]
    latest = {}
    for p in providers:
        latest[p.key] = store.conn.execute("SELECT MAX(day) d FROM gpu_prices WHERE provider = ? AND day >= ?", (p.key, since)).fetchone()["d"]
    rows = []
    for g in cfg.gpus:
        cells = []
        for p in providers:
            r = store.conn.execute("SELECT * FROM gpu_prices WHERE provider = ? AND gpu = ? AND day = ?", (p.key, g.label, latest[p.key])).fetchone() \
                if latest[p.key] else None
            cells.append({"per_gpu": r["per_gpu"], "region": r["region"], "machine_hour": r["machine_hour"], "gpus": r["gpus"], "sku": r["sku"]}
                         if r else None)
        offered = {AZURE: bool(g.azure_sku), AWS: bool(g.aws_type), GCP: bool(g.gcp_gpu_sku)}
        why = [None if c else ("not offered" if not offered.get(p.key, True) else (p.note if not latest[p.key] else "no price today"))
               for c, p in zip(cells, providers)]
        if any(cells):
            rows.append({"gpu": g.label, "name": g.name or g.label, "cells": cells, "why": why})
    if not rows:
        return None
    cols = [{"key": p.key, "name": p.name, "url": p.url, "note": p.note if not latest[p.key] else "", "has": bool(latest[p.key])}
            for p in providers]
    cheapest = {r["gpu"]: min((c["per_gpu"] for c in r["cells"] if c), default=None) for r in rows}
    return {"day": day, "unit": "USD per GPU-hour", "providers": cols, "rows": rows, "cheapest": cheapest}
