"""One-off probe of AWS's Price List API and Google Cloud's Billing Catalog for GPU prices (gpu_prices, AI desk).

Run it yourself with the keys in the environment; it never prints a key, a signature or a request URL with a key:

    set -a; source /Users/ben/git/quiet-ai/.env; set +a; uv run python scripts/probe_gpu_clouds.py

AWS: one signed POST per instance type (a page or two each) for on-demand Linux prices in every region.
Google Cloud: the Compute Engine SKU catalog (the key goes in the X-goog-api-key header), filtered here to GPU SKUs.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone

from quiet_ai.config import load_settings
from quiet_ai.http import FetchError, Http

AWS_URL = "https://api.pricing.us-east-1.amazonaws.com/"
AWS_TYPES = {  # instance type -> (GPU, GPUs per instance)
    "p5.48xlarge": ("H100", 8), "p5e.48xlarge": ("H200", 8), "p5en.48xlarge": ("H200", 8),
    "p6-b200.48xlarge": ("B200", 8), "p4de.24xlarge": ("A100 80GB", 8), "p4d.24xlarge": ("A100 40GB", 8),
}
GCP_URL = "https://cloudbilling.googleapis.com/v1/services/6F81-5844-456A/skus"  # Compute Engine
GCP_WORDS = ("H100", "H200", "B200", "GB200", "A100", "MI300")


def aws_headers(body: bytes, key_id: str, secret: str, target: str = "AWSPriceListService.GetProducts",
                token: str = "") -> dict:
    """SigV4 for the Price List API (service 'pricing', region us-east-1). Temporary keys add a session token."""
    now = datetime.now(timezone.utc)
    amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    host, region, service = "api.pricing.us-east-1.amazonaws.com", "us-east-1", "pricing"
    ctype = "application/x-amz-json-1.1"
    signed = ["content-type", "host", "x-amz-date"] + (["x-amz-security-token"] if token else []) + ["x-amz-target"]
    values = {"content-type": ctype, "host": host, "x-amz-date": amz_date, "x-amz-security-token": token, "x-amz-target": target}
    canonical = "\n".join(["POST", "/", ""] + [f"{h}:{values[h]}" for h in signed] + ["", ";".join(signed),
                           hashlib.sha256(body).hexdigest()])
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = hmac.new(f"AWS4{secret}".encode(), day.encode(), hashlib.sha256).digest()
    for part in (region, service, "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    out = {"Content-Type": ctype, "X-Amz-Date": amz_date, "X-Amz-Target": target,
           "Authorization": f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={';'.join(signed)}, Signature={sig}"}
    if token:
        out["X-Amz-Security-Token"] = token
    return out


def aws_error(http: Http, key_id: str, secret: str, token: str) -> str:
    """One unsigned-by-retry call to read AWS's error type and message (the key ID is masked)."""
    body = json.dumps({"ServiceCode": "AmazonEC2", "FormatVersion": "aws_v1", "MaxResults": 1}).encode()
    r = http.client.post(AWS_URL, content=body, headers=aws_headers(body, key_id, secret, token=token))
    try:
        err = r.json()
    except ValueError:
        return f"HTTP {r.status_code}, no JSON body"
    msg = str(err.get("message") or err.get("Message") or "")
    msg = re.sub(r"A[SK]IA[0-9A-Z]{12,}", "AKIA…", msg)[:240]
    return f"HTTP {r.status_code}: {err.get('__type', '?').split('#')[-1]}: {msg}"


def aws_prices(http: Http, key_id: str, secret: str, itype: str, token: str = "") -> list[tuple[str, float]]:
    """(region, USD per instance-hour), on-demand Linux, shared tenancy, no pre-installed software."""
    out, token = [], None
    while True:
        req = {"ServiceCode": "AmazonEC2", "FormatVersion": "aws_v1", "MaxResults": 100, "Filters": [
            {"Type": "TERM_MATCH", "Field": f, "Value": v} for f, v in (
                ("instanceType", itype), ("operatingSystem", "Linux"), ("tenancy", "Shared"),
                ("preInstalledSw", "NA"), ("capacitystatus", "Used"), ("licenseModel", "No License required"))]}
        if token:
            req["NextToken"] = token
        body = json.dumps(req).encode()
        data = http.post(AWS_URL, key="probe", body=body, headers=aws_headers(body, key_id, secret, token=token)).json()
        for raw in data.get("PriceList") or []:
            p = json.loads(raw)
            region = p["product"]["attributes"].get("regionCode") or p["product"]["attributes"].get("location")
            for term in (p.get("terms", {}).get("OnDemand") or {}).values():
                for dim in term["priceDimensions"].values():
                    usd = float(dim["pricePerUnit"].get("USD") or 0)
                    if usd > 0 and dim.get("unit") == "Hrs":
                        out.append((region, usd))
        token = data.get("NextToken")
        if not token:
            return out


