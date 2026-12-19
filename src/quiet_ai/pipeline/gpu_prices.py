"""GPU prices for the AI desk: what renting the AI accelerators costs per GPU-hour at the big clouds.

Each provider's on-demand Linux price of each configured machine, every region; the table shows the cheapest
region's machine price divided by its GPUs.
- Microsoft Azure: the Retail Prices API, official and keyless (one filtered request).
- AWS: the Price List API, signed with Benjamin's key (SigV4; one request per instance type). The key and the
  signature travel in headers only, so they are in no URL, log or fixture.
- Google Cloud: the Billing Catalog of Compute Engine, with Benjamin's API key in the X-goog-api-key header. Google
  bills a GPU machine in parts (GPUs, vCPUs, memory), so a price needs all three in one region.
- Clouds based outside the US, each with a keyless price list (2026-11-29): Verda (Finland; its instance-types API,
  USD, per location), OVHcloud (France; the public order catalog, EUR, one price for every region) and E2E Networks
  (India; the schema.org offers on its pricing page, INR) and Hetzner (Germany; its GPU server page, EUR, hourly
  rate of servers that also carry a one-time setup fee; it rents RTX PRO cards, no H100-class chips). Euros and rupees become dollars at the ECB's daily
  reference rate. No cloud based in South America or Africa publishes GPU prices that can be fetched (checked
  2026-11-29); STACKIT (Germany) publishes prices but not which GPU a machine has.
- More, by Benjamin's choice (2026-11-30): Immers.cloud (Russia; its rate JSON, RUB per GPU-hour for the GPU alone,
  processors and memory extra), VK Cloud (Russia; its price list, RUB per minute including VAT, which is taken out),
  Cloud.ru (Russia, a Sberbank company; its tariff page, RUB per hour before VAT), GMI Cloud (founded in Taiwan, US
  headquarters; "from" prices per GPU-hour on its pricing page) and Latitude.sh (founded in Brazil; "starting at"
  prices of its GPU servers). Roubles become dollars at ExchangeRate-API's open daily rate (the ECB has none).
- And every other open one (Benjamin, 2026-11-30): Nebius (Netherlands; on-demand column of its prices page, USD),
  Hyperstack (UK; its on-demand table, USD), STACKIT (Germany; its public SKU catalog, EUR; GPU per flavor family
  from its docs), Exoscale (Switzerland; its opencompute price JSON, USD) and, for Africa, CloudAfrica and HOSTAFRICA
  (South Africa; monthly packages in rand before VAT, shown per hour as monthly / 730 and said so), plus CoreWeave
  (on-demand machine prices on its pricing page) and Lambda (its on-demand table per GPU-hour, 8-GPU machines), US.
- Alibaba Cloud (China; with Benjamin's read-only key, 2026-11-30): the ECS OpenAPI, signed with ACS3-HMAC-SHA256
  (`acs3`, checked against Alibaba's published example); DescribeInstanceTypes finds the GPU types, DescribePrice
  prices the one with the most GPUs pay-as-you-go in each configured region. Its website's robots.txt disallows
  /api/*, so only the signed API is used; the key and signature travel in headers only.
- Tencent Cloud (China; with Benjamin's read-only key, 2026-11-30): CVM DescribeZoneInstanceConfigInfos, signed with
  TC3-HMAC-SHA256 (`tc3`; its canonical request matches Tencent's published example), which lists each instance type
  with its pay-as-you-go price per zone. The website is behind a JS challenge, so only the API host is used.
- AWS without a key (2026-11-30): the per-region price files behind its on-demand pricing page (b0.p.awsstatic.com);
  the signed Price List API is used only if those fail and a key is set. Gcore (Luxembourg; the "GPU Cloud prices"
  table on its AI pricing page, first price per GPU = on demand; its API host disallows robots, so it isn't used) and
  NAVER Cloud (Korea; its GPU server page, KRW before VAT; only the L40S has a published price).
Each provider is fetched on its own: one failing, or without its key, leaves the others. A daily snapshot is kept
(gpu_prices). No model calls; never labeled or part of the sentiment index.
"""

from __future__ import annotations

from collections import defaultdict

import hashlib
import hmac
import json
import os
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from statistics import median
from urllib.parse import quote
from zoneinfo import ZoneInfo

from quiet_ai.config import GpuProvider, Settings
from quiet_ai.http import FetchError, Http
from quiet_ai.store.db import Store, iso

AZURE, AWS, GCP, VERDA, OVH, E2E, HETZNER = "azure", "aws", "gcp", "verda", "ovh", "e2e", "hetzner"
IMMERS, VK, CLOUDRU, GMI, LATITUDE = "immers", "vk", "cloudru", "gmi", "latitude"
NEBIUS, HYPERSTACK, STACKIT, EXOSCALE, CLOUDAFRICA, HOSTAFRICA = "nebius", "hyperstack", "stackit", "exoscale", "cloudafrica", "hostafrica"
COREWEAVE, LAMBDA, ALIBABA, TENCENT, GCORE, NAVER = "coreweave", "lambda", "alibaba", "tencent", "gcore", "naver"
EXOSCALE_SIZES = {"small": 1, "medium": 2, "large": 4, "huge": 8}  # GPUs per size, from Exoscale's pricing page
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


def _by_region(pairs) -> dict[str, float]:
    """(region, machine price) pairs -> each region's lowest price."""
    out: dict[str, float] = {}
    for region, usd in pairs:
        if region and (region not in out or usd < out[region]):
            out[region] = usd
    return out


def _best_row(gpu: str, provider: str, sku: str, gpus: int, regions: dict[str, float]) -> dict:
    """The cheapest region's row, carrying every region's machine price for the regional view."""
    region = min(sorted(regions), key=lambda r: regions[r])
    usd = regions[region]
    return {"gpu": gpu, "provider": provider, "sku": sku, "region": region, "machine_hour": round(usd, 4), "gpus": gpus,
            "per_gpu": round(usd / gpus, 4), "regions": {r: round(v, 4) for r, v in regions.items()}}


def aws_best(http: Http, settings: Settings, key_id: str, secret: str, now: datetime | None = None) -> list[dict]:
    out = []
    for g in settings.gpu_prices.gpus:
        if not g.aws_type:
            continue
        regions = _by_region(aws_rows(http, settings, key_id, secret, g.aws_type, now))
        if regions:
            out.append(_best_row(g.label, AWS, g.aws_type, g.aws_gpus or g.gpus, regions))
    return out


# -- Google Cloud ---------------------------------------------------------------------------------------------------

def gcp_skus(http: Http, settings: Settings, api_key: str) -> list[dict]:
    """Compute Engine's on-demand SKUs whose description holds any configured part (GPU, core, RAM)."""
    cfg = settings.gpu_prices
    wanted = {w.lower() for g in cfg.gpus for w in (g.gcp_gpu_sku, g.gcp_core_sku, g.gcp_ram_sku) if w}
    # The family fallback's matchers, and anything naming the family's first word beside cores or memory (so the run
    # log can show what Google calls them when nothing matches; "A3Ultra" has no space, which a plain substring missed).
    family = [_gcp_fallback(g, part) for g in cfg.gpus if g.gcp_family for part in ("gpu", "core", "ram")]
    loose = [re.compile(rf"\b{re.escape(g.gcp_family.split()[0].lower())}.*\b(cores?|cpus?|vcpus?|ram|memory)\b") for g in cfg.gpus if g.gcp_family]
    # And, for the run log's candidates, anything naming a number from the chip's label ("6000" in RTX PRO 6000).
    loose += [re.compile(rf"\b{re.escape(w)}\b") for g in cfg.gpus if g.gcp_family for w in g.label.lower().split() if re.search(r"\d", w)]
    out, token, page = [], None, 0
    while page < cfg.gcp_max_pages:
        params = {"currencyCode": "USD", "pageSize": 5000}
        if token:
            params["pageToken"] = token
        data = http.get(cfg.gcp_url, key=f"gpu:gcp:{page}", params=params, headers={"X-goog-api-key": api_key}).json()
        for s in data.get("skus") or []:
            d = (s.get("description") or "").lower()
            usage = (s.get("category") or {}).get("usageType") or ""
            # On-demand SKUs of any configured part; for a machine family, also its other non-spot, non-commitment
            # SKUs (flex-start / DWS), since Google sells A4 and A3 Ultra without on-demand capacity (2026-12-01).
            fam_hit = any(rx.search(d) for rx in family + loose)
            if (usage == "OnDemand" and (any(w in d for w in wanted) or fam_hit)) or \
                    (fam_hit and usage not in ("Preemptible",) and not usage.startswith("Commit")):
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


_GCP_SKIP = ("spot", "preemptible", "commit", "dws", "calendar", "reserv", "flex")


def _gcp_fallback(g, part: str):
    """A matcher for a part by machine family when its exact pattern finds nothing (see GpuMachine.gcp_family)."""
    fam = r"\s*".join(re.escape(w) for w in g.gcp_family.lower().split())
    if part == "gpu":
        # Every word of the chip's name, in any order ("RTX PRO 6000", "RTX 6000 Pro"), not a core or memory SKU; Google's
        # GPU SKUs don't always say "GPU" (2026-12-01).
        words = "".join(rf"(?=.*\b{re.escape(w)}\b)" for w in g.label.lower().split())
        return re.compile(rf"^{words}(?!.*\b(cores?|cpus?|vcpus?|ram|memory)\b)")
    word = r"(cores?|cpus?|vcpus?)" if part == "core" else r"(ram|memory)"
    return re.compile(rf"\b{fam}\b.*\b{word}\b")


