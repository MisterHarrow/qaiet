"""One-off probe of the ENTSO-E Transparency Platform API (docs/energy-data-plan.md, step 4).

Run it yourself with the token in the environment; it never prints the token or a request URL:

    set -a; source /Users/ben/git/quiet-ai/.env; set +a; uv run python scripts/probe_entsoe.py [--record]

One request per zone for today's day-ahead prices, one for Sweden's generation by type, and one to test whether the
token is also accepted as a header (so it can stay out of URLs and fixtures).
"""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from quiet_ai.config import load_settings
from quiet_ai.http import FetchError, Http

API = "https://web-api.tp.entsoe.eu/api"
ZONES = {  # EIC codes of bidding zones
    "SE1": "10Y1001A1001A44P", "SE2": "10Y1001A1001A45N", "SE3": "10Y1001A1001A46L", "SE4": "10Y1001A1001A47J",
    "FI": "10YFI-1--------U", "DE-LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C", "NL": "10YNL----------L",
    "ES": "10YES-REE------0", "IT-North": "10Y1001A1001A73I", "PL": "10YPL-AREA-----S", "AT": "10YAT-APG------L",
}


def period(day_offset: int = 0) -> tuple[str, str]:
    """Today's Stockholm day as ENTSO-E's yyyyMMddHHmm in UTC."""
    tz = ZoneInfo("Europe/Stockholm")
    start = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=day_offset)
    end = start + timedelta(days=1)
    f = lambda d: d.astimezone(timezone.utc).strftime("%Y%m%d%H%M")  # noqa: E731
    return f(start), f(end)


def summary(xml: str) -> str:
    res = re.findall(r"<resolution>([^<]+)</resolution>", xml)
    amounts = [float(x) for x in re.findall(r"<price\.amount>([^<]+)</price\.amount>", xml)]
    qty = re.findall(r"<quantity>([^<]+)</quantity>", xml)
    types = sorted(set(re.findall(r"<psrType>([^<]+)</psrType>", xml)))
    if "Acknowledgement_MarketDocument" in xml:
        reason = re.search(r"<text>([^<]+)</text>", xml)
        return f"no data ({reason.group(1)[:80] if reason else 'acknowledgement'})"
    parts = [f"resolution {sorted(set(res))}"]
    if amounts:
        parts.append(f"{len(amounts)} prices, mean {sum(amounts) / len(amounts):.1f} EUR/MWh, min {min(amounts):.1f}, max {max(amounts):.1f}")
    if qty:
        parts.append(f"{len(qty)} quantities, {len(types)} production types {types[:12]}")
    return "; ".join(parts)


def record(token: str) -> None:
    """Save two days of each zone's prices and one day of Sweden's generation as test fixtures
    (tests/fixtures/http, keys energy:entsoe:...). The token goes in a header, so it is in no URL or file."""
    from pathlib import Path

    s = load_settings()
    http = Http(s.http, mode="record", fixtures_dir=Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "http")
    http.set_host_interval("web-api.tp.entsoe.eu", 1.5)
    start, _ = period(-1)
    _, end = period()
    hdr = {"SECURITY_TOKEN": token}
    for name, eic in ZONES.items():
        http.get(API, key=f"energy:entsoe:prices:{name}", headers=hdr, params={
            "documentType": "A44", "in_Domain": eic, "out_Domain": eic, "periodStart": start, "periodEnd": end})
        print(f"recorded prices {name}")
    gs, ge = period()
    http.get(API, key="energy:entsoe:generation:SE", headers=hdr, params={
        "documentType": "A75", "processType": "A16", "in_Domain": "10YSE-1--------K", "periodStart": gs, "periodEnd": ge})
    print("recorded generation SE")
    leaked = [p for p in (Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "http").glob("*") if token in p.read_text(errors="ignore")]
    print("token found in fixtures:", [p.name for p in leaked] or "none")


def main() -> None:
    token = os.environ.get("ENTSOE_API_TOKEN", "")
    if not token:
        sys.exit("ENTSOE_API_TOKEN is not set in this shell.")
    if "--record" in sys.argv:
        record(token)
        return
    s = load_settings()
    http = Http(s.http)
    http.set_host_interval("web-api.tp.entsoe.eu", 1.5)
    start, end = period()
    print(f"day-ahead prices for {start}..{end} UTC")
    for name, eic in ZONES.items():
        try:
            r = http.get(API, key="probe", params={"securityToken": token, "documentType": "A44", "in_Domain": eic,
                                                   "out_Domain": eic, "periodStart": start, "periodEnd": end})
            print(f"  {name:9} {summary(r.content.decode('utf-8', 'replace'))}")
        except FetchError as e:
            print(f"  {name:9} failed: HTTP {e.status}")
    print("generation by type, Sweden (A75, realised)")
    try:
        r = http.get(API, key="probe", params={"securityToken": token, "documentType": "A75", "processType": "A16",
                                               "in_Domain": "10YSE-1--------K", "periodStart": start, "periodEnd": end})
        print(f"  SE        {summary(r.content.decode('utf-8', 'replace'))}")
    except FetchError as e:
        print(f"  SE        failed: HTTP {e.status}")
    print("token as a header instead of in the URL")
    for header in ("SECURITY_TOKEN", "Authorization"):
        value = token if header == "SECURITY_TOKEN" else f"Bearer {token}"
        try:
            r = http.get(API, key="probe", headers={header: value}, params={
                "documentType": "A44", "in_Domain": ZONES["SE3"], "out_Domain": ZONES["SE3"], "periodStart": start, "periodEnd": end})
            print(f"  {header:15} accepted ({'prices' if b'price.amount' in r.content else 'no prices'})")
        except FetchError as e:
            print(f"  {header:15} refused: HTTP {e.status}")


if __name__ == "__main__":
    main()