def gcp_gpu_skus(http: Http, api_key: str) -> list[dict]:
    out, token, pages = [], None, 0
    while pages < 20:
        params = {"currencyCode": "USD", "pageSize": 5000}
        if token:
            params["pageToken"] = token
        data = http.get(GCP_URL, key="probe", params=params, headers={"X-goog-api-key": api_key}).json()
        for s in data.get("skus") or []:
            d = s.get("description") or ""
            if any(w in d for w in GCP_WORDS):
                out.append(s)
        token, pages = data.get("nextPageToken"), pages + 1
        if not token:
            break
    return out


def unit_price(sku: dict) -> tuple[float | None, str]:
    for pi in sku.get("pricingInfo") or []:
        expr = pi.get("pricingExpression") or {}
        rates = expr.get("tieredRates") or []
        if rates:
            up = rates[-1].get("unitPrice") or {}
            return int(up.get("units") or 0) + (up.get("nanos") or 0) / 1e9, expr.get("usageUnitDescription", "")
    return None, ""


def main() -> None:
    s = load_settings()
    http = Http(s.http)
    http.set_host_interval("api.pricing.us-east-1.amazonaws.com", 0.5)
    key_id, secret = os.environ.get("AWS_ACCESS_KEY_ID", "").strip(), os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
    token = os.environ.get("AWS_SESSION_TOKEN", "").strip()
    if key_id and secret:
        kind = "temporary (ASIA…)" if key_id.startswith("ASIA") else "long-term (AKIA…)" if key_id.startswith("AKIA") else "unrecognised format"
        print(f"AWS key: {kind}, ID {len(key_id)} characters, secret {len(secret)} characters (40 expected), "
              f"session token {'set' if token else 'not set'}")
        print("AWS on-demand Linux, per instance-hour (cheapest region) and per GPU-hour:")
        reported = False
        for itype, (gpu, n) in AWS_TYPES.items():
            try:
                rows = aws_prices(http, key_id, secret, itype, token)
            except FetchError as e:
                print(f"  {itype:18} failed: HTTP {e.status}")
                if not reported:
                    print(f"    AWS says: {aws_error(http, key_id, secret, token)}")
                    reported = True
                continue
            if not rows:
                print(f"  {itype:18} no prices")
                continue
            region, usd = min(rows, key=lambda r: r[1])
            print(f"  {itype:18} {gpu:10} {len(rows):2} regions, cheapest {region}: ${usd:.2f}/h = ${usd / n:.2f} per GPU-hour")
    else:
        print("AWS: AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY are not both set in this shell.")
    names = ("GOOGLE_CLOUD_API_KEY", "GOOGLE_CLOUD_API_TOKEN", "GOOGLE_API_TOKEN", "GOOGLE_API_KEY", "GCP_API_KEY", "GOOGLE_CLOUD_KEY", "GCLOUD_API_KEY")
    found = next((n for n in names if os.environ.get(n, "").strip()), None)
    api_key = os.environ.get(found, "").strip() if found else ""
    if found:
        print(f"Google Cloud key found as {found}")
    if api_key:
        try:
            skus = gcp_gpu_skus(http, api_key)
        except FetchError as e:
            print(f"Google Cloud: failed: HTTP {e.status}")
            return
        print(f"Google Cloud: {len(skus)} GPU SKUs. On-demand ones, cheapest region per description:")
        best = defaultdict(lambda: (None, None, 0))
        for sku in skus:
            cat = sku.get("category") or {}
            if cat.get("usageType") != "OnDemand":
                continue
            price, unit = unit_price(sku)
            if price is None:
                continue
            d = sku["description"]
            base = d.split(" running in ")[0]
            cur = best[base]
            if cur[0] is None or price < cur[0]:
                best[base] = (price, unit, len(sku.get("serviceRegions") or []))
        for base, (price, unit, regions) in sorted(best.items()):
            print(f"  {base[:60]:60} ${price:.4f} per {unit} ({regions} regions on the cheapest SKU)")
    else:
        print(f"Google Cloud: no key under any of {', '.join(names)}. "
              f"Names in .env that look like Google's: {', '.join(k for k in os.environ if 'GOOG' in k or 'GCP' in k or 'GCLOUD' in k) or 'none'}")


if __name__ == "__main__":
    sys.exit(main())