def gcp_best(skus: list[dict], settings: Settings) -> tuple[list[dict], list[str]]:
    """Per configured GPU: the cheapest region where its GPU, core and RAM SKUs are all priced; the machine's price
    per hour divided by its GPUs. A part whose exact pattern finds nothing is looked for by machine family (and named
    in the notes, so the pattern can be pinned). Also notes for the run log: what was missing."""
    out, notes = [], []
    every = [(s, (s.get("description") or "").lower(), _gcp_price(s)) for s in skus]
    every = [(s, d, p) for s, d, p in every if p is not None]
    usable = [(s, d, p) for s, d, p in every if (s.get("category") or {}).get("usageType", "OnDemand") == "OnDemand"
              and not any(x in d for x in _GCP_SKIP)]
    # Flex-start (DWS) prices: Google's way to rent A4 and A3 Ultra without a reservation; used only for a part that has
    # no on-demand price, and the row says so.
    flex = [(s, d, p) for s, d, p in every if (s not in [u[0] for u in usable]) and not any(x in d for x in ("spot", "preemptible", "commit"))
            and (s.get("category") or {}).get("usageType") not in ("Preemptible",) and not ((s.get("category") or {}).get("usageType") or "").startswith("Commit")]
    for g in settings.gpu_prices.gpus:
        if not (g.gcp_vcpus and g.gcp_ram_gb and (g.gcp_family or (g.gcp_gpu_sku and g.gcp_core_sku and g.gcp_ram_sku))):
            continue
        parts: dict[str, dict[str, float]] = {}
        flexed = []
        for part, pattern in (("gpu", g.gcp_gpu_sku), ("core", g.gcp_core_sku), ("ram", g.gcp_ram_sku)):
            def collect(match, pool=None):
                found, used = {}, set()
                for s, d, price in (usable if pool is None else pool):
                    if match(d):
                        used.add(s.get("description"))
                        for region in s.get("serviceRegions") or []:
                            found[region] = price if region not in found else min(found[region], price)
                return found, used
            found, _ = collect(lambda d, p=pattern: bool(p) and p.lower() in d)
            if not found and g.gcp_family:
                rx = _gcp_fallback(g, part)
                found, used = collect(lambda d: bool(rx.search(d)) and not (part == "gpu" and "plus" in d))
                if found:
                    notes.append(f"{g.label} {part} found by family: {'; '.join(sorted(used))[:200]}")
            if not found and g.gcp_family:  # no on-demand price: the flex-start one, said so
                rx = _gcp_fallback(g, part)
                found, used = collect(lambda d, p=pattern: (bool(p) and p.lower() in d) or (bool(rx.search(d)) and not (part == "gpu" and "plus" in d)), flex)
                if found:
                    flexed.append(part)
                    notes.append(f"{g.label} {part} from flex-start: {'; '.join(sorted(used))[:200]}")
            parts[part] = found
        # A "gpu slice" SKU is one GPU with its share of the machine's processors and memory (Google's A4: "A4 Nvidia
        # B200 (1 gpu slice)"), so it is the whole price per GPU and no core or RAM parts are needed.
        sliced = bool(parts["gpu"]) and not (parts["core"] and parts["ram"]) and \
            any("gpu slice" in d for s_, d, _ in usable if _gcp_fallback(g, "gpu").search(d) or (g.gcp_gpu_sku and g.gcp_gpu_sku.lower() in d))
        if sliced:
            out.append(_best_row(g.label, GCP, f"{g.gcp_gpus}x {g.label} (Google bills it per GPU slice, processors and memory included)",
                                 g.gcp_gpus, {r: v * g.gcp_gpus for r, v in parts["gpu"].items()}))
            notes.append(f"{g.label}: priced per GPU slice")
            continue
        regions = set(parts["gpu"]) & set(parts["core"]) & set(parts["ram"])
        if not regions:
            notes.append(f"{g.label}: no region with all of " + ", ".join(f"{k} ({len(v)} regions)" for k, v in parts.items()))
            if g.gcp_family:  # name the candidates, so the pattern can be pinned from the run log
                first = g.gcp_family.split()[0].lower()
                nums = [w for w in g.label.lower().split() if re.search(r"\d", w)]
                seen = sorted({f"{(sk.get('description') or '').split(' running in ')[0]} [{(sk.get('category') or {}).get('usageType')}]"
                               for sk, d, _ in every if (first in d or g.label.lower() in d or any(re.search(rf"\b{re.escape(n)}\b", d) for n in nums))})
                notes.append(f"{g.label} candidates: {'; '.join(seen)[:900] or 'none'}")
            continue
        def machine(r):
            return parts["gpu"][r] * g.gcp_gpus + parts["core"][r] * g.gcp_vcpus + parts["ram"][r] * g.gcp_ram_gb
        sku = f"{g.gcp_gpus}x {g.gcp_gpu_sku or g.label}" + (", flex-start price (Google has no on-demand capacity for it)" if flexed else "")
        out.append(_best_row(g.label, GCP, sku, g.gcp_gpus, {r: machine(r) for r in regions}))
    return out, notes


# -- Verda, OVHcloud, E2E Networks ------------------------------------------------------------------------------------

def ecb_rates(http: Http, settings: Settings) -> dict[str, float]:
    """The ECB's euro reference rates of the latest working day: {'USD': 1.09, 'INR': 92.1, ...} per euro."""
    root = ET.fromstring(http.get(settings.gpu_prices.fx_url, key="gpu:ecb").content)
    return {c.get("currency"): float(c.get("rate")) for c in root.iter() if c.tag.endswith("Cube") and c.get("currency")}


def _native(symbol: str, amount: float) -> str:
    return f"{symbol}{amount:,.2f} an hour"


def verda_best(data: list[dict], settings: Settings) -> list[dict]:
    """Per configured GPU: Verda's largest machine of that GPU (confidential-computing variants left out), priced in
    each of its locations."""
    out = []
    for g in settings.gpu_prices.gpus:
        if not g.verda_model:
            continue
        mine = [x for x in data if isinstance(x, dict) and x.get("model") == g.verda_model and ".CC" not in (x.get("instance_type") or "")
                and (x.get("gpu") or {}).get("number_of_gpus")]
        if not mine:
            continue
        top = max(mine, key=lambda x: (x["gpu"]["number_of_gpus"], -float(x.get("price_per_hour") or 0)))
        n = int(top["gpu"]["number_of_gpus"])
        regions = _by_region((lp.get("location_code"), float(lp["price_per_hour"])) for lp in top.get("location_prices") or []
                             if float(lp.get("price_per_hour") or 0) > 0)
        if not regions and float(top.get("price_per_hour") or 0) > 0:
            regions = {"Finland": float(top["price_per_hour"])}
        if regions:
            out.append(_best_row(g.label, VERDA, top["instance_type"], n, regions))
    return out


def ovh_best(catalog: dict, settings: Settings, usd_per_eur: float) -> list[dict]:
    """Per configured GPU: OVHcloud's largest pay-as-you-go instance of that GPU. Prices are in units of 1e-8 EUR per
    hour, without VAT, and the same in every region."""
    out = []
    for g in settings.gpu_prices.gpus:
        if not g.ovh_model:
            continue
        mine = []
        for a in catalog.get("addons") or []:
            gpu = ((a.get("blobs") or {}).get("technical") or {}).get("gpu") or {}
            if gpu.get("model") != g.ovh_model or not re.fullmatch(r"[a-z0-9]+-\d+\.consumption", a.get("planCode") or ""):
                continue
            price = next((p.get("price") for p in a.get("pricings") or [] if p.get("intervalUnit") == "hour"), None)
            if price and gpu.get("number"):
                mine.append((int(gpu["number"]), price / 1e8, a["planCode"].split(".")[0]))
        if mine:
            n, eur, plan = max(mine, key=lambda m: (m[0], -m[1]))
            row = _best_row(g.label, OVH, f"{plan}, {_native('€', eur)}", n, {"all regions": eur * usd_per_eur})
            out.append(row)
    return out


def e2e_offers(html: str) -> list[dict]:
    """The schema.org Offer objects in a page's JSON-LD blocks."""
    out = []

    def walk(o):
        if isinstance(o, dict):
            if o.get("@type") == "Offer":
                out.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.S):
        try:
            walk(json.loads(block))
        except ValueError:
            continue
    return out


def e2e_best(offers: list[dict], settings: Settings, usd_per_inr: float) -> list[dict]:
    """Per configured GPU: E2E Networks' hourly price of a one-GPU instance (rupees, before GST), matched by the end of
    the offer's URL."""
    out = []
    for g in settings.gpu_prices.gpus:
        if not g.e2e_slug:
            continue
        for o in offers:
            spec = o.get("priceSpecification") or {}
            inr = float(spec.get("price") or o.get("price") or 0)
            if (o.get("url") or "").rstrip("/").endswith("/" + g.e2e_slug) and inr > 0 and "hour" in (spec.get("unitText") or "hour") \
                    and (o.get("priceCurrency") or spec.get("priceCurrency")) == "INR":
                out.append(_best_row(g.label, E2E, f"{o.get('name') or g.e2e_slug}, {_native('₹', inr)}", 1, {"India": inr * usd_per_inr}))
                break
    return out


