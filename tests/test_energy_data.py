"""The energy desk's day-ahead prices: ENTSO-E first, Energinet as the fallback, stored as daily values, shown
beside the news."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from typer.testing import CliRunner

from quiet_ai.cli import app
from quiet_ai.http import Http
from quiet_ai.pipeline import energy_data
from quiet_ai.site import build
from quiet_ai.store.db import Store

NOW = datetime(2026, 11, 27, 5, 30, tzinfo=timezone.utc)  # 06:30 in Stockholm, the morning publish
FIXTURES = Path(__file__).parent / "fixtures" / "http"


def xml(zone: str) -> bytes:
    return (FIXTURES / f"energy_entsoe_prices_{zone}.xml").read_bytes()


def quarter_hours(area: str, day: str, price: float, n: int = 96) -> list[dict]:
    """A Stockholm day's 15-minute Energinet prices (CET is UTC+1 in November)."""
    start = datetime.fromisoformat(day).replace(tzinfo=timezone.utc) - timedelta(hours=1)
    return [{"TimeUTC": (start + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%S"), "PriceArea": area,
             "DayAheadPriceEUR": price + (i % 4)} for i in range(n)]


def mock(settings, entsoe=None, energinet=None, seen=None):
    """entsoe: zone code -> XML bytes, or an int status; energinet: records, or an int status."""
    eic_to_zone = {z.eic: z.code for z in settings.energy_data.price_zones}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if seen is not None:
            seen.append(request)
        if request.url.host == "web-api.tp.entsoe.eu":
            body = (entsoe or {}).get(eic_to_zone.get(request.url.params.get("in_Domain")), 404)
            return httpx.Response(body, text="") if isinstance(body, int) else httpx.Response(200, content=body)
        if isinstance(energinet, int):
            return httpx.Response(energinet)
        return httpx.Response(200, json={"records": energinet or []})

    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("ENTSOE_API_TOKEN", "test-token")


@pytest.fixture
def no_token(monkeypatch):
    monkeypatch.delenv("ENTSOE_API_TOKEN", raising=False)


def day_mean(points, day):
    days = energy_data.daily(points, "Europe/Stockholm")
    return round(sum(days[day]) / len(days[day]), 2), len(days[day])


def test_entsoe_keeps_the_coupled_day_ahead_series():
    # DE-LU sends two day-ahead series a day; sequence 1 matches the coupled price (Energinet's DE: 301.82).
    assert day_mean(energy_data.parse_entsoe(xml("DE-LU")), "2026-11-27") == (301.82, 96)
    # Spain also sends intraday auctions (contract type A07): only the day-ahead one counts.
    mean, n = day_mean(energy_data.parse_entsoe(xml("ES")), "2026-11-27")
    assert n == 96 and mean == pytest.approx(221.92, abs=0.01)


def test_entsoe_fills_left_out_positions_forward():
    # SE4 sent 95 points for the 27th: the left-out quarter-hour carries the price before it.
    assert day_mean(energy_data.parse_entsoe(xml("SE4")), "2026-11-27")[1] == 96


def test_entsoe_acknowledgement_means_no_data():
    ack = b'<Acknowledgement_MarketDocument xmlns="urn:x"><Reason><text>No matching data found</text></Reason></Acknowledgement_MarketDocument>'
    assert energy_data.parse_entsoe(ack) == []


def test_one_request_per_shown_zone_with_the_token_in_a_header(settings, token):
    seen = []
    shown = [z for z in settings.energy_data.price_zones if z.show]
    note = energy_data.update(Store(":memory:"), mock(settings, {z.code: xml(z.code) for z in shown}, seen=seen), settings, NOW)
    assert note.startswith(f"{len(shown) * 2} zone-days") and "not updated" not in note
    assert len(seen) == len(shown) == 9  # no Energinet request when ENTSO-E answered for every zone
    for r in seen:
        assert r.headers["SECURITY_TOKEN"] == "test-token" and "test-token" not in str(r.url)
    q = parse_qs(urlsplit(str(seen[0].url)).query)
    assert q["documentType"] == ["A44"] and q["periodStart"] == ["202611202300"] and q["periodEnd"] == ["202611282300"]


def test_without_a_key_energinet_covers_its_zones(settings, no_token):
    seen = []
    recs = quarter_hours("SE3", "2026-11-27", 100.0) + quarter_hours("DE", "2026-11-27", 200.0)
    note = energy_data.update(Store(":memory:"), mock(settings, energinet=recs, seen=seen), settings, NOW)
    assert len(seen) == 1 and seen[0].url.host == "api.energidataservice.dk"
    q = parse_qs(urlsplit(str(seen[0].url)).query)
    assert q["start"] == ["2026-11-21T00:00"] and q["end"] == ["2026-11-29T00:00"]  # Danish time, a week back
    assert '"SE3"' in q["filter"][0] and '"DE"' in q["filter"][0] and "SE1" not in q["filter"][0]
    assert "no ENTSOE_API_TOKEN" in note and "not updated: SE1, SE2, SE4, FI, FR, PL, ES" in note


def test_a_failed_zone_falls_back_and_entsoe_wins_where_both_have_a_day(settings, token):
    store = Store(":memory:")
    entsoe = {"SE3": 503, "DE-LU": xml("DE-LU")}
    recs = quarter_hours("SE3", "2026-11-27", 100.0) + quarter_hours("DE", "2026-11-27", 999.0)
    energy_data.update(store, mock(settings, entsoe, recs), settings, NOW)
    b = energy_data.block(store, settings, NOW)
    by = {a["code"]: a for a in b["areas"]}
    assert by["SE3"]["source"] == "energinet" and by["SE3"]["mean"] == 101.5
    assert by["DE-LU"]["source"] == "entsoe" and by["DE-LU"]["mean"] == 301.82  # Energinet's 999 isn't used
    assert [s["name"] for s in b["sources"]] == ["ENTSO-E", "Energinet"]


def test_rows_stored_before_entsoe_still_show(settings, no_token):
    # Before 2026-11-27 Energinet's Germany was stored under its own code, "DE".
    store = Store(":memory:")
    energy_data.save(store, "energinet", "DE", {"2026-11-26": [300.0, 302.0]}, NOW)
    b = energy_data.block(store, settings, NOW)
    assert b["areas"][0]["code"] == "DE-LU" and b["areas"][0]["mean"] == 301.0 and b["areas"][0]["partial"]


def test_block_shows_the_latest_day_and_a_week_of_means(settings, token):
    store = Store(":memory:")
    for i, day in enumerate(["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28"]):  # the 28th is tomorrow
        energy_data.save(store, "entsoe", "SE1", {day: [100.0 + 10 * i, 103.0 + 10 * i]}, NOW)
    b = energy_data.block(store, settings, NOW)
    se1 = b["areas"][0]
    assert b["day"] == "2026-11-27" and se1["mean"] == 121.5 and se1["min"] == 120.0 and se1["max"] == 123.0
    assert [p["date"] for p in se1["series"]] == ["2026-11-25", "2026-11-26", "2026-11-27"]  # not tomorrow
    assert [a["code"] for a in b["areas"]] == ["SE1"]  # zones without that day are left out


def test_a_failed_fetch_keeps_the_last_day_and_never_raises(settings, token):
    store = Store(":memory:")
    energy_data.update(store, mock(settings, {"SE2": xml("SE2")}), settings, NOW)
    note = energy_data.update(store, mock(settings, {}, energinet=500), settings, NOW)
    assert "not updated" in note and "Energinet" in note
    assert energy_data.block(store, settings, NOW)["day"] == "2026-11-27"


def test_hidden_zones_are_not_fetched(settings, token):
    seen = []
    energy_data.update(Store(":memory:"), mock(settings, {}, seen=seen), settings, NOW)
    asked = {r.url.params.get("in_Domain") for r in seen if r.url.host == "web-api.tp.entsoe.eu"}
    hidden = {z.eic for z in settings.energy_data.price_zones if not z.show}
    assert hidden and not asked & hidden


def test_off_or_empty_gives_no_block(settings):
    store = Store(":memory:")
    assert energy_data.block(store, settings, NOW) is None
    settings.energy_data.enabled = False
    assert energy_data.update(store, None, settings, NOW) == "off"


def test_price_sparkline_is_ink_only():
    svg = str(build.price_spark([{"date": "2026-11-26", "value": -3.0}, {"date": "2026-11-27", "value": 120.4}], "Sweden SE3"))
    assert 'aria-label="Sweden SE3: daily mean over 2 days, −3 to 120 € per MWh"' in svg
    assert "polyline" in svg and 'class="now"' in svg
    for stance in ("crit", "pos", "area-", "signal"):
        assert stance not in svg


def test_dry_run_build_shows_the_strip_on_the_energy_desk_only(tmp_path):
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    energy = (tmp_path / "energy" / "index.html").read_text()
    assert '<section class="data-strip"' in energy and "Sweden SE1" in energy and "Spain" in energy
    assert 'href="https://transparency.entsoe.eu/">ENTSO-E</a>' in energy and 'class="zone">Austria' not in energy
    assert "prices-h" not in (tmp_path / "index.html").read_text()
    assert "prices-h" not in (tmp_path / "biotech" / "index.html").read_text()
    about = (tmp_path / "about" / "index.html").read_text()
    assert "ENTSO-E Transparency Platform</a>" in about and "(Source: Energinet)" in about


def test_qa_data_fetches_into_the_database_and_never_fails(settings, tmp_path, monkeypatch, token):
    from quiet_ai import cli
    from tests.conftest import make_ctx

    settings.db_path = str(tmp_path / "q.db")
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(cli, "_context", lambda mode, fetch_state=None: make_ctx(settings, mock(settings, {"FR": xml("FR")}), now=NOW))
    res = CliRunner().invoke(app, ["data"])
    assert res.exit_code == 0 and "1 of 9 zones" in res.output, res.output
    assert energy_data.block(Store(settings.db_path), settings, NOW)["areas"][0]["code"] == "FR"
    monkeypatch.setattr(cli, "_context", lambda mode, fetch_state=None: make_ctx(settings, mock(settings, {}, energinet=503), now=NOW))
    res = CliRunner().invoke(app, ["data"])
    assert res.exit_code == 0 and "not updated" in res.output  # a deploy never fails on it
