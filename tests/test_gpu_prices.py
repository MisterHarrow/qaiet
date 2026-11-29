"""The AI desk's GPU rent: Azure's keyless retail prices, the cheapest region per GPU, a daily snapshot."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
from typer.testing import CliRunner

from quiet_ai.cli import app
from quiet_ai.http import Http
from quiet_ai.pipeline import gpu_prices
from quiet_ai.store.db import Store

NOW = datetime(2026, 11, 29, 5, 30, tzinfo=timezone.utc)


def vm(sku, region, price, product="Virtual Machines NDsr H100 v5 Series", sku_name="ND96isr H100 v5", unit="1 Hour"):
    return {"armSkuName": sku, "armRegionName": region, "location": region.title(), "retailPrice": price,
            "unitOfMeasure": unit, "productName": product, "skuName": sku_name, "priceType": "Consumption"}


ROWS = [
    vm("Standard_ND96isr_H100_v5", "eastus", 98.32),
    vm("Standard_ND96isr_H100_v5", "westeurope", 127.816),
    vm("Standard_ND96isr_H100_v5", "eastus", 60.0, sku_name="ND96isr H100 v5 Spot"),          # spot: left out
    vm("Standard_ND96isr_H100_v5", "eastus", 50.0, product="Virtual Machines ND H100 Windows"),  # Windows: left out
    vm("Standard_ND96is_MI300X_v5", "eastus2", 48.0),
    vm("Standard_ND128isr_NDR_GB200_v6", "eastus", 108.16),
]


def http(settings, pages=None, status=200, seen=None):
    pages = pages or [{"Items": ROWS, "NextPageLink": None}]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if seen is not None:
            seen.append(request)
        if status != 200:
            return httpx.Response(status)
        n = int(request.url.params.get("page", "0"))
        return httpx.Response(200, json=pages[n])

    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_cheapest_region_per_gpu_on_demand_linux_only(settings):
    best = {b["gpu"]: b for b in gpu_prices.cheapest(ROWS, settings) if b}
    assert set(best) == {"H100", "GB200", "MI300X"}  # H200 and A100 aren't in these rows
    assert (best["H100"]["machine_hour"], best["H100"]["per_gpu"], best["H100"]["region"]) == (98.32, 12.29, "Eastus")
    assert best["GB200"]["per_gpu"] == 27.04 and best["GB200"]["gpus"] == 4


def test_one_filtered_request_following_next_pages(settings):
    seen = []
    pages = [{"Items": ROWS[:2], "NextPageLink": "https://prices.azure.com/api/retail/prices?page=1"},
             {"Items": ROWS[4:], "NextPageLink": None}]
    rows = gpu_prices.azure_rows(http(settings, pages, seen=seen), settings)
    assert len(seen) == 2 and len(rows) == 4
    flt = seen[0].url.params["$filter"]
    assert "priceType eq 'Consumption'" in flt and "armSkuName eq 'Standard_ND96isr_H100_v5'" in flt


def test_block_keeps_a_daily_series(settings):
    store = Store(":memory:")
    cheaper = [vm("Standard_ND96isr_H100_v5", "eastus", 80.0)] + ROWS[1:]
    gpu_prices.update(store, http(settings, [{"Items": ROWS}]), settings, NOW - timedelta(days=1))
    assert gpu_prices.update(store, http(settings, [{"Items": cheaper}]), settings, NOW).startswith("Azure H100 $10.00 (Eastus)")
    b = gpu_prices.block(store, settings)
    assert [p["name"] for p in b["providers"]] == ["Azure", "AWS", "Google Cloud"]  # the columns, settings order
    assert [(p["has"], p["note"]) for p in b["providers"]] == [(True, ""), (False, "no prices yet"), (False, "no prices yet")]
    assert [r["gpu"] for r in b["rows"]] == ["H100", "GB200", "MI300X"]  # rows in settings order, only GPUs with a price
    h100 = b["rows"][0]
    assert h100["cells"][0]["per_gpu"] == 10.0 and h100["cells"][0]["region"] == "Eastus" and h100["cells"][1:] == [None, None]
    assert b["cheapest"]["H100"] == 10.0 and b["unit"] == "USD per GPU-hour"


def test_a_failed_fetch_keeps_the_last_day(settings):
    store = Store(":memory:")
    gpu_prices.update(store, http(settings), settings, NOW - timedelta(days=1))
    assert gpu_prices.update(store, http(settings, status=503), settings, NOW).startswith("Azure not updated")
    assert gpu_prices.block(store, settings)["day"] == "2026-11-28"


def test_ai_masthead_order_map_then_strips_then_the_line(tmp_path):
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    front = (tmp_path / "index.html").read_text()
    at_map, at_models, at_gpu = front.index('<details class="geo-box" open>'), front.index('id="mstrip-h"'), front.index('id="gpu-h"')
    assert at_map < at_models < at_gpu
    if 'class="weather"' in front:
        assert at_gpu < front.index('class="weather"')
    assert '<a href="#mp-h">all models</a>' in front
    assert '<table class="gpu-table">' in front and ">Azure</a></th>" in front and ">AWS</a></th>" in front
    assert "AWS and Google Cloud: no prices yet." in front
    for desk in ("energy", "food"):
        page = (tmp_path / desk / "index.html").read_text()
        assert "gpu-h" not in page and "mstrip-h" not in page



import json  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture
def no_keys(monkeypatch):
    for n in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "GOOGLE_CLOUD_API_KEY", "GOOGLE_CLOUD_API_TOKEN"):
        monkeypatch.delenv(n, raising=False)


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY")
    monkeypatch.setenv("GOOGLE_CLOUD_API_KEY", "test-google-key")


def test_sigv4_matches_aws_published_test_case():
    # AWS's Signature Version 4 test suite, "get-vanilla".
    auth = gpu_prices.sigv4("GET", "example.amazonaws.com", "/", "", {"host": "example.amazonaws.com", "x-amz-date": "20150830T123600Z"},
                            b"", "us-east-1", "service", "AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "20150830T123600Z")
    assert auth == ("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date, "
                    "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31")


def aws_product(itype, location, usd, unit="Hrs"):
    return json.dumps({"product": {"attributes": {"instanceType": itype, "location": location}},
                       "terms": {"OnDemand": {"x": {"priceDimensions": {"y": {"unit": unit, "pricePerUnit": {"USD": str(usd)}}}}}}})


def gcp_sku(desc, regions, usd, usage="OnDemand"):
    units, nanos = int(usd), round((usd - int(usd)) * 1e9)
    return {"description": desc, "category": {"usageType": usage}, "serviceRegions": regions,
            "pricingInfo": [{"pricingExpression": {"usageUnitDescription": "hour", "tieredRates": [{"unitPrice": {"units": str(units), "nanos": nanos}}]}}]}


GCP_SKUS = [
    gcp_sku("Nvidia H100 80GB GPU running in Americas", ["us-central1", "us-east4"], 11.06),
    gcp_sku("A3 Instance Core running in Americas", ["us-central1", "us-east4"], 0.0291),
    gcp_sku("A3 Instance Ram running in Americas", ["us-central1"], 0.0025),
    gcp_sku("Nvidia H100 80GB GPU running in Americas", ["us-central1"], 3.0, usage="Preemptible"),   # spot: left out
    gcp_sku("Nvidia H100 80GB Plus GPU running in Americas", ["us-central1"], 1.0),                     # A3 Mega: not "80GB GPU"
]


def clouds(settings, aws_status=200, gcp_status=200, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if seen is not None:
            seen.append(request)
        host = request.url.host
        if host == "api.pricing.us-east-1.amazonaws.com":
            if aws_status != 200:
                return httpx.Response(aws_status, json={"__type": "UnrecognizedClientException"})
            itype = json.loads(request.content)["Filters"][0]["Value"]
            prices = {"p5.48xlarge": [("US East (N. Virginia)", 55.04), ("Asia Pacific (Tokyo)", 68.0)],
                      "p4de.24xlarge": [("US East (N. Virginia)", 40.97)]}.get(itype, [])
            return httpx.Response(200, json={"PriceList": [aws_product(itype, loc, usd) for loc, usd in prices]})
        if host == "cloudbilling.googleapis.com":
            return httpx.Response(gcp_status, json={"skus": GCP_SKUS} if gcp_status == 200 else {})
        return httpx.Response(200, json={"Items": ROWS})
    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_all_three_providers_land_in_one_table(settings, keys):
    store, seen = Store(":memory:"), []
    note = gpu_prices.update(store, clouds(settings, seen=seen), settings, NOW)
    assert "AWS H100 $6.88 (US East (N. Virginia)), A100 $5.12" in note
    assert "Google Cloud H100 $12.40 (us-central1)" in note  # (8 x 11.06 + 208 x 0.0291 + 1872 x 0.0025) / 8 = 99.2128 / 8
    aws = [r for r in seen if r.url.host == "api.pricing.us-east-1.amazonaws.com"]
    assert aws and all("AKIDEXAMPLE" not in str(r.url) and r.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
                       for r in aws)
    assert "wJalrXUtnFEMI" not in "".join(str(r.headers) + str(r.url) for r in aws)  # the secret never travels
    gcp = [r for r in seen if r.url.host == "cloudbilling.googleapis.com"]
    assert gcp and gcp[0].headers["x-goog-api-key"] == "test-google-key" and "test-google-key" not in str(gcp[0].url)
    b = gpu_prices.block(store, settings)
    h100 = next(r for r in b["rows"] if r["gpu"] == "H100")
    assert [c and c["per_gpu"] for c in h100["cells"]] == [12.29, 6.88, 12.4016]
    assert b["cheapest"]["H100"] == 6.88
    mi300x = next(r for r in b["rows"] if r["gpu"] == "MI300X")
    assert mi300x["why"] == [None, "not offered", "not offered"]


def test_one_provider_failing_leaves_the_others(settings, keys):
    store = Store(":memory:")
    note = gpu_prices.update(store, clouds(settings, aws_status=400), settings, NOW)
    assert "AWS not updated (HTTP 400)" in note and note.startswith("Azure H100") and "Google Cloud H100" in note
    b = gpu_prices.block(store, settings)
    assert [p["has"] for p in b["providers"]] == [True, False, True]


def test_without_keys_only_azure_is_asked(settings, no_keys):
    seen = []
    note = gpu_prices.update(Store(":memory:"), clouds(settings, seen=seen), settings, NOW)
    assert "AWS: no key" in note and "Google Cloud: no key" in note
    assert {r.url.host for r in seen} == {"prices.azure.com"}


def test_google_without_all_parts_gives_no_price_and_says_why(settings):
    rows, notes = gpu_prices.gcp_best(GCP_SKUS[:2], settings)  # no RAM SKU
    assert rows == [] or all(r["gpu"] != "H100" for r in rows)
    assert any(n.startswith("H100: no region with all of gpu (2 regions), core (2 regions), ram (0 regions)") for n in notes)