def hetzner_servers(html: str) -> list[dict]:
    """Hetzner's GPU servers from its page: [{'name': 'GEX430', 'eur_hour': 5.7676, 'gpus': 4, 'gpu': 'RTX PRO 6000
    Blackwell Max-Q'}], each server once (its card; the details further down repeat it)."""
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).replace("™", "").replace("&amp;", "&")
    out, seen = [], set()
    for m in re.finditer(r"€\s?([\d,]+\.\d+) per hour", text):
        names = re.findall(r"\b(GEX\d+)\b", text[max(0, m.start() - 400):m.start()])
        gpu = re.search(r"(?:(\d+)x )?NVIDIA ([A-Za-z0-9 .-]+?)\s*(?:▪|\d+ GB)", text[m.end():m.end() + 600])
        if not names or not gpu or names[-1] in seen:
            continue
        seen.add(names[-1])
        out.append({"name": names[-1], "eur_hour": float(m.group(1).replace(",", "")), "gpus": int(gpu.group(1) or 1),
                    "gpu": gpu.group(2).strip()})
    return out


def hetzner_best(servers: list[dict], settings: Settings, usd_per_eur: float) -> list[dict]:
    """Per configured GPU: Hetzner's server with the most of that GPU, at its hourly rate (euros, before VAT; hourly
    servers also pay a one-time setup fee, named in the hover text)."""
    out = []
    for g in settings.gpu_prices.gpus:
        if not g.hetzner_gpu:
            continue
        mine = [x for x in servers if x["gpu"].startswith(g.hetzner_gpu)]
        if mine:
            top = max(mine, key=lambda x: (x["gpus"], -x["eur_hour"]))
            out.append(_best_row(g.label, HETZNER, f"{top['name']}, {_native('€', top['eur_hour'])} plus a one-time setup fee", top["gpus"],
                                 {"Germany and Finland": top["eur_hour"] * usd_per_eur}))
    return out


def _text(html: str) -> str:
    """A page's visible text on one line: scripts, styles and tags dropped, spaces collapsed."""
    html = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", html).replace("&nbsp;", " ").replace("&#160;", " ").replace("&amp;", "&").replace("™", "")
    return re.sub(r"\s+", " ", text).replace("\u00a0", " ")


def _num(s: str) -> float:
    """'1 586 000', '18,36', '1,230.50' -> float (a comma is a decimal mark when two digits follow it at the end)."""
    s = s.replace(" ", "").replace("\u00a0", "").replace("\u202f", "")
    if re.search(r",\d{1,2}$", s) and "." not in s:
        s = s.replace(",", ".")
    return float(s.replace(",", ""))


def rub_per_usd(http: Http, settings: Settings) -> float:
    data = http.get(settings.gpu_prices.rub_url, key="gpu:rub").json()
    if data.get("result") != "success" or not (data.get("rates") or {}).get("RUB"):
        raise ValueError("no rouble rate")
    return float(data["rates"]["RUB"])


def immers_best(rates: dict, settings: Settings, usd_per_rub: float) -> list[dict]:
    """Immers.cloud's price of the GPU alone per hour (roubles; processors and memory are billed on top)."""
    out = []
    for g in settings.gpu_prices.gpus:
        raw = rates.get(f"{g.immers_key}GPUPerHour") if g.immers_key else None
        if raw:
            rub = _num(re.sub(r"[^\d,. ]", "", raw).strip())
            if rub > 0:
                out.append(_best_row(g.label, IMMERS, f"the GPU alone, {_native('₽', rub)}; processors and memory extra", 1,
                                     {"Russia": rub * usd_per_rub}))
    return out


def vk_best(html: str, settings: Settings, usd_per_rub: float) -> list[dict]:
    """VK Cloud's largest GPU server of each GPU: its price per minute (roubles, including VAT) times 60, VAT taken out."""
    text, out = _text(html), []
    flavors = [(m.group(1), m.group(2), int(m.group(3)), _num(m.group(4)))
               for m in re.finditer(r"(GPU[\w]*-\d+-\d+-([A-Za-z0-9]+)-(\d+)) \([^)]*\) 1 шт ([\d ,]+?) ₽", text)]
    vat = 1 + settings.gpu_prices.ru_vat
    for g in settings.gpu_prices.gpus:
        mine = [f for f in flavors if g.vk_gpu and f[1] == g.vk_gpu]
        if mine:
            name, _, n, per_min = max(mine, key=lambda f: (f[2], -f[3]))
            rub = per_min * 60 / vat
            out.append(_best_row(g.label, VK, f"{name}, {_native('₽', per_min * 60)} including VAT", n, {"Russia": rub * usd_per_rub}))
    return out


def cloudru_best(html: str, settings: Settings, usd_per_rub: float) -> list[dict]:
    """Cloud.ru's largest GPU machine of each GPU, its hourly price before VAT (roubles)."""
    text, out = _text(html), []
    machines = [(int(m.group(1)), m.group(2).strip(), _num(m.group(4)))
                for m in re.finditer(r"с GPU \d+ vCPU/\d+ G[Bb] RAM/(\d+) GPU (.+?) шт\. час (\d+) (\d+) (\d+)", text)]
    for g in settings.gpu_prices.gpus:
        mine = [x for x in machines if g.cloudru_gpu and x[1].startswith(g.cloudru_gpu)]
        if mine:
            n, gpu, rub = max(mine, key=lambda x: (x[0], -x[2]))
            out.append(_best_row(g.label, CLOUDRU, f"{n}x {gpu}, {_native('₽', rub)} before VAT", n, {"Russia": rub * usd_per_rub}))
    return out


def gmi_best(html: str, settings: Settings) -> list[dict]:
    """GMI Cloud's "from" price per GPU-hour (US dollars)."""
    text, out = _text(html), []
    found = {m.group(1): float(m.group(2)) for m in re.finditer(r"NVIDIA ([A-Z]+\d+)(?: GPU)? from \$([\d.]+) ?/GPU-hour", text)}
    for g in settings.gpu_prices.gpus:
        if g.gmi_gpu and found.get(g.gmi_gpu):
            out.append(_best_row(g.label, GMI, f"from ${found[g.gmi_gpu]:.2f} per GPU-hour", 1, {"GMI data centres": found[g.gmi_gpu]}))
    return out


def latitude_best(html: str, settings: Settings) -> list[dict]:
    """Latitude.sh's GPU servers: the "starting at" hourly price of the plan with the most of each GPU (US dollars)."""
    text, out = _text(html), []
    plans = [(m.group(1), int(m.group(2)), m.group(3).strip(), _num(m.group(4)))
             for m in re.finditer(r"Plan (\S+) GPU (\d+) x NVIDIA (.+?) VRAM .*?Starting At \$([\d,.]+)/hr", text)]
    for g in settings.gpu_prices.gpus:
        mine = [p for p in plans if g.latitude_gpu and g.latitude_gpu in p[2]]
        if mine:
            name, n, _, usd = max(mine, key=lambda p: (p[1], -p[3]))
            out.append(_best_row(g.label, LATITUDE, f"{name}, starting at ${usd:,.2f} an hour", n, {"Latitude.sh sites": usd}))
    return out


def nebius_best(html: str, settings: Settings) -> list[dict]:
    """Nebius's on-demand price per GPU-hour (the second price of each row; the first is spot)."""
    text, out, found = _text(html), [], {}
    for m in re.finditer(r"NVIDIA (?:HGX )?([A-Z]+[A-Z0-9]*(?: PRO \d+)?)(?: with \w+ CPU)? [\d-]+ [\d-]+ (?:from )?\$[\d.]+\**\s?(?:from )?\$([\d.]+)", text):
        price = float(m.group(2))
        found[m.group(1)] = min(price, found.get(m.group(1), price))
    for g in settings.gpu_prices.gpus:
        if g.nebius_gpu and found.get(g.nebius_gpu):
            out.append(_best_row(g.label, NEBIUS, f"on demand, ${found[g.nebius_gpu]:.2f} per GPU-hour", 1, {"Nebius regions": found[g.nebius_gpu]}))
    return out


def hyperstack_best(html: str, settings: Settings) -> list[dict]:
    """Hyperstack's on-demand price per GPU-hour (its first table, before reservation and spot prices)."""
    text = _text(html)
    text = text[:text.find("Reservation Pricing")] if "Reservation Pricing" in text else text
    found = {m.group(1).strip(): float(m.group(2)) for m in re.finditer(r"NVIDIA ([A-Za-z0-9 ]+?) \d+ \d+ \d+ \$([\d.]+)", text)}
    return [_best_row(g.label, HYPERSTACK, f"on demand, ${found[g.hyperstack_gpu]:.2f} per GPU-hour", 1, {"Hyperstack regions": found[g.hyperstack_gpu]})
            for g in settings.gpu_prices.gpus if g.hyperstack_gpu and found.get(g.hyperstack_gpu)]


def stackit_best(catalog: dict, settings: Settings, usd_per_eur: float) -> list[dict]:
    """STACKIT's largest GPU flavor of each family (not the "metro" variants), euros per hour, every region."""
    out = []
    rows = [x for x in catalog.get("services") or [] if x.get("category") == "Compute Engine GPU" and x.get("unitBilling") == "per hour"]
    for g in settings.gpu_prices.gpus:
        if not g.stackit_family:
            continue
        mine = []
        for x in rows:
            a = x.get("attributes") or {}
            m = re.fullmatch(rf"{re.escape(g.stackit_family)}\.\d+d\.g(\d+)", a.get("flavor") or "")
            if m and not a.get("metro") and float(x.get("price") or 0) > 0:
                mine.append((int(m.group(1)), a["flavor"], (x.get("region") or "").upper(), float(x["price"])))
        if mine:
            n = max(f[0] for f in mine)
            top = [f for f in mine if f[0] == n]
            regions = _by_region((r, eur * usd_per_eur) for _, _, r, eur in top)
            eur = min(f[3] for f in top)
            out.append(_best_row(g.label, STACKIT, f"{top[0][1]}, {_native('€', eur)} before VAT", n, regions))
    return out


def exoscale_best(prices: dict, settings: Settings) -> list[dict]:
    """Exoscale's largest instance of each GPU, US dollars per hour (its price list has CHF, EUR and USD)."""
    usd, out = prices.get("usd") or {}, []
    for g in settings.gpu_prices.gpus:
        if not g.exoscale_key:
            continue
        sizes = [(EXOSCALE_SIZES[size], size, float(usd[k])) for size in EXOSCALE_SIZES
                 if (k := f"running_gpu{g.exoscale_key}_{size}") in usd and float(usd[k]) > 0]
        if sizes:
            n, size, price = max(sizes)
            out.append(_best_row(g.label, EXOSCALE, f"GPU {g.exoscale_key} {size}, ${price:.2f} an hour", n, {"Exoscale zones": price}))
    return out


def cloudafrica_best(html: str, settings: Settings, usd_per_zar: float) -> list[dict]:
    """CloudAfrica's whole-GPU packages (not MIG slices): the one with the most GPUs, rand per month before VAT,
    per hour as monthly / month_hours."""
    text, out = _text(html), []
    counts = {"FULL": 1, "DUAL": 2, "QUAD": 4, "OCTA": 8}
    packs = [(m.group(2), counts[m.group(3)], m.group(1), _num(m.group(4)))
             for m in re.finditer(r"(CA-([A-Z0-9]+)-(FULL|DUAL|QUAD|OCTA)) GPU Profile .*?R([\d,]+(?:\.\d+)?) ?/month", text)]
    hours = settings.gpu_prices.month_hours
    for g in settings.gpu_prices.gpus:
        mine = [p for p in packs if g.cloudafrica_gpu and p[0] == g.cloudafrica_gpu]
        if mine:
            _, n, name, zar = max(mine, key=lambda p: (p[1], -p[3]))
            out.append(_best_row(g.label, CLOUDAFRICA, f"{name}, R{zar:,.0f} a month before VAT (shown per hour: / {hours:g})", n,
                                 {"South Africa": zar / hours * usd_per_zar}))
    return out


def hostafrica_best(html: str, settings: Settings, usd_per_zar: float) -> list[dict]:
    """HOSTAFRICA's GPU server with the whole card (the most video memory), rand per month, per hour as monthly /
    month_hours."""
    text, out = _text(html), []
    packs = [(m.group(1), _num(m.group(2)), m.group(3).strip(), int(m.group(4)))
             for m in re.finditer(r"(Neural \d+) R([\d,]+(?:\.\d+)?) ?/mo .*?NVIDIA ([A-Za-z0-9 ]+?) GPU (\d+) ?GB", text)]
    hours = settings.gpu_prices.month_hours
    for g in settings.gpu_prices.gpus:
        mine = [p for p in packs if g.hostafrica_gpu and p[2] == g.hostafrica_gpu]
        if mine:
            name, zar, _, _ = max(mine, key=lambda p: (p[3], -p[1]))
            out.append(_best_row(g.label, HOSTAFRICA, f"{name}, R{zar:,.0f} a month (shown per hour: / {hours:g})", 1,
                                 {"Johannesburg": zar / hours * usd_per_zar}))
    return out


def coreweave_best(html: str, settings: Settings) -> list[dict]:
    """CoreWeave's on-demand price per machine-hour (US dollars) and the machine's GPU count."""
    text, out, found = _text(html), [], {}
    for m in re.finditer(r"NVIDIA ([A-Za-z0-9 ]+?) On-Demand Price: \$([\d.,]+) / Hour.*?(\d+)(?:\^\d)? GPU Count", text):
        found.setdefault(m.group(1), (_num(m.group(2)), int(m.group(3))))
    for g in settings.gpu_prices.gpus:
        if g.coreweave_gpu and g.coreweave_gpu in found:
            usd, n = found[g.coreweave_gpu]
            out.append(_best_row(g.label, COREWEAVE, f"{n}x {g.coreweave_gpu}, ${usd:.2f} an hour on demand", n, {"CoreWeave regions": usd}))
    return out


def lambda_best(html: str, settings: Settings) -> list[dict]:
    """Lambda's on-demand price per GPU-hour, from the first table (its 8-GPU machines; tax not included)."""
    text, out, found = _text(html), [], {}
    for m in re.finditer(r"NVIDIA (?:HGX |Tesla )?([A-Z]+\d+)(?: SXM\d)? (\d+) GB \d+ \d+ GiB [\d.]+ TiB SSD \$([\d.]+)", text):
        found.setdefault(f"{m.group(1)} {m.group(2)}", float(m.group(3)))
    for g in settings.gpu_prices.gpus:
        if g.lambda_gpu and found.get(g.lambda_gpu):
            out.append(_best_row(g.label, LAMBDA, f"8-GPU machine, ${found[g.lambda_gpu]:.2f} per GPU-hour", 1, {"Lambda regions": found[g.lambda_gpu]}))
    return out


def acs3(method: str, host: str, query: dict, headers: dict, body: bytes, key_id: str, secret: str) -> dict[str, str]:
    """Alibaba Cloud's V3 signature (ACS3-HMAC-SHA256): the headers to send, Authorization included. The query is
    percent-encoded as Alibaba wants (unreserved A-Z a-z 0-9 - _ . ~ kept), so the URL must use `acs3_query`."""
    out = {k.lower(): str(v).strip() for k, v in headers.items()}
    out["host"] = host
    out["x-acs-content-sha256"] = hashlib.sha256(body).hexdigest()
    names = sorted(n for n in out if n in ("host", "content-type") or n.startswith("x-acs-"))
    canonical = "\n".join([method.upper(), "/", acs3_query(query), "".join(f"{n}:{out[n]}\n" for n in names), ";".join(names),
                           out["x-acs-content-sha256"]])
    to_sign = "ACS3-HMAC-SHA256\n" + hashlib.sha256(canonical.encode()).hexdigest()
    sig = hmac.new(secret.encode(), to_sign.encode(), hashlib.sha256).hexdigest()
    out["authorization"] = f"ACS3-HMAC-SHA256 Credential={key_id},SignedHeaders={';'.join(names)},Signature={sig}"
    return out


def acs3_query(query: dict) -> str:
    enc = lambda v: quote(str(v), safe="-_.~")  # noqa: E731
    return "&".join(f"{enc(k)}={enc(v)}" for k, v in sorted(query.items()))


def alibaba_call(http: Http, region: str, action: str, query: dict, key_id: str, secret: str, fixture: str) -> dict:
    """One signed ECS OpenAPI call (POST, parameters in the query, empty body). The key is in the Authorization
    header only; the URL carries the parameters alone."""
    host = f"ecs.{region}.aliyuncs.com"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    headers = acs3("POST", host, query, {"x-acs-action": action, "x-acs-version": "2014-05-26", "x-acs-date": now,
                                          "x-acs-signature-nonce": uuid.uuid4().hex}, b"", key_id, secret)
    headers.pop("host")
    return http.post(f"https://{host}/?{acs3_query(query)}", key=fixture, body=b"", headers=headers).json()


def alibaba_best(http: Http, settings: Settings, key_id: str, secret: str, usd_per_cny: float | None) -> tuple[list[dict], list[str]]:
    """Per configured GPU: Alibaba's GPU instance type with the most of that GPU (from DescribeInstanceTypes), priced
    pay-as-you-go per hour in each configured region (DescribePrice; a region that doesn't sell it is skipped).
    Also notes for the run log: the GPU models Alibaba lists, so new ones can be mapped."""
    cfg = settings.gpu_prices
    first = cfg.alibaba_regions[0]
    types, token, page = [], None, 0
    while page < 10:
        q = {"RegionId": first, "MaxResults": 100, "InstanceCategories.1": "Compute-optimized with GPU"}
        if token:
            q["NextToken"] = token
        data = alibaba_call(http, first, "DescribeInstanceTypes", q, key_id, secret, f"gpu:alibaba:types:{page}")
        types += (data.get("InstanceTypes") or {}).get("InstanceType") or []
        token, page = data.get("NextToken"), page + 1
        if not token:
            break
    specs = sorted({t.get("GPUSpec") for t in types if t.get("GPUSpec")})
    out, notes = [], [f"Alibaba GPU models: {', '.join(specs)[:300]}"] if specs else ["Alibaba listed no GPU types"]
    for g in cfg.gpus:
        mine = [t for t in types if g.alibaba_gpu and g.alibaba_gpu in (t.get("GPUSpec") or "") and (t.get("GPUAmount") or 0) > 0]
        if not mine:
            continue
        top = max(mine, key=lambda t: (t["GPUAmount"], t.get("InstanceTypeId") or ""))
        regions = {}
        for region in cfg.alibaba_regions:
            try:
                price = alibaba_call(http, region, "DescribePrice", {"RegionId": region, "ResourceType": "instance",
                                     "InstanceType": top["InstanceTypeId"], "PriceUnit": "Hour"}, key_id, secret,
                                     f"gpu:alibaba:price:{region}:{top['InstanceTypeId']}")
            except FetchError:
                continue  # not sold there
            p = ((price.get("PriceInfo") or {}).get("Price") or {})
            amount = float(p.get("TradePrice") or p.get("OriginalPrice") or 0)
            cur = (p.get("Currency") or "USD").upper()
            if amount > 0 and (cur == "USD" or (cur == "CNY" and usd_per_cny)):
                regions[region] = amount if cur == "USD" else amount * usd_per_cny
        if regions:
            out.append(_best_row(g.label, ALIBABA, f"{top['InstanceTypeId']} ({top['GPUAmount']}x {top.get('GPUSpec')}), pay-as-you-go",
                                 int(top["GPUAmount"]), regions))
        else:
            notes.append(f"{g.label}: {top['InstanceTypeId']} not priced in {', '.join(cfg.alibaba_regions)}")
    return out, notes


def tc3(host: str, service: str, action: str, version: str, region: str, payload: bytes, timestamp: int, secret_id: str,
        secret_key: str) -> dict[str, str]:
    """Tencent Cloud's API v3 signature (TC3-HMAC-SHA256) for a JSON POST: the headers to send, Authorization included."""
    ct = "application/json; charset=utf-8"
    canonical = "\n".join(["POST", "/", "", f"content-type:{ct}\nhost:{host}\n", "content-type;host", hashlib.sha256(payload).hexdigest()])
    day = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")
    scope = f"{day}/{service}/tc3_request"
    to_sign = f"TC3-HMAC-SHA256\n{timestamp}\n{scope}\n" + hashlib.sha256(canonical.encode()).hexdigest()
    key = hmac.new(("TC3" + secret_key).encode(), day.encode(), hashlib.sha256).digest()
    for part in (service, "tc3_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return {"Content-Type": ct, "X-TC-Action": action, "X-TC-Version": version, "X-TC-Timestamp": str(timestamp), "X-TC-Region": region,
            "Authorization": f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, SignedHeaders=content-type;host, Signature={sig}"}


def _tencent_call(http: Http, settings: Settings, action: str, region: str, payload: dict, key: str, secret_id: str, secret_key: str) -> dict:
    """One signed CVM call. Tencent reports errors in the body with HTTP 200; those raise FetchError with its code."""
    cfg = settings.gpu_prices
    body = json.dumps(payload).encode()
    headers = tc3(cfg.tencent_host, "cvm", action, "2017-03-12", region, body, int(datetime.now(timezone.utc).timestamp()), secret_id, secret_key)
    data = http.post(f"https://{cfg.tencent_host}/", key=key, body=body, headers=headers).json().get("Response") or {}
    if data.get("Error"):
        raise FetchError(f"Tencent {data['Error'].get('Code')}")
    return data


def tencent_configs(http: Http, settings: Settings, region: str, secret_id: str, secret_key: str) -> list[dict]:
    """A region's pay-as-you-go instance types with their prices (DescribeZoneInstanceConfigInfos). A region the
    whole-region call refuses with ZoneNotSupported (ap-singapore did, 2026-12) is asked zone by zone (DescribeZones),
    skipping the zones that refuse; it fails only if every zone does."""
    charge = {"Name": "instance-charge-type", "Values": ["POSTPAID_BY_HOUR"]}
    try:
        return _tencent_call(http, settings, "DescribeZoneInstanceConfigInfos", region, {"Filters": [charge]},
                             f"gpu:tencent:{region}", secret_id, secret_key).get("InstanceTypeQuotaSet") or []
    except FetchError as e:
        if "ZoneNotSupported" not in str(e):
            raise
        first = e
    zones = _tencent_call(http, settings, "DescribeZones", region, {}, f"gpu:tencent:{region}:zones", secret_id, secret_key).get("ZoneSet") or []
    out, read = [], 0
    for z in (z.get("Zone") for z in zones if z.get("ZoneState", "AVAILABLE") == "AVAILABLE" and z.get("Zone")):
        try:
            out += _tencent_call(http, settings, "DescribeZoneInstanceConfigInfos", region, {"Filters": [charge, {"Name": "zone", "Values": [z]}]},
                                 f"gpu:tencent:{region}:{z}", secret_id, secret_key).get("InstanceTypeQuotaSet") or []
            read += 1
        except FetchError:
            continue
    if not read:
        raise first
    return out


def tencent_best(configs: dict[str, list[dict]], settings: Settings) -> tuple[list[dict], list[str]]:
    """Per configured GPU: Tencent's type with the most of that GPU, its cheapest zone's hourly price in each region.
    Notes for the run log: the GPU families Tencent lists (family: remark), so new ones can be mapped."""
    listed = [(region, x) for region, items in configs.items() for x in items if float(x.get("GpuCount") or x.get("Gpu") or 0) > 0]
    gpu_items = [(r, x) for r, x in listed if x.get("Status", "SELL") == "SELL"]
    fams = sorted({f"{x.get('InstanceFamily')}: {(x.get('Remark') or x.get('TypeName') or '').strip()[:40]}" for _, x in gpu_items})
    notes = [f"Tencent GPU families: {'; '.join(fams)[:400]}"] if fams else ["Tencent listed no GPU types"]
    # Types listed but not on sale (SOLD_OUT): named so a chip Tencent has but can't rent now is told apart from one
    # it doesn't have. One entry per family with its regions, the table's families first, so none is cut off
    # (2026-12-15: GT4, the A100, fell past a 300-character cut).
    sold: dict[str, set[str]] = defaultdict(set)
    on_sale = {(r, x.get("InstanceFamily")) for r, x in gpu_items}
    for r, x in listed:
        if x.get("Status", "SELL") != "SELL" and (r, x.get("InstanceFamily")) not in on_sale:
            sold[x.get("InstanceFamily") or "?"].add(r)
    ours = {g.tencent_family for g in settings.gpu_prices.gpus if g.tencent_family}
    if sold:
        fams_out = sorted(sold, key=lambda f: (f not in ours, f))
        notes.append("not on sale: " + "; ".join(f"{f} ({', '.join(sorted(sold[f]))})" for f in fams_out)[:600])
    out = []
    for g in settings.gpu_prices.gpus:
        def mine(x):
            text = f"{x.get('Remark') or ''} {x.get('TypeName') or ''}"
            return bool((g.tencent_gpu and g.tencent_gpu in text) or (g.tencent_family and x.get("InstanceFamily") == g.tencent_family))
        items = [(r, x) for r, x in gpu_items if mine(x)]
        if not items:
            continue
        n = max(float(x.get("GpuCount") or x.get("Gpu") or 0) for _, x in items)
        top = [(r, x) for r, x in items if float(x.get("GpuCount") or x.get("Gpu") or 0) == n]
        regions = _by_region((r, float((x.get("Price") or {}).get("UnitPrice") or 0)) for r, x in top
                             if float((x.get("Price") or {}).get("UnitPrice") or 0) > 0 and (x.get("Price") or {}).get("ChargeUnit", "HOUR") == "HOUR")
        if regions:
            itype = top[0][1].get("InstanceType")
            out.append(_best_row(g.label, TENCENT, f"{itype} ({n:g} GPUs), pay-as-you-go", max(1, round(n)), regions))
    return out, notes


def aws_public_best(http: Http, settings: Settings) -> list[dict]:
    """AWS's on-demand Linux price of each configured instance type in each configured region, from the price files
    behind its pricing page (no key). A region whose file is missing is skipped."""
    cfg = settings.gpu_prices
    wanted = {g.aws_type: g for g in cfg.gpus if g.aws_type}
    found: dict[str, list[tuple[str, float]]] = {t: [] for t in wanted}
    read = 0
    for region in cfg.aws_public_regions:
        try:
            data = http.get(cfg.aws_public_url.format(region=quote(region)), key=f"gpu:awspub:{region}").json()
        except FetchError:
            continue
        read += 1
        for rows in (data.get("regions") or {}).values():
            for row in rows.values():
                t = row.get("Instance Type")
                if t in wanted and row.get("Operating System", "Linux") == "Linux" and float(row.get("price") or 0) > 0:
                    found[t].append((row.get("Location") or region, float(row["price"])))
    if not read:
        raise FetchError("no AWS price file could be read")
    return [_best_row(g.label, AWS, t, g.aws_gpus or g.gpus, _by_region(found[t])) for t, g in wanted.items() if found[t]]


def gcore_best(html: str, settings: Settings) -> list[dict]:
    """Gcore's on-demand price per GPU-hour (US dollars): its "GPU Cloud prices" table is embedded in the page as escaped
    HTML; the heading row names the GPUs and the "per GPU" row's first price in each cell is on demand."""
    i = html.find("{€")
    a = html.rfind("table", 0, i)
    ends = [e for e in (html.find("/table", i), html.find("u002Ftable", i)) if e >= 0]
    b = min(ends) if ends else -1
    if i < 0 or a < 0 or b < 0:
        return []
    seg = html[a:b].replace("\\u003C", "<").replace("\\u003E", ">").replace("\\u002F", "/").replace('\\"', '"')
    rows = [[re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", r, re.S)]
            for r in re.findall(r"<tr>(.*?)</tr>", seg, re.S)]
    head = next((r for r in rows if len(r) > 1 and any(re.fullmatch(r"[A-Z]+\d+", c) for c in r[1:])), None)
    per = next((r for r in rows if any("per GPU" in c for c in r)), None)
    if not head or not per:
        return []
    out = []
    for g in settings.gpu_prices.gpus:
        if g.gcore_gpu and g.gcore_gpu in head:
            m = re.search(r"\$([\d.,]+)\}", per[head.index(g.gcore_gpu)])
            if m:
                usd = _num(m.group(1))
                out.append(_best_row(g.label, GCORE, f"on demand, ${usd:.2f} per GPU-hour", 1, {"Gcore regions": usd}))
    return out


def naver_best(html: str, settings: Settings, usd_per_krw: float) -> list[dict]:
    """NAVER Cloud's largest priced server of each GPU (won per hour, before VAT); a GPU listed without a price is
    left out."""
    text, out = _text(html), []
    for g in settings.gpu_prices.gpus:
        if not g.naver_gpu:
            continue
        i = text.find(f"{g.naver_gpu} (KVM")
        if i < 0:
            continue
        nxt = re.search(r"\b[A-Z]+\d+[A-Z]? \((?:KVM|XEN)", text[i + 5:])
        section = text[i:i + 5 + nxt.start()] if nxt else text[i:i + 3000]
        servers = [(m.group(1), int(m.group(2)), _num(m.group(3)))
                   for m in re.finditer(r"(g\w+-g\d) (\d+)개 x \d+GB \d+개 [\d.]+[GT]B - ([\d,]+) 원", section)]
        if servers:
            name, n, krw = max(servers, key=lambda x: (x[1], -x[2]))
            out.append(_best_row(g.label, NAVER, f"{name}, ₩{krw:,.0f} an hour before VAT", n, {"Korea": krw * usd_per_krw}))
    return out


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
        regions = _by_region((r.get("location") or r.get("armRegionName"), r["retailPrice"]) for r in mine)
        out.append(_best_row(g.label, AZURE, g.azure_sku, g.gpus, regions))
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
        # Every region's price, for the expandable regional view; a day's rows are replaced, not merged.
        for b in rows:
            store.conn.execute("DELETE FROM gpu_region_prices WHERE day = ? AND provider = ? AND gpu = ?", (day, b["provider"], b["gpu"]))
            store.conn.executemany(
                "INSERT INTO gpu_region_prices(day, provider, gpu, region, machine_hour, per_gpu) VALUES (?, ?, ?, ?, ?, ?)",
                [(day, b["provider"], b["gpu"], r, usd, round(usd / b["gpus"], 4)) for r, usd in (b.get("regions") or {b["region"]: b["machine_hour"]}).items()],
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
    aws_public = None
    if cfg.aws_public_regions:
        try:
            aws_public = aws_public_best(http, settings)
        except Exception as e:  # falls back to the signed API below when a key is set
            aws_public = None
            lines.append(f"AWS public prices not read ({e if isinstance(e, FetchError) else type(e).__name__})")
    if aws_public:
        _save(store, settings, aws_public, now)
        lines.append(_line("AWS", aws_public))
    elif (key_id and secret) or replay:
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
    names_all = {p.key for p in cfg.providers}
    ak, sk = os.environ.get(cfg.alibaba_key_env, "").strip(), os.environ.get(cfg.alibaba_secret_env, "").strip()
    if ALIBABA in names_all and ((ak and sk) or replay):
        try:
            try:  # mainland regions answer in yuan
                ecb = ecb_rates(http, settings)
                usd_per_cny = ecb["USD"] / ecb["CNY"] if ecb.get("CNY") and ecb.get("USD") else None
            except Exception:
                usd_per_cny = None
            rows, notes = alibaba_best(http, settings, ak or "replay", sk or "replay", usd_per_cny)
            _save(store, settings, rows, now)
            lines.append(_line("Alibaba Cloud", rows) + (f" [{'; '.join(notes)}]" if notes else ""))
        except FetchError as e:
            lines.append(f"Alibaba Cloud not updated ({e})")
        except Exception as e:
            lines.append(f"Alibaba Cloud not updated ({type(e).__name__})")
    elif ALIBABA in names_all:
        lines.append("Alibaba Cloud: no key")
    tid, tkey = os.environ.get(cfg.tencent_key_env, "").strip(), os.environ.get(cfg.tencent_secret_env, "").strip()
    if TENCENT in names_all and ((tid and tkey) or replay):
        configs, errors = {}, []
        for region in cfg.tencent_regions:
            try:
                configs[region] = tencent_configs(http, settings, region, tid or "replay", tkey or "replay")
            except Exception as e:  # one region failing leaves the others
                errors.append(f"{region} {e if isinstance(e, FetchError) else type(e).__name__}")
        if configs:
            rows, notes = tencent_best(configs, settings)
            _save(store, settings, rows, now)
            lines.append(_line("Tencent Cloud", rows) + f" [{'; '.join(notes + ([f'not read: {chr(44).join(errors)}'] if errors else []))}]")
        else:
            lines.append(f"Tencent Cloud not updated ({'; '.join(errors)[:200]})")
    elif TENCENT in names_all:
        lines.append("Tencent Cloud: no key")
    names = {p.key for p in cfg.providers} or {AZURE}
    if VERDA in names:
        lines.append(_run("Verda", lambda: verda_best(http.get(cfg.verda_url, key="gpu:verda").json(), settings), store, settings, now))
    rates = None
    if names & {OVH, E2E, HETZNER, STACKIT, CLOUDAFRICA, HOSTAFRICA, NAVER}:
        try:
            rates = ecb_rates(http, settings)
        except Exception as e:  # FetchError or a changed file: the euro and rupee prices wait for the next run
            lines.append(f"ECB rates not fetched ({e if isinstance(e, FetchError) else type(e).__name__}), so the euro and rupee prices not updated")
    if rates and "USD" in rates:
        if OVH in names:
            lines.append(_run("OVHcloud", lambda: ovh_best(http.get(cfg.ovh_url, key="gpu:ovh").json(), settings, rates["USD"]), store, settings, now))
        if HETZNER in names:
            lines.append(_run("Hetzner", lambda: hetzner_best(hetzner_servers(http.get(cfg.hetzner_url, key="gpu:hetzner").content.decode("utf-8", "replace")),
                                                              settings, rates["USD"]), store, settings, now))
        if STACKIT in names:
            lines.append(_run("STACKIT", lambda: stackit_best(http.get(cfg.stackit_url, key="gpu:stackit").json(), settings, rates["USD"]),
                              store, settings, now))
        if rates.get("ZAR"):
            usd_per_zar = rates["USD"] / rates["ZAR"]
            if CLOUDAFRICA in names:
                lines.append(_run("CloudAfrica", lambda: cloudafrica_best(http.get(cfg.cloudafrica_url, key="gpu:cloudafrica").content.decode("utf-8", "replace"),
                                                                          settings, usd_per_zar), store, settings, now))
            if HOSTAFRICA in names:
                lines.append(_run("HOSTAFRICA", lambda: hostafrica_best(http.get(cfg.hostafrica_url, key="gpu:hostafrica").content.decode("utf-8", "replace"),
                                                                        settings, usd_per_zar), store, settings, now))
        if NAVER in names and rates.get("KRW"):
            lines.append(_run("NAVER Cloud", lambda: naver_best(http.get(cfg.naver_url, key="gpu:naver").content.decode("utf-8", "replace"),
                                                                settings, rates["USD"] / rates["KRW"]), store, settings, now))
        if E2E in names and rates.get("INR"):
            lines.append(_run("E2E Networks", lambda: e2e_best(e2e_offers(http.get(cfg.e2e_url, key="gpu:e2e").content.decode("utf-8", "replace")), settings,
                                                                rates["USD"] / rates["INR"]), store, settings, now))
    def page(url, key):
        return http.get(url, key=key).content.decode("utf-8", "replace")
    if names & {IMMERS, VK, CLOUDRU}:
        try:
            usd_per_rub = 1 / rub_per_usd(http, settings)
        except Exception as e:
            usd_per_rub = None
            lines.append(f"rouble rate not fetched ({e if isinstance(e, FetchError) else type(e).__name__}), so the Russian clouds not updated")
        if usd_per_rub:
            if IMMERS in names:
                lines.append(_run("Immers.cloud", lambda: immers_best(http.get(cfg.immers_url, key="gpu:immers").json(), settings, usd_per_rub),
                                  store, settings, now))
            if VK in names:
                lines.append(_run("VK Cloud", lambda: vk_best(page(cfg.vk_url, "gpu:vk"), settings, usd_per_rub), store, settings, now))
            if CLOUDRU in names:
                lines.append(_run("Cloud.ru", lambda: cloudru_best(page(cfg.cloudru_url, "gpu:cloudru"), settings, usd_per_rub), store, settings, now))
    if GMI in names:
        lines.append(_run("GMI Cloud", lambda: gmi_best(page(cfg.gmi_url, "gpu:gmi"), settings), store, settings, now))
    if LATITUDE in names:
        lines.append(_run("Latitude.sh", lambda: latitude_best(page(cfg.latitude_url, "gpu:latitude"), settings), store, settings, now))
    if NEBIUS in names:
        lines.append(_run("Nebius", lambda: nebius_best(page(cfg.nebius_url, "gpu:nebius"), settings), store, settings, now))
    if HYPERSTACK in names:
        lines.append(_run("Hyperstack", lambda: hyperstack_best(page(cfg.hyperstack_url, "gpu:hyperstack"), settings), store, settings, now))
    if GCORE in names:
        lines.append(_run("Gcore", lambda: gcore_best(page(cfg.gcore_url, "gpu:gcore"), settings), store, settings, now))
    if COREWEAVE in names:
        lines.append(_run("CoreWeave", lambda: coreweave_best(page(cfg.coreweave_url, "gpu:coreweave"), settings), store, settings, now))
    if LAMBDA in names:
        lines.append(_run("Lambda", lambda: lambda_best(page(cfg.lambda_url, "gpu:lambda"), settings), store, settings, now))
    if EXOSCALE in names:
        lines.append(_run("Exoscale", lambda: exoscale_best(http.get(cfg.exoscale_url, key="gpu:exoscale").json(), settings), store, settings, now))
    return "; ".join(lines)


def _run(name: str, fetch, store: Store, settings: Settings, now: datetime) -> str:
    """One provider's fetch and save; a failure is a line in the run log, never an exception."""
    try:
        rows = fetch()
        _save(store, settings, rows, now)
        return _line(name, rows)
    except FetchError as e:
        return f"{name} not updated ({e})"
    except Exception as e:  # a changed response must not stop the publish
        return f"{name} not updated ({type(e).__name__})"


def _stats(prices: list[float]) -> dict:
    return {"regions": len(prices), "min": min(prices), "median": round(median(prices), 4), "max": max(prices),
            "spread": round(max(prices) / min(prices), 2) if min(prices) > 0 else None}


def regional(store: Store, gpu: str, providers, latest: dict[str, str | None]) -> dict | None:
    """One GPU's prices in every region, each provider at its latest day: statistics overall and per provider, and the
    regions cheapest first. None when only one region is known (nothing to expand)."""
    items, per = [], []
    for p in providers:
        if not latest.get(p.key):
            continue
        rows = store.conn.execute("SELECT region, per_gpu, machine_hour FROM gpu_region_prices WHERE provider = ? AND gpu = ? AND day = ? "
                                  "ORDER BY per_gpu, region", (p.key, gpu, latest[p.key])).fetchall()
        if rows:
            per.append({"provider": p.name, **_stats([r["per_gpu"] for r in rows])})
            items += [{"provider": p.name, "region": r["region"], "per_gpu": r["per_gpu"], "machine_hour": r["machine_hour"]} for r in rows]
    if len(items) < 2:
        return None
    items.sort(key=lambda x: (x["per_gpu"], x["provider"], x["region"]))
    return {"all": _stats([x["per_gpu"] for x in items]), "providers": per, "list": items}


# -- The grids: where the GPUs are, and who runs them (Benjamin, 2026-12-01) -----------------------------------------

NOT_STATED = "Location not stated"
_PLACES = [  # (pattern on a provider's region name, continent); first match wins
    (r"^(US|CA|MX)\b|^Canada\b|^Mexico\b|^(us|northamerica|na)-|GovCloud", "North America"),
    (r"^BR\b|^South America\b|^(southamerica|sa)-", "South America"),
    (r"^Russia\b", "Russia"),
    (r"^(ZA)\b|^Africa\b|^africa-|South Africa|Johannesburg|Cape Town", "Africa"),
    (r"^(AE|QA|IL|SA)\b|^Middle East\b|^Israel\b|^me-", "Middle East"),
    (r"^(AU|NZ)\b|^Asia Pacific \((Sydney|Melbourne|Auckland)\)|^australia-", "Oceania"),
    (r"^(EU|UK|FR|DE|CH|SE|NO|PL|ES|IT|AT|BE|DK|FI|GR|IE|NL)\b|^Europe\b|^europe-|^eu-|^EU\d|^FIN-\d", "Europe"),
    (r"^(JA|JP|KR|IN|ID|MY|AP|SG|HK|TW)\b|^Asia Pacific\b|^asia-|^(cn|ap)-|^India$|^Korea$", "Asia"),
]


def place(region: str, default: str = "") -> str:
    """The continent a provider's region name is in, or the provider's own location, or "Location not stated"."""
    for pattern, where in _PLACES:
        if re.search(pattern, region or ""):
            return where
    return default or NOT_STATED


def _cell(items: list[tuple[float, str, str]]) -> dict | None:
    """The cheapest of (per_gpu, provider, region) items, how many providers list it, and their median (each
    provider counted once, at its cheapest)."""
    if not items:
        return None
    best: dict[str, tuple[float, str]] = {}
    for v, prov, region in items:
        if prov not in best or v < best[prov][0]:
            best[prov] = (v, region)
    low_prov = min(best, key=lambda k: (best[k][0], k))
    return {"per_gpu": best[low_prov][0], "provider": low_prov, "region": best[low_prov][1], "count": len(best),
            "median": round(median(v for v, _ in best.values()), 4)}


def grids(store: Store, settings: Settings, providers, latest: dict[str, str | None], labels: set[str],
          flex_pairs: set | None = None, variants: dict | None = None) -> dict | None:
    """Two grids of chip columns (grouped by `groups`): rows by where the data centre is (`locations`, from every
    region's price) and by where the company is based (`bases`). Each cell is the cheapest price with its provider,
    the number of providers and their median; a "World" row and a median row come with each."""
    cfg = settings.gpu_prices
    groups = [{"name": grp.name, "gpus": [g for g in grp.gpus if g in labels]} for grp in cfg.groups]
    groups = [grp for grp in groups if grp["gpus"]]
    chips = [g for grp in groups for g in grp["gpus"]]
    if not chips:
        return None
    loc: dict[str, dict[str, list]] = {}
    base: dict[str, dict[str, list]] = {}
    world: dict[str, list] = {c: [] for c in chips}
    for p in providers:
        day = latest.get(p.key)
        if not day:
            continue
        for r in store.conn.execute("SELECT gpu, region, per_gpu FROM gpu_region_prices WHERE provider = ? AND day = ?", (p.key, day)):
            if r["gpu"] not in world:
                continue
            item = (r["per_gpu"], p.name, r["region"])
            loc.setdefault(place(r["region"], p.location), {}).setdefault(r["gpu"], []).append(item)
            base.setdefault(p.area, {}).setdefault(r["gpu"], []).append(item)
            world[r["gpu"]].append(item)

    def flagged(cell, chip):
        if cell:
            cell["flex"] = (cell["provider"], chip) in flex_pairs
            cell.update((variants or {}).get((cell["provider"], chip), {"variant": "", "odd": False, "why": ""}))
        return cell

    def grid(names: list[str], data: dict) -> dict:
        names = names + [n for n in data if n not in names]  # a place not in the list still shows (at the end)
        rows = [{"name": n, "cells": [flagged(_cell(data.get(n, {}).get(c, [])), c) for c in chips]} for n in names if n in data]
        return {"rows": rows}
    world_cells = [_cell(world[c]) for c in chips]
    flex_pairs = flex_pairs or set()
    names = {p.key: p.name for p in providers}
    # Who rents each chip only by reservation, unless that provider has a price for it today.
    priced = {(prov, c) for c in chips for (_, prov, _) in world[c]}
    reserved = {c: [f"{names.get(r.provider, r.provider)} {r.how}" for r in cfg.reserved if r.gpu == c and (names.get(r.provider), c) not in priced]
                for c in chips}
    starts = [i == 0 or any(grp["gpus"][0] == c for grp in groups) for i, c in enumerate(chips)]  # a group's first column
    world_cells = [flagged(w, c) for w, c in zip(world_cells, chips)]
    mains = {g.label: g.variant for g in cfg.gpus}
    last = store.conn.execute("SELECT MAX(day) d FROM gpu_prices").fetchone()["d"]
    trend = trends(store, settings, providers, chips, last) if last else [None] * len(chips)
    return {"groups": groups, "chips": chips, "mains": [mains.get(c, "") for c in chips], "starts": starts,
            "reserved": [reserved[c] for c in chips], "trends": trend, "world": world_cells,
            "location": grid(list(cfg.locations), loc), "base": grid(list(cfg.bases), base)}


def trends(store: Store, settings: Settings, providers, chips: list[str], day: str) -> list[dict | None]:
    """Per chip, its price trend over the last `days` days, like for like: each day, the median of every provider's
    price relative to that provider's own first price in the window (so a provider joining or leaving doesn't move
    the line). {"points": [{"date", "value": % change}], "change": the last %, "providers": how many}; None with fewer
    than two days."""
    cfg = settings.gpu_prices
    since = (datetime.fromisoformat(day) - timedelta(days=cfg.days - 1)).date().isoformat()
    keys = [p.key for p in providers]
    out = []
    for chip in chips:
        rows = store.conn.execute(
            f"SELECT day, provider, per_gpu FROM gpu_prices WHERE gpu = ? AND day >= ? AND day <= ? AND provider IN ({','.join('?' * len(keys))}) "
            "ORDER BY day", (chip, since, day, *keys)).fetchall()
        base: dict[str, float] = {}
        by_day: dict[str, list[float]] = {}
        for r in rows:
            if r["per_gpu"] <= 0:
                continue
            base.setdefault(r["provider"], r["per_gpu"])
            by_day.setdefault(r["day"], []).append(r["per_gpu"] / base[r["provider"]])
        if len(by_day) < 2:
            out.append(None)
            continue
        points = [{"date": d, "value": round((median(v) - 1) * 100, 2)} for d, v in sorted(by_day.items())]
        out.append({"points": points, "change": points[-1]["value"], "providers": len(base), "days": len(points)})
    return out


def variant_of(settings: Settings, provider: str, g) -> dict:
    """The version of chip `g` that `provider` rents: {"variant": "PCIe" or the row's main one or "", "odd": differs
    from the row's main version, "why": the evidence}. "" = not stated by the provider."""
    for v in settings.gpu_prices.variants:
        if v.provider == provider and g.label in v.gpus:
            return {"variant": v.variant or g.variant, "odd": bool(v.variant and v.variant != g.variant), "why": v.why}
    return {"variant": g.variant if g.one_form else "", "odd": False, "why": ""}


def _moves(now: dict[tuple, float], then: dict[tuple, float], names: dict[str, str]) -> dict | None:
    """Cuts and rises between two snapshots, each (provider, chip) price compared with its own earlier one."""
    out = {"cuts": 0, "rises": 0, "compared": 0, "biggest_cut": None, "biggest_rise": None}
    for key, v1 in now.items():
        v0 = then.get(key)
        if not v0 or v0 <= 0:
            continue
        out["compared"] += 1
        if abs(v1 - v0) < 0.005:  # rounding and exchange-rate noise under half a cent
            continue
        pct = round(100 * (v1 - v0) / v0, 1)
        item = {"provider": names.get(key[0], key[0]), "gpu": key[1], "pct": pct, "was": v0, "now": v1}
        if v1 < v0:
            out["cuts"] += 1
            if out["biggest_cut"] is None or pct < out["biggest_cut"]["pct"]:
                out["biggest_cut"] = item
        else:
            out["rises"] += 1
            if out["biggest_rise"] is None or pct > out["biggest_rise"]["pct"]:
                out["biggest_rise"] = item
    return out if out["compared"] else None


def period_moves(store: Store, providers, latest: dict[str, str | None], chips: list[str], day: str, periods: list[int]) -> list[dict]:
    """Price moves over each period (days; 0 = all time) against the oldest snapshot inside it, like the model prices':
    a period shows only once the snapshots cover it (within two days); all time from the second snapshot on. Exchange
    rates move the euro, rupee and rouble prices a little every day, so moves under half a cent don't count."""
    first = store.conn.execute("SELECT MIN(day) d FROM gpu_prices").fetchone()["d"]
    if not first or first >= day:
        return []
    names = {p.key: p.name for p in providers}
    now = {}
    for p in providers:
        if latest.get(p.key):
            for r in store.conn.execute("SELECT gpu, per_gpu FROM gpu_prices WHERE provider = ? AND day = ?", (p.key, latest[p.key])):
                if r["gpu"] in chips:
                    now[(p.key, r["gpu"])] = r["per_gpu"]
    out = []
    for n in periods:
        if n:
            start = (datetime.fromisoformat(day) - timedelta(days=n)).date()
            if datetime.fromisoformat(first).date() > start + timedelta(days=2):
                continue
            then_day = store.conn.execute("SELECT MIN(day) d FROM gpu_prices WHERE day >= ? AND day < ?", (start.isoformat(), day)).fetchone()["d"]
        else:
            then_day = first
        if not then_day:
            continue
        then = {(r["provider"], r["gpu"]): r["per_gpu"] for r in store.conn.execute("SELECT provider, gpu, per_gpu FROM gpu_prices WHERE day = ?", (then_day,))}
        if m := _moves(now, then, names):
            out.append({"days": n, "since": then_day, **m})
    return out


def stats(store: Store, settings: Settings, rows: list[dict], providers, latest: dict[str, str | None], g: dict | None, day: str) -> dict:
    """Figures over today's prices, each provider at its cheapest region: per chip how many clouds rent it, the cheapest,
    median and dearest and how far apart they are; how many clouds and regions; which cloud is cheapest most often; each
    chip's median by where the company is based; and price moves over `move_periods` from the daily snapshots."""
    if not g:
        return {}
    byg = {r["gpu"]: r for r in rows}
    trend = dict(zip(g["chips"], g["trends"]))
    chips, wins = [], {}
    for c in g["chips"]:
        r = byg.get(c)
        vals = sorted(((x["per_gpu"], p.name) for x, p in zip(r["cells"] if r else [], providers) if x and x["per_gpu"] > 0), key=lambda v: (v[0], v[1]))
        if not vals:
            continue
        low, high = vals[0], vals[-1]
        for v, name in vals:
            if v == low[0]:
                wins[name] = wins.get(name, 0) + 1
        t = trend.get(c)
        chips.append({"gpu": c, "clouds": len(vals), "min": low[0], "min_by": low[1], "median": round(median(v for v, _ in vals), 4),
                      "max": high[0], "max_by": high[1], "spread": round(high[0] / low[0], 1) if len(vals) > 1 and low[0] > 0 else None,
                      "change": t["change"] if t else None, "change_days": t["days"] if t else None})
    if not chips:
        return {}
    keys = [p.key for p in providers if latest.get(p.key)]
    regions = sum(store.conn.execute("SELECT COUNT(DISTINCT region) n FROM gpu_region_prices WHERE provider = ? AND day = ?", (k, latest[k])).fetchone()["n"]
                  for k in keys)
    places = len({place(r["region"], p.location) for p in providers if latest.get(p.key)
                     for r in store.conn.execute("SELECT DISTINCT region FROM gpu_region_prices WHERE provider = ? AND day = ?", (p.key, latest[p.key]))})
    most = sorted(wins.items(), key=lambda kv: (-kv[1], kv[0]))
    # Each chip's median by where the company is based, areas in the providers' order.
    areas: dict[str, dict[str, list[float]]] = {}
    for c in [x["gpu"] for x in chips]:
        for x, p in zip(byg[c]["cells"], providers):
            if x and x["per_gpu"] > 0:
                areas.setdefault(p.area, {}).setdefault(c, []).append(x["per_gpu"])
    by_area = [{"area": a, "cells": [({"median": round(median(v), 4), "clouds": len(v)} if (v := areas[a].get(x["gpu"])) else None) for x in chips]}
               for a in dict.fromkeys(p.area for p in providers) if a in areas]
    spread = max((x for x in chips if x["spread"]), key=lambda x: x["spread"], default=None)
    return {"clouds": len(keys), "of": len(providers), "regions": regions, "places": places, "chips": chips,
            "most_often": [{"provider": n, "chips": k} for n, k in most[:3]], "widest": spread, "by_area": by_area,
            "moves": period_moves(store, providers, latest, [x["gpu"] for x in chips], day, settings.gpu_prices.move_periods)}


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
        offered = {AZURE: bool(g.azure_sku), AWS: bool(g.aws_type), GCP: bool(g.gcp_gpu_sku), VERDA: bool(g.verda_model),
                   OVH: bool(g.ovh_model), E2E: bool(g.e2e_slug), HETZNER: bool(g.hetzner_gpu),
                   IMMERS: bool(g.immers_key), VK: bool(g.vk_gpu), CLOUDRU: bool(g.cloudru_gpu), GMI: bool(g.gmi_gpu),
                   LATITUDE: bool(g.latitude_gpu), NEBIUS: bool(g.nebius_gpu), HYPERSTACK: bool(g.hyperstack_gpu),
                   STACKIT: bool(g.stackit_family), EXOSCALE: bool(g.exoscale_key), CLOUDAFRICA: bool(g.cloudafrica_gpu),
                   HOSTAFRICA: bool(g.hostafrica_gpu), COREWEAVE: bool(g.coreweave_gpu), LAMBDA: bool(g.lambda_gpu),
                   ALIBABA: bool(g.alibaba_gpu), TENCENT: bool(g.tencent_gpu or g.tencent_family),
                   GCORE: bool(g.gcore_gpu), NAVER: bool(g.naver_gpu)}
        rsv = {r.provider: r for r in cfg.reserved if r.gpu == g.label}
        why = [None if c else (f"reserved: {rsv[p.key].how}" if p.key in rsv else
                               "not offered" if not offered.get(p.key, True) else (p.note if not latest[p.key] else "no price today"))
               for c, p in zip(cells, providers)]
        for c, p in zip(cells, providers):
            if c:
                c["flex"] = "flex-start" in (c.get("sku") or "")
                c.update(variant_of(settings, p.key, g))
        if any(cells):
            rows.append({"gpu": g.label, "name": g.name or g.label, "main": g.variant, "cells": cells, "why": why,
                         "regional": regional(store, g.label, providers, latest)})
    if not rows:
        return None
    cols = [{"key": p.key, "name": p.name, "url": p.url, "note": p.note if not latest[p.key] else "", "has": bool(latest[p.key]),
             "area": p.area, "start": i == 0 or p.area != providers[i - 1].area} for i, p in enumerate(providers)]
    # Headings over the columns, by where each company is based (Benjamin, 2026-11-29), once there are two areas.
    areas = []
    for c in cols:
        if areas and areas[-1]["name"] == c["area"]:
            areas[-1]["span"] += 1
        else:
            areas.append({"name": c["area"], "span": 1})
    areas = areas if len(areas) > 1 else []
    cheapest = {r["gpu"]: min((c["per_gpu"] for c in r["cells"] if c), default=None) for r in rows}
    flex_pairs = {(p.name, r["gpu"]) for r in rows for c, p in zip(r["cells"], providers) if c and c.get("flex")}
    variants = {(p.name, r["gpu"]): {k: c[k] for k in ("variant", "odd", "why")} for r in rows for c, p in zip(r["cells"], providers) if c}
    g = grids(store, settings, providers, latest, {r["gpu"] for r in rows}, flex_pairs, variants)
    head = None
    if g and "H100" in g["chips"]:
        h = [x for x in (regional(store, "H100", providers, latest) or {}).get("list", [])]
        per = {}
        for x in h:  # each provider at its cheapest
            if x["provider"] not in per or x["per_gpu"] < per[x["provider"]]["per_gpu"]:
                per[x["provider"]] = x
        if per:
            vals = sorted(per.values(), key=lambda x: x["per_gpu"])
            head = {"gpu": "H100", "low": vals[0], "high": vals[-1], "median": round(median(x["per_gpu"] for x in vals), 4),
                    "count": len(vals)}
    flex = sorted({r["gpu"] for r in rows for c in r["cells"] if c and "flex-start" in (c.get("sku") or "")})
    # The provider table the same way round as the grids (Benjamin, 2026-12-01): providers down, grouped by where the
    # company is based, chips across in the grids' order. Each cell: {"c": price or None, "why": why not, "low": the
    # chip's cheapest, once two providers have prices}.
    table = []
    if g:
        byg = {r["gpu"]: r for r in rows}
        several = sum(1 for c in cols if c["has"]) > 1
        for i, col in enumerate(cols):
            cells = [{"c": byg[c]["cells"][i], "why": byg[c]["why"][i],
                      "low": several and bool(byg[c]["cells"][i]) and byg[c]["cells"][i]["per_gpu"] == cheapest[c]}
                     for c in g["chips"]]
            if not table or table[-1]["area"] != col["area"]:
                table.append({"area": col["area"], "providers": []})
            table[-1]["providers"].append({**col, "cells": cells})
    return {"day": day, "unit": "USD per GPU-hour", "providers": cols, "areas": areas, "rows": rows, "cheapest": cheapest,
            "grids": g, "headline": head, "flex": flex, "table": table, "stats": stats(store, settings, rows, providers, latest, g, day)}
