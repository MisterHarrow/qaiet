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
    assert [p["name"] for p in b["providers"]] == ["Azure", "AWS", "Google", "CoreWeave", "Lambda", "Verda", "Hetzner", "OVH", "Nebius", "Hyperstack", "STACKIT", "Exoscale", "Gcore",
                                                  "Immers", "VK", "Cloud.ru", "GMI", "Alibaba", "Tencent", "NAVER", "E2E", "Latitude", "CloudAfrica", "HOSTAFRICA"]  # the columns, settings order
    assert [(p["has"], p["note"]) for p in b["providers"]][:3] == [(True, ""), (False, "no prices yet"), (False, "no prices yet")]
    assert [r["gpu"] for r in b["rows"]] == ["H100", "GB200", "MI300X"]  # rows in settings order, only GPUs with a price
    h100 = b["rows"][0]
    assert h100["cells"][0]["per_gpu"] == 10.0 and h100["cells"][0]["region"] == "Eastus" and h100["cells"][1:] == [None] * 23
    assert b["cheapest"]["H100"] == 10.0 and b["unit"] == "USD per GPU-hour"
    # Statistics (2026-12-08): one cloud so far; the cut from $12.29 to $10.00 shows as all time (two snapshots).
    st = b["stats"]
    assert (st["clouds"], st["of"]) == (1, 24) and [c["gpu"] for c in st["chips"]] == ["GB200", "H100", "MI300X"]
    h = next(c for c in st["chips"] if c["gpu"] == "H100")
    assert (h["clouds"], h["min"], h["min_by"], h["median"], h["spread"]) == (1, 10.0, "Azure", 10.0, None)
    assert st["most_often"] == [{"provider": "Azure", "chips": 3}] and st["widest"] is None
    [m] = st["moves"]
    assert (m["days"], m["since"], m["cuts"], m["rises"]) == (0, "2026-11-28", 1, 0)
    assert m["biggest_cut"] == {"provider": "Azure", "gpu": "H100", "pct": -18.6, "was": 12.29, "now": 10.0}


def test_gpu_stats_compare_clouds_and_skip_exchange_rate_noise(settings):
    store = Store(":memory:")
    day = "2026-11-29"
    with store.conn:
        store.conn.executemany("INSERT INTO gpu_prices(day, provider, gpu, sku, region, machine_hour, gpus, per_gpu, updated_at) "
                               "VALUES (?, ?, ?, 'x', ?, ?, 1, ?, ?)",
                               [(d, p, g, r, v, v, d) for d, p, g, r, v in [
                                   ("2026-11-28", "azure", "H100", "eastus", 10.0), (day, "azure", "H100", "eastus", 10.0),
                                   ("2026-11-28", "ovh", "H100", "GRA", 3.001), (day, "ovh", "H100", "GRA", 3.003),  # rate noise
                                   (day, "lambda", "H100", "US", 2.5), ("2026-11-28", "lambda", "H100", "US", 2.0)]])
        store.conn.executemany("INSERT INTO gpu_region_prices(day, provider, gpu, region, machine_hour, per_gpu) VALUES (?, ?, ?, ?, ?, ?)",
                               [(day, "azure", "H100", "eastus", 10.0, 10.0), (day, "ovh", "H100", "GRA", 3.003, 3.003),
                                (day, "lambda", "H100", "US", 2.5, 2.5)])
    st = gpu_prices.block(store, settings)["stats"]
    [h] = st["chips"]
    assert (h["clouds"], h["min"], h["min_by"], h["max_by"], h["median"], h["spread"]) == (3, 2.5, "Lambda", "Azure", 3.003, 4.0)
    assert st["widest"]["gpu"] == "H100" and st["regions"] == 3
    [m] = st["moves"]
    assert (m["cuts"], m["rises"], m["compared"]) == (0, 1, 3) and m["biggest_rise"]["provider"] == "Lambda"
    assert {a["area"] for a in st["by_area"]} == {"United States", "Europe"}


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
    assert at_map < at_models < front.index('id="mp-h"') < at_gpu  # GPU rent at the bottom (2026-12-08)
    if 'class="weather"' in front:
        assert at_models < front.index('class="weather"') < at_gpu
    assert '<a href="#mp-h">all models</a> · <a href="#gpu-h">GPU rent</a>' in front
    assert 'class="mp-stats gpu-st"' in front and '<caption class="eyebrow">By chip</caption>' in front
    assert '<table class="gg gpu-main" data-sortable>' in front and 'id="gpu-tab-all" data-default' in front and ">Azure</a></th>" in front and ">AWS</a></th>" in front
    assert "Google and Alibaba: no prices yet." in front  # AWS comes from its public price files
    # Tencent has its own sentence (2026-12-15): its hourly A100 is often sold out
    assert "Tencent: no price lately (its hourly A100 is often sold out)." in front
    assert 'title="Tencent: no price lately' in front
    for desk in ("energy", "food"):
        page = (tmp_path / desk / "index.html").read_text()
        assert "gpu-h" not in page and "mstrip-h" not in page



import json  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture
def no_keys(monkeypatch):
    for n in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "GOOGLE_CLOUD_API_KEY", "GOOGLE_CLOUD_API_TOKEN", "ALIBABA_ACCESS_KEY_ID",
              "ALIBABA_ACCESS_KEY_SECRET", "TENCENT_SECRET_ID", "TENCENT_SECRET_KEY"):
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


FIX = Path(__file__).parent / "fixtures" / "http"
KEYLESS = {"api.verda.com": "gpu_verda.json", "eu.api.ovh.com": "gpu_ovh.json", "www.e2enetworks.com": "gpu_e2e.html",
           "www.hetzner.com": "gpu_hetzner.html", "immers.cloud": "gpu_immers.json", "cloud.vk.ru": "gpu_vk.html",
           "cloud.ru": "gpu_cloudru.html", "www.gmicloud.ai": "gpu_gmi.html", "www.latitude.sh": "gpu_latitude.html",
           "open.er-api.com": "gpu_rub.json", "nebius.com": "gpu_nebius.html", "www.hyperstack.cloud": "gpu_hyperstack.html",
           "pim.api.stackit.cloud": "gpu_stackit.json", "portal.exoscale.com": "gpu_exoscale.json",
           "cloudafrica.net": "gpu_cloudafrica.html", "hostafrica.co.za": "gpu_hostafrica.html",
           "www.coreweave.com": "gpu_coreweave.html", "lambda.com": "gpu_lambda.html", "gcore.com": "gpu_gcore.html",
           "www.ncloud.com": "gpu_naver.html",
           "www.ecb.europa.eu": "gpu_ecb.xml"}


def clouds(settings, aws_status=200, gcp_status=200, seen=None, keyless_status=200, aws_public=False):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if seen is not None:
            seen.append(request)
        host = request.url.host
        if host == "b0.p.awsstatic.com":  # AWS's public price files: off unless a test asks, so the signed path is tested
            ok = aws_public and "N.%20Virginia" in str(request.url.raw_path, "ascii")
            return httpx.Response(200, content=(FIX / "gpu_awspub.json").read_bytes()) if ok else httpx.Response(404)
        if host in KEYLESS:  # the recorded responses of Verda, OVHcloud, E2E Networks and the ECB
            return httpx.Response(keyless_status, content=(FIX / KEYLESS[host]).read_bytes() if keyless_status == 200 else b"")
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
    assert [c and c["per_gpu"] for c in h100["cells"]][:3] == [12.29, 6.88, 12.4016]
    mi300x = next(r for r in b["rows"] if r["gpu"] == "MI300X")
    assert mi300x["why"][:3] == [None, "not offered", "not offered"]


def test_one_provider_failing_leaves_the_others(settings, keys):
    store = Store(":memory:")
    note = gpu_prices.update(store, clouds(settings, aws_status=400), settings, NOW)
    assert "AWS not updated (HTTP 400)" in note and note.startswith("Azure H100") and "Google Cloud H100" in note
    b = gpu_prices.block(store, settings)
    assert [p["has"] for p in b["providers"]] == [True, False, True] + [True] * 14 + [False, False] + [True] * 5  # Alibaba, Tencent: no key here


def test_without_keys_only_the_keyless_clouds_are_asked(settings, no_keys):
    seen = []
    note = gpu_prices.update(Store(":memory:"), clouds(settings, seen=seen), settings, NOW)
    assert "AWS: no key" in note and "Google Cloud: no key" in note
    assert {r.url.host for r in seen} == {"prices.azure.com", "b0.p.awsstatic.com", *KEYLESS}


def test_google_without_all_parts_gives_no_price_and_says_why(settings):
    rows, notes = gpu_prices.gcp_best(GCP_SKUS[:2], settings)  # no RAM SKU
    assert rows == [] or all(r["gpu"] != "H100" for r in rows)
    assert any(n.startswith("H100: no region with all of gpu (2 regions), core (2 regions), ram (0 regions)") for n in notes)


def test_every_region_is_kept_with_statistics(settings, keys):
    store = Store(":memory:")
    gpu_prices.update(store, clouds(settings), settings, NOW)
    b = gpu_prices.block(store, settings)
    h100 = next(r for r in b["rows"] if r["gpu"] == "H100")["regional"]
    # Azure: Eastus 98.32 and Westeurope 127.816 (spot and Windows left out); AWS: two regions; Google: us-central1.
    assert [(p["provider"], p["regions"]) for p in h100["providers"]][:3] == [("Azure", 2), ("AWS", 2), ("Google", 1)]
    settings.gpu_prices.providers = settings.gpu_prices.providers[:3]
    h100 = next(r for r in gpu_prices.block(store, settings)["rows"] if r["gpu"] == "H100")["regional"]
    assert h100["all"]["regions"] == 5 and h100["all"]["min"] == 6.88 and h100["all"]["max"] == 15.977
    assert [x["per_gpu"] for x in h100["list"]] == sorted(x["per_gpu"] for x in h100["list"])  # cheapest first
    assert h100["list"][0] == {"provider": "AWS", "region": "US East (N. Virginia)", "per_gpu": 6.88, "machine_hour": 55.04}
    azure = next(p for p in h100["providers"] if p["provider"] == "Azure")
    assert azure["median"] == 14.1335 and azure["spread"] == 1.3


def test_a_days_regions_are_replaced_not_merged(settings, no_keys):
    store = Store(":memory:")
    gpu_prices.update(store, http(settings), settings, NOW)
    gpu_prices.update(store, http(settings, [{"Items": [vm("Standard_ND96isr_H100_v5", "eastus", 98.32)]}]), settings, NOW)
    n = store.conn.execute("SELECT COUNT(*) FROM gpu_region_prices WHERE gpu = 'H100'").fetchone()[0]
    assert n == 1  # West Europe dropped out today, so it's gone from today's rows


def test_prices_by_region_render_closed(tmp_path, no_keys):
    # The recorded price lists have the H200 in seventeen regions; each GPU is a sub-tab of "By region".
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    front = (tmp_path / "index.html").read_text()
    assert '<div class="tab-panel gpu-regions" data-tab="By region" id="gpu-tab-reg" data-more="Show all regions">' in front
    assert '<div class="tabset sub" data-tabs>' in front and 'data-tab="H200" id="gpu-reg-h200"' in front
    assert '<p class="gpu-sum">17 regions' in front and '<h4 class="tab-h">H200</h4>' in front
    assert front.index('class="gpu-table gpu-stats"') < front.index('class="gpu-table gpu-list"')


# -- Clouds based outside the US (2026-11-29) ----------------------------------------------------------------------

def test_european_and_asian_clouds_from_their_recorded_price_lists(settings, no_keys):
    store = Store(":memory:")
    note = gpu_prices.update(store, clouds(settings), settings, NOW)
    rates = gpu_prices.ecb_rates(clouds(settings), settings)
    usd, inr = rates["USD"], rates["INR"]
    # Verda: the largest machine (8 GPUs), every location; its confidential-computing (.CC) twin at $1.00 is ignored.
    assert "Verda H100 $5.29 (FIN-01)" in note and "$0.12" not in note
    # OVHcloud: h100-1520 is 4 GPUs at 1,120,000,000 x 1e-8 EUR = €11.20 an hour; the monthly plan is ignored.
    b = gpu_prices.block(store, settings)
    cols = [p["key"] for p in b["providers"]]
    h100 = next(r for r in b["rows"] if r["gpu"] == "H100")
    ovh = h100["cells"][cols.index("ovh")]
    assert ovh["gpus"] == 4 and ovh["region"] == "all regions" and ovh["sku"] == "h100-1520, €11.20 an hour"
    assert ovh["per_gpu"] == round(11.20 * usd / 4, 4)
    # E2E Networks: one GPU, rupees before GST, matched by the offer URL's end (the 40GB A100 is a different offer).
    e2e = h100["cells"][cols.index("e2e")]
    assert e2e["gpus"] == 1 and e2e["region"] == "India" and e2e["per_gpu"] == round(379.05 * usd / inr, 4)
    a100 = next(r for r in b["rows"] if r["gpu"] == "A100")
    assert a100["cells"][cols.index("e2e")]["sku"] == "NVIDIA A100 GPU Cloud Instance, ₹189.00 an hour"
    b300 = next(r for r in b["rows"] if r["gpu"] == "B300")
    assert b300["why"][cols.index("azure")] == "not offered" and b300["cells"][cols.index("verda")]
    assert b["areas"] == [{"name": "United States", "span": 5}, {"name": "Europe", "span": 8}, {"name": "Russia", "span": 3},
                          {"name": "Asia", "span": 5}, {"name": "South America", "span": 1}, {"name": "Africa", "span": 2}]


def test_without_the_ecb_rates_euro_and_rupee_prices_wait(settings, no_keys):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.host == "www.ecb.europa.eu":
            return httpx.Response(503)
        if request.url.host in KEYLESS:
            return httpx.Response(200, content=(FIX / KEYLESS[request.url.host]).read_bytes())
        return httpx.Response(200, json={"Items": ROWS})
    store = Store(":memory:")
    note = gpu_prices.update(store, Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None), settings, NOW)
    assert "ECB rates not fetched (HTTP 503), so the euro and rupee prices not updated" in note and "Verda H100" in note
    assert store.conn.execute("SELECT COUNT(*) FROM gpu_prices WHERE provider IN ('ovh', 'e2e', 'hetzner', 'stackit', 'cloudafrica', 'hostafrica')").fetchone()[0] == 0


def test_a_changed_price_list_is_a_line_in_the_log_not_a_failure(settings, no_keys):
    note = gpu_prices.update(Store(":memory:"), clouds(settings, keyless_status=500), settings, NOW)
    assert "Verda not updated (HTTP 500)" in note and note.startswith("Azure H100")


def test_the_table_groups_providers_by_where_they_are_based(tmp_path, no_keys):
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    front = (tmp_path / "index.html").read_text()
    # Providers down, grouped by base; chips across in the grids' order (the same way round as the other tabs).
    table = front[front.index('id="gpu-tab-all"'):front.index('id="gpu-tab-reg"')]
    areas = [a for a in ("United States", "Europe", "Russia", "Asia", "South America", "Africa")
             if f'<tr class="gp-area"><th scope="rowgroup"' in table and f'>{a}</th></tr>' in table]
    assert areas == ["United States", "Europe", "Russia", "Asia", "South America", "Africa"]
    assert table.index(">United States</th></tr>") < table.index(">Azure</a></th>") < table.index(">Europe</th></tr>") < table.index(">Hetzner</a></th>")
    head = table[:table.index("</thead>")]
    grid = front[front.index('id="gpu-tab-loc"'):front.index('id="gpu-tab-base"')]
    chips = lambda h: [c for c in ("B300", "B200", "GB200", "H200", "H100", "A100", "L40S", "RTX PRO 6000", "MI300X") if f">{c}<" in h]
    assert chips(head) and sorted(chips(head), key=head.index) == sorted(chips(grid[:grid.index("</thead>")]), key=grid.index)
    assert 'data-more="Show all 24 providers"' in front and "data-tabs data-even" in front
    assert '<span class="info" tabindex="0" aria-describedby="gpu-info">' in front  # the notes sit in the info hover
    assert "converted at the ECB" in front and "ExchangeRate-API</a>" in front and "divided by 730" in front


def test_hetzner_gpu_servers_from_its_page(settings, no_keys):
    servers = gpu_prices.hetzner_servers((FIX / "gpu_hetzner.html").read_text())
    assert [(x["name"], x["gpus"], x["eur_hour"]) for x in servers] == [("GEX45", 1, 0.3429), ("GEX63", 1, 1.6009), ("GEX131", 1, 2.4022),
                                                                         ("GEX430", 4, 5.7676)]
    rows = gpu_prices.hetzner_best(servers, settings, 1.10)
    assert len(rows) == 1 and rows[0]["gpu"] == "RTX PRO 6000" and rows[0]["gpus"] == 4  # the server with the most
    assert rows[0]["per_gpu"] == round(5.7676 * 1.10 / 4, 4) and rows[0]["sku"].startswith("GEX430, €5.77 an hour plus a one-time setup fee")


# -- Russia, Taiwan-founded and Brazil-founded clouds (Benjamin, 2026-11-30) ----------------------------------------

def test_russian_clouds_in_roubles_converted_and_without_vat(settings, no_keys):
    store = Store(":memory:")
    note = gpu_prices.update(store, clouds(settings), settings, NOW)
    b = gpu_prices.block(store, settings)
    cols = [p["key"] for p in b["providers"]]
    cell = {r["gpu"]: r["cells"] for r in b["rows"]}
    # Immers: the GPU alone, ₽320 an hour at 82 roubles to the dollar.
    assert cell["H100"][cols.index("immers")]["per_gpu"] == round(320 / 82, 4) and "processors and memory extra" in cell["H100"][cols.index("immers")]["sku"]
    # VK: the 8-GPU H200 server at ₽146.85 a minute including 22% VAT.
    vk = cell["H200"][cols.index("vk")]
    assert vk["gpus"] == 8 and vk["per_gpu"] == round(146.85 * 60 / 1.22 / 82 / 8, 4) and vk["sku"].startswith("GPU-240-2048-H200-8")
    # Cloud.ru: of the two 8-GPU A100 machines, the cheaper (₽2,400 before VAT); the H100 is the NVLink machine.
    assert cell["A100"][cols.index("cloudru")]["per_gpu"] == round(2400 / 82 / 8, 4)
    assert cell["H100"][cols.index("cloudru")]["sku"] == "4x H100 NVLink, ₽2,800.00 an hour before VAT"
    assert "Immers.cloud H100 $3.90 (Russia)" in note


def test_gmi_and_latitude_from_prices(settings, no_keys):
    store = Store(":memory:")
    gpu_prices.update(store, clouds(settings), settings, NOW)
    b = gpu_prices.block(store, settings)
    cols = [p["key"] for p in b["providers"]]
    cell = {r["gpu"]: r["cells"] for r in b["rows"]}
    assert cell["GB200"][cols.index("gmi")]["per_gpu"] == 8.0 and cell["H100"][cols.index("gmi")]["per_gpu"] == 2.6
    assert cell["B300"][cols.index("latitude")]["per_gpu"] == 8.0  # $64 an hour for 8
    assert cell["H100"][cols.index("latitude")]["per_gpu"] == 1.68 and b["cheapest"]["H100"] == 1.68


def test_without_the_rouble_rate_the_russian_clouds_wait(settings, no_keys):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.host == "open.er-api.com":
            return httpx.Response(503)
        if request.url.host in KEYLESS:
            return httpx.Response(200, content=(FIX / KEYLESS[request.url.host]).read_bytes())
        return httpx.Response(200, json={"Items": ROWS})
    store = Store(":memory:")
    note = gpu_prices.update(store, Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None), settings, NOW)
    assert "rouble rate not fetched (HTTP 503), so the Russian clouds not updated" in note and "GMI Cloud H100" in note
    assert store.conn.execute("SELECT COUNT(*) FROM gpu_prices WHERE provider IN ('immers', 'vk', 'cloudru')").fetchone()[0] == 0


def test_numbers_in_either_notation():
    assert gpu_prices._num("1 586 000") == 1586000 and gpu_prices._num("18,36") == 18.36 and gpu_prices._num("46,720") == 46720
    assert gpu_prices._num("1,230.50") == 1230.5


# -- The other open price lists: Nebius, Hyperstack, STACKIT, Exoscale, CloudAfrica, HOSTAFRICA (2026-11-30) --------

def test_nebius_and_hyperstack_on_demand_not_spot_or_reserved(settings):
    nebius = {r["gpu"]: r["per_gpu"] for r in gpu_prices.nebius_best((FIX / "gpu_nebius.html").read_text(), settings)}
    assert nebius["H100"] == 4.5 and nebius["L40S"] == 1.55  # not the spot "from $0.79"
    hyper = {r["gpu"]: r["per_gpu"] for r in gpu_prices.hyperstack_best((FIX / "gpu_hyperstack.html").read_text(), settings)}
    assert hyper["H100"] == 3.2 and hyper["A100"] == 1.6  # not the reserved $2.72 after the on-demand table


def test_stackit_largest_flavor_not_metro_with_the_gpu_from_its_docs(settings):
    rows = {r["gpu"]: r for r in gpu_prices.stackit_best(json.loads((FIX / "gpu_stackit.json").read_text()), settings, 1.0)}
    assert rows["H100"]["sku"].startswith("n3.104d.g8") and rows["H100"]["gpus"] == 8
    assert rows["A100"]["sku"].startswith("n1.28d.g2")  # n1.56d.g4 is a metro variant, on request
    assert rows["L40S"]["region"] == "EU01"


def test_exoscale_largest_size_in_dollars(settings):
    rows = gpu_prices.exoscale_best(json.loads((FIX / "gpu_exoscale.json").read_text()), settings)
    assert [(r["gpu"], r["gpus"], r["machine_hour"]) for r in rows] == [("RTX PRO 6000", 8, 15.9722)]


def test_african_monthly_packages_shown_per_hour_and_said_so(settings):
    ca = gpu_prices.cloudafrica_best((FIX / "gpu_cloudafrica.html").read_text(), settings, 0.05)
    assert ca[0]["gpus"] == 2 and ca[0]["per_gpu"] == round(145000 / 730 * 0.05 / 2, 4)  # not the MIG slices
    assert "a month" in ca[0]["sku"] and "/ 730" in ca[0]["sku"]
    ha = gpu_prices.hostafrica_best((FIX / "gpu_hostafrica.html").read_text(), settings, 0.05)
    assert ha[0]["sku"].startswith("Neural 96, R35,000") and ha[0]["per_gpu"] == round(35000 / 730 * 0.05, 4)  # the whole card


def test_coreweave_machines_and_lambda_on_demand(settings):
    cw = {r["gpu"]: r for r in gpu_prices.coreweave_best((FIX / "gpu_coreweave.html").read_text(), settings)}
    assert cw["H100"]["gpus"] == 8 and cw["H100"]["per_gpu"] == round(49.24 / 8, 4)
    assert cw["GB200"]["gpus"] == 4 and cw["GB200"]["per_gpu"] == 10.5
    lam = {r["gpu"]: r["per_gpu"] for r in gpu_prices.lambda_best((FIX / "gpu_lambda.html").read_text(), settings)}
    assert lam == {"H100": 4.59, "B200": 7.69, "A100": 3.19}  # the on-demand table, not the reserved "2 weeks – 1 year" plans


def test_google_parts_found_by_machine_family_when_the_exact_pattern_misses(settings):
    skus = [gcp_sku("Nvidia H200 GPU running in Americas", ["us-east5"], 10.0),            # not "H200 141GB GPU"
            gcp_sku("A3Ultra Cores running in Americas", ["us-east5"], 0.03),             # not "A3 Ultra Instance Core"
            gcp_sku("A3 Ultra Memory running in Americas", ["us-east5"], 0.004),
            gcp_sku("A3 Ultra Spot Cores running in Americas", ["us-east5"], 0.001, usage="Preemptible")]
    rows, notes = gpu_prices.gcp_best(skus, settings)
    h200 = next(r for r in rows if r["gpu"] == "H200")
    assert h200["machine_hour"] == round(8 * 10.0 + 224 * 0.03 + 2952 * 0.004, 4)
    assert any(n.startswith("H200 core found by family: A3Ultra Cores running in Americas") for n in notes)


# -- Alibaba Cloud (Benjamin's read-only key, 2026-11-30) ------------------------------------------------------------

def test_acs3_matches_alibabas_published_example():
    h = gpu_prices.acs3("POST", "ecs.cn-shanghai.aliyuncs.com",
                        {"ImageId": "win2019_1809_x64_dtc_zh-cn_40G_alibase_20230811.vhd", "RegionId": "cn-shanghai"},
                        {"x-acs-action": "RunInstances", "x-acs-version": "2014-05-26", "x-acs-date": "2023-10-26T10:22:32Z",
                         "x-acs-signature-nonce": "3156853299f313e23d1673dc12e1703d"}, b"", "YourAccessKeyId", "YourAccessKeySecret")
    assert h["authorization"] == ("ACS3-HMAC-SHA256 Credential=YourAccessKeyId,SignedHeaders=host;x-acs-action;x-acs-content-sha256;"
                                  "x-acs-date;x-acs-signature-nonce;x-acs-version,"
                                  "Signature=06563a9e1b43f5dfe96b81484da74bceab24a1d853912eee15083a6f0f3283c0")
    assert gpu_prices.acs3_query({"a b": "x*y~"}) == "a%20b=x%2Ay~"


def alibaba(settings, seen, sold=("ap-southeast-1", "cn-hongkong")):
    types = [{"InstanceTypeId": "ecs.gn7e-c16g1.4xlarge", "GPUSpec": "NVIDIA A100", "GPUAmount": 1},
             {"InstanceTypeId": "ecs.ebmgn7e.32xlarge", "GPUSpec": "NVIDIA A100", "GPUAmount": 8},
             {"InstanceTypeId": "ecs.gn8v.48xlarge", "GPUSpec": "NVIDIA H20", "GPUAmount": 8}]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(400)
        seen.append(request)
        action, region = request.headers["x-acs-action"], request.url.params["RegionId"]
        if action == "DescribeInstanceTypes":
            return httpx.Response(200, json={"InstanceTypes": {"InstanceType": types}})
        if region not in sold:
            return httpx.Response(400, json={"Code": "InvalidInstanceType.NotFound"})
        usd = {"ap-southeast-1": 24.0, "cn-hongkong": 22.0}[region]
        return httpx.Response(200, json={"PriceInfo": {"Price": {"TradePrice": usd, "OriginalPrice": usd, "Currency": "USD"}}})
    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_alibaba_prices_the_type_with_the_most_gpus_in_each_region(settings):
    seen = []
    rows, notes = gpu_prices.alibaba_best(alibaba(settings, seen), settings, "LTAIexample", "secret-example", None)
    a100 = next(r for r in rows if r["gpu"] == "A100")
    assert a100["gpus"] == 8 and a100["region"] == "cn-hongkong" and a100["per_gpu"] == 2.75 and set(a100["regions"]) == {"ap-southeast-1", "cn-hongkong"}
    assert notes[0] == "Alibaba GPU models: NVIDIA A100, NVIDIA H20"  # so new models can be mapped
    for r in seen:  # the key and secret never travel in the URL; the signature is in the header
        assert "LTAIexample" not in str(r.url) and "secret-example" not in str(r.url) + str(r.headers)
        assert r.headers["authorization"].startswith("ACS3-HMAC-SHA256 Credential=LTAIexample,")
        assert r.method == "POST" and r.url.host.startswith("ecs.") and r.url.host.endswith(".aliyuncs.com")


def test_alibaba_without_its_key_is_not_asked(settings, no_keys, monkeypatch):
    monkeypatch.delenv("ALIBABA_ACCESS_KEY_ID", raising=False)
    seen = []
    note = gpu_prices.update(Store(":memory:"), clouds(settings, seen=seen), settings, NOW)
    assert "Alibaba Cloud: no key" in note and not any("aliyuncs" in r.url.host for r in seen)



# -- Tencent Cloud (Benjamin's read-only key, 2026-11-30) ------------------------------------------------------------

def test_tc3_canonical_request_matches_tencents_published_example(monkeypatch):
    # Tencent's example masks its SecretKey, so its signature can't be reproduced; the canonical request can.
    seen = {}
    real = gpu_prices.hashlib.sha256

    def spy(data=b""):
        h = real(data)
        if data.startswith(b"POST\n/\n"):
            seen["canonical"] = h.hexdigest()
        return h
    monkeypatch.setattr(gpu_prices.hashlib, "sha256", spy)
    payload = b'{"Limit": 1, "Filters": [{"Values": ["unnamed"], "Name": "instance-name"}]}'
    h = gpu_prices.tc3("cvm.tencentcloudapi.com", "cvm", "DescribeInstances", "2017-03-12", "ap-guangzhou", payload, 1551113065,
                       "AKIDEXAMPLE", "secret")
    assert seen["canonical"] == "2815843035062fffda5fd6f2a44ea8a34818b0dc46f024b8b3786976a3adda7a"
    assert h["Authorization"].startswith("TC3-HMAC-SHA256 Credential=AKIDEXAMPLE/2019-02-25/cvm/tc3_request, SignedHeaders=content-type;host, Signature=")
    assert h["X-TC-Timestamp"] == "1551113065" and h["X-TC-Region"] == "ap-guangzhou"


def tencent_http(settings, seen, error_region=None, zoned=False):
    items = [{"Zone": "ap-singapore-3", "InstanceType": "GT4.41XLARGE948", "InstanceFamily": "GT4", "GpuCount": 8, "Gpu": 8,
              "Remark": "NVIDIA A100", "Status": "SELL", "Price": {"UnitPrice": 28.0, "ChargeUnit": "HOUR"}},
             {"Zone": "ap-singapore-3", "InstanceType": "GT4.4XLARGE96", "InstanceFamily": "GT4", "GpuCount": 1, "Gpu": 1,
              "Remark": "NVIDIA A100", "Status": "SELL", "Price": {"UnitPrice": 3.6, "ChargeUnit": "HOUR"}},
             {"Zone": "ap-singapore-3", "InstanceType": "S5.LARGE8", "InstanceFamily": "S5", "GpuCount": 0, "Status": "SELL",
              "Price": {"UnitPrice": 0.1, "ChargeUnit": "HOUR"}}]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        seen.append(request)
        region, action = request.headers["x-tc-region"], request.headers["x-tc-action"]
        if region == error_region:
            return httpx.Response(200, json={"Response": {"Error": {"Code": "AuthFailure.SignatureFailure"}}})
        if zoned and region == "ap-singapore":  # the whole-region call is refused; zone 1 too, zone 3 answers
            if action == "DescribeZones":
                return httpx.Response(200, json={"Response": {"ZoneSet": [{"Zone": z, "ZoneState": "AVAILABLE"} for z in ("ap-singapore-1", "ap-singapore-3")]}})
            zone = next((f["Values"][0] for f in json.loads(request.content).get("Filters", []) if f["Name"] == "zone"), None)
            if zone != "ap-singapore-3":
                return httpx.Response(200, json={"Response": {"Error": {"Code": "InvalidParameterValue.ZoneNotSupported"}}})
        return httpx.Response(200, json={"Response": {"InstanceTypeQuotaSet": items if region == "ap-singapore" else []}})
    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_tencent_prices_the_type_with_the_most_gpus_and_reports_errors(settings, no_keys, monkeypatch):
    monkeypatch.setenv("TENCENT_SECRET_ID", "AKIDexample")
    monkeypatch.setenv("TENCENT_SECRET_KEY", "secret-example")
    settings.gpu_prices.providers = [p for p in settings.gpu_prices.providers if p.key in ("azure", "tencent")]
    store, seen = Store(":memory:"), []
    note = gpu_prices.update(store, tencent_http(settings, seen, error_region="ap-tokyo"), settings, NOW)
    assert "Tencent Cloud A100 $3.50 (ap-singapore)" in note  # $28 for 8
    assert "Tencent GPU families: GT4: NVIDIA A100" in note and "not read: ap-tokyo Tencent AuthFailure.SignatureFailure" in note
    for r in seen:
        assert "secret-example" not in str(r.headers) + str(r.url) + r.content.decode() and "AKIDexample" not in str(r.url)


def test_tencent_asks_zone_by_zone_when_a_region_refuses_the_whole_region_call(settings, no_keys, monkeypatch):
    """ap-singapore answered ZoneNotSupported (2026-12): its zones are asked one by one, a refusing zone skipped."""
    monkeypatch.setenv("TENCENT_SECRET_ID", "AKIDexample")
    monkeypatch.setenv("TENCENT_SECRET_KEY", "secret-example")
    settings.gpu_prices.providers = [p for p in settings.gpu_prices.providers if p.key in ("azure", "tencent")]
    settings.gpu_prices.tencent_regions = ["ap-singapore"]
    store, seen = Store(":memory:"), []
    note = gpu_prices.update(store, tencent_http(settings, seen, zoned=True), settings, NOW)
    assert "Tencent Cloud A100 $3.50 (ap-singapore) [Tencent GPU families: GT4: NVIDIA A100]" in note  # no "not read"
    assert [r.headers["x-tc-action"] for r in seen if "x-tc-action" in r.headers] == ["DescribeZoneInstanceConfigInfos", "DescribeZones",
                                                       "DescribeZoneInstanceConfigInfos", "DescribeZoneInstanceConfigInfos"]


def test_tencent_names_gpu_types_that_are_listed_but_sold_out(settings):
    configs = {"ap-tokyo": [{"InstanceFamily": "GT4", "GpuCount": 8, "Remark": "NVIDIA A100", "Status": "SOLD_OUT",
                             "Price": {"UnitPrice": 28.0, "ChargeUnit": "HOUR"}}]}
    rows, notes = gpu_prices.tencent_best(configs, settings)
    assert rows == [] and notes == ["Tencent listed no GPU types", "not on sale: GT4 (ap-tokyo)"]
    configs = {r: [{"InstanceFamily": f, "GpuCount": 1, "Status": "SOLD_OUT"} for f in ("GN10X", "GN7", "GT4")]
               for r in ("ap-beijing", "ap-shanghai")}
    _, notes = gpu_prices.tencent_best(configs, settings)  # the table's family (GT4, the A100) first, once per family
    assert notes[-1] == "not on sale: GT4 (ap-beijing, ap-shanghai); GN10X (ap-beijing, ap-shanghai); GN7 (ap-beijing, ap-shanghai)"



# -- AWS without a key, Gcore, NAVER (2026-11-30) --------------------------------------------------------------------

def test_aws_from_its_public_price_files_without_a_key(settings, no_keys):
    store, seen = Store(":memory:"), []
    note = gpu_prices.update(store, clouds(settings, seen=seen, aws_public=True), settings, NOW)
    assert "AWS H100 $6.88 (US East (N. Virginia))" in note and "AWS: no key" not in note
    assert not any(r.url.host == "api.pricing.us-east-1.amazonaws.com" for r in seen)  # the signed API isn't needed
    b = gpu_prices.block(store, settings)
    aws = b["providers"][[p["key"] for p in b["providers"]].index("aws")]
    assert aws["has"] and aws["note"] == ""


def test_gcore_on_demand_per_gpu_and_naver_only_where_priced(settings):
    gc = {r["gpu"]: r["per_gpu"] for r in gpu_prices.gcore_best((FIX / "gpu_gcore.html").read_text(), settings)}
    assert gc == {"H100": 3.0, "H200": 3.5, "B300": 6.6, "L40S": 1.4, "A100": 1.5}  # not the reserved prices after "/"
    nv = gpu_prices.naver_best((FIX / "gpu_naver.html").read_text(), settings, 0.001)
    assert [(r["gpu"], r["gpus"]) for r in nv] == [("L40S", 4)] and nv[0]["sku"].startswith("gp4ls64-g3")  # H100, A100: "-"


# -- Gaps found on the live table (2026-12-01) -----------------------------------------------------------------------

def test_google_catalog_keeps_family_names_written_without_a_space(settings):
    skus = [gcp_sku("Nvidia H200 GPU running in Americas", ["us-east5"], 10.0),
            gcp_sku("A3Ultra Instance Core running in Americas", ["us-east5"], 0.03),
            gcp_sku("A3Ultra Instance Ram running in Americas", ["us-east5"], 0.004),
            gcp_sku("Some Unrelated Thing running in Americas", ["us-east5"], 1.0)]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, json={"skus": skus})
    kept = gpu_prices.gcp_skus(Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None), settings, "k")
    assert {s["description"] for s in kept} >= {"A3Ultra Instance Core running in Americas", "A3Ultra Instance Ram running in Americas"}
    rows, _ = gpu_prices.gcp_best(kept, settings)
    assert any(r["gpu"] == "H200" for r in rows)


def test_google_names_its_candidates_when_a_family_part_is_missing(settings):
    skus = [gcp_sku("Nvidia H200 GPU running in Americas", ["us-east5"], 10.0),
            gcp_sku("A3 Mega Cores running in Americas", ["us-east5"], 0.03)]
    _, notes = gpu_prices.gcp_best(skus, settings)
    assert any(n.startswith("H200 candidates: A3 Mega Cores") for n in notes)


def test_aws_instance_gpu_count_can_differ_from_azures(settings):
    l40s = next(g for g in settings.gpu_prices.gpus if g.label == "L40S")
    assert l40s.aws_type == "g6e.48xlarge" and l40s.aws_gpus == 8


def test_alibaba_mainland_prices_in_yuan_are_converted(settings):
    seen = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(400)
        seen.append(request)
        if request.headers["x-acs-action"] == "DescribeInstanceTypes":
            return httpx.Response(200, json={"InstanceTypes": {"InstanceType": [{"InstanceTypeId": "ecs.gn7e.32xlarge", "GPUSpec": "NVIDIA A100", "GPUAmount": 8}]}})
        if request.url.params["RegionId"] != "cn-hangzhou":
            return httpx.Response(400, json={"Code": "InvalidInstanceType.NotFound"})
        return httpx.Response(200, json={"PriceInfo": {"Price": {"TradePrice": 160.0, "Currency": "CNY"}}})
    rows, _ = gpu_prices.alibaba_best(Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None),
                                      settings, "LTAIx", "sx", 0.14)
    a100 = next(r for r in rows if r["gpu"] == "A100")
    assert a100["region"] == "cn-hangzhou" and a100["per_gpu"] == round(160.0 * 0.14 / 8, 4)


# -- The grids: where the data centre is, and where the company is based (2026-12-01) --------------------------------

def test_regions_map_to_continents():
    p = gpu_prices.place
    assert p("US East") == "North America" and p("ZA North") == "Africa" and p("AE North") == "Middle East"
    assert p("Africa (Cape Town)") == "Africa" and p("Asia Pacific (Sydney)") == "Oceania" and p("Asia Pacific (Tokyo)") == "Asia"
    assert p("europe-west4") == "Europe" and p("us-central1") == "North America" and p("cn-hangzhou") == "Asia"
    assert p("FIN-01") == "Europe" and p("BR South") == "South America" and p("Russia") == "Russia"
    assert p("Gcore regions") == "Location not stated" and p("Exoscale zones", "Europe") == "Europe"


def test_location_grid_puts_a_price_where_the_data_centre_is_not_where_the_company_is(settings, no_keys):
    store = Store(":memory:")
    gpu_prices.update(store, clouds(settings), settings, NOW)
    b = gpu_prices.block(store, settings)
    g = b["grids"]
    assert [grp["name"] for grp in g["groups"]][:2] == ["Frontier", "Workhorse"]
    loc = {r["name"]: dict(zip(g["chips"], r["cells"])) for r in g["location"]["rows"]}
    base = {r["name"]: dict(zip(g["chips"], r["cells"])) for r in g["base"]["rows"]}
    # Azure (a US company) prices the H100 in West Europe: it counts in Europe by location, in the US by base.
    eu = store.conn.execute("SELECT 1 FROM gpu_region_prices WHERE provider = 'azure' AND gpu = 'H100' AND region = 'Westeurope'").fetchone()
    assert eu and loc["Europe"]["H100"]  # Azure's West Europe price is in the Europe row
    assert "Azure" not in [base["Europe"]["H100"]["provider"]] and base["United States"]["H100"]
    # Clouds with one price for all their places sit in their own row.
    assert "Location not stated" in loc and loc["Location not stated"]["H100"]["provider"] in ("Latitude", "GMI", "Gcore", "Nebius", "Hyperstack", "CoreWeave", "Lambda", "OVH")
    h100 = g["world"][g["chips"].index("H100")]
    assert h100["per_gpu"] == min(c["per_gpu"] for c in (r[g["chips"].index("H100")] for r in [x["cells"] for x in g["location"]["rows"]]) if c)
    assert b["headline"]["gpu"] == "H100" and b["headline"]["count"] == h100["count"]


def test_grids_render_as_tabs_location_first(tmp_path, no_keys):
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    front = (tmp_path / "index.html").read_text()
    tabs = [front.index(f'data-tab="{t}"') for t in ("Data centre", "Company base", "All providers", "By region")]
    assert tabs == sorted(tabs) and '<div class="tabset" data-tabs data-even>' in front
    assert '<h3 class="tab-h">Where the data centre is</h3>' in front  # the heading without JS
    assert '<tr class="gg-unplaced"><th scope="row" data-v="Location not stated"><span class="pl-l">Location not stated</span><span class="pl-s" aria-hidden="true" title="Location not stated">Not stated</span></th>' in front
    # GPU rent sits at the bottom, under Model prices (Benjamin, 2026-12-08), not in the masthead beside the model strip.
    assert 'ai-pair' not in front
    assert front.index('id="mstrip-h"') < front.index('id="rising-h"') < front.index('id="mp-h"') < front.index('id="gpu-h"')



def test_google_b200_falls_back_to_flex_start_parts_and_says_so(settings):
    skus = [gcp_sku("Nvidia B200 GPU running in Americas", ["us-central1"], 9.0),
            gcp_sku("A4 Instance Core running in Americas", ["us-central1"], 0.02, usage="DWS"),       # flex-start only
            gcp_sku("A4 Instance Ram running in Americas", ["us-central1"], 0.002, usage="DWS"),
            gcp_sku("A4 Spot Instance Core running in Americas", ["us-central1"], 0.001, usage="Preemptible")]
    rows, notes = gpu_prices.gcp_best(skus, settings)
    b200 = next(r for r in rows if r["gpu"] == "B200")
    assert b200["machine_hour"] == round(8 * 9.0 + 224 * 0.02 + 3968 * 0.002, 4)
    assert "flex-start price" in b200["sku"] and any(n.startswith("B200 core from flex-start") for n in notes)
    h100 = [r for r in rows if r["gpu"] == "H100"]
    assert not h100 or "flex-start" not in h100[0]["sku"]


# -- Reservation-only chips and flex-start prices (2026-12-01) -------------------------------------------------------

def test_reservation_only_chips_say_so_instead_of_a_dash(settings, no_keys, tmp_path):
    store = Store(":memory:")
    gpu_prices.update(store, clouds(settings), settings, NOW)
    b = gpu_prices.block(store, settings)
    cols = [p["key"] for p in b["providers"]]
    gb200 = next(r for r in b["rows"] if r["gpu"] == "GB200")
    assert gb200["why"][cols.index("gcp")].startswith("reserved: by reservation only (A4X")
    assert gb200["why"][cols.index("aws")].startswith("reserved: by capacity reservation only")
    chip = b["grids"]["chips"].index("GB200")
    assert any("Google" in x for x in b["grids"]["reserved"][chip])
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    front = (tmp_path / "index.html").read_text()
    assert '<sup class="rsv-mark" title="Also by reservation only: ' in front and '">reserved</td>' in front


def test_a_flex_start_price_is_tagged_in_the_grid(settings):
    store = Store(":memory:")
    gpu_prices._save(store, settings, [gpu_prices._best_row("B200", "gcp", "8x B200 GPU, flex-start price (Google has no on-demand capacity for it)",
                                                            8, {"us-central1": 80.0})], NOW)
    b = gpu_prices.block(store, settings)
    cell = next(r for r in b["rows"] if r["gpu"] == "B200")["cells"][[p["key"] for p in b["providers"]].index("gcp")]
    assert cell["flex"]
    loc = {r["name"]: r["cells"] for r in b["grids"]["location"]["rows"]}
    assert loc["North America"][b["grids"]["chips"].index("B200")]["flex"]
    assert b["grids"]["world"][b["grids"]["chips"].index("B200")]["flex"]


# -- Chip versions (2026-12-01) --------------------------------------------------------------------------------------

def test_variants_label_a_different_version_and_say_when_it_is_not_stated(settings):
    gpus = {g.label: g for g in settings.gpu_prices.gpus}
    v = gpu_prices.variant_of
    assert v(settings, "ovh", gpus["H100"]) == {"variant": "PCIe", "odd": True, "why": v(settings, "ovh", gpus["H100"])["why"]}
    assert "HBM2e" in v(settings, "ovh", gpus["H100"])["why"]
    assert v(settings, "hetzner", gpus["RTX PRO 6000"])["variant"] == "Max-Q"
    assert v(settings, "aws", gpus["H100"]) == {"variant": "SXM", "odd": False, "why": ""}
    assert v(settings, "gmi", gpus["H100"])["variant"] == ""            # GMI doesn't say: "version not stated"
    assert v(settings, "e2e", gpus["L40S"])["variant"] == "PCIe"        # the L40S comes in one version only


def test_the_variant_reaches_the_grid_and_the_page(settings, no_keys, tmp_path):
    store = Store(":memory:")
    gpu_prices.update(store, clouds(settings), settings, NOW)
    b = gpu_prices.block(store, settings)
    cols = [p["key"] for p in b["providers"]]
    h100 = next(r for r in b["rows"] if r["gpu"] == "H100")
    assert h100["cells"][cols.index("ovh")]["odd"] and h100["main"] == "SXM"
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    front = (tmp_path / "index.html").read_text()
    assert '<span class="var">PCIe</span>' in front and '<span class="var">Max-Q</span>' in front
    assert 'title="H100: SXM unless marked"' in front and "version not stated" in front


def test_google_gpu_slice_is_the_whole_price_per_gpu(settings):
    # From the live catalog (2026-12-01): A4 has no core or RAM SKUs; its GPU SKU is a slice with both included.
    skus = [gcp_sku("A4 Nvidia B200 (1 gpu slice) running in Americas", ["us-central1"], 11.0),
            gcp_sku("B200 (1 gpu slice) attached to DWS Defined Duration VMs running in Americas", ["us-central1"], 6.0)]
    rows, notes = gpu_prices.gcp_best(skus, settings)
    b200 = next(r for r in rows if r["gpu"] == "B200")
    assert b200["per_gpu"] == 11.0 and "per GPU slice" in b200["sku"] and "B200: priced per GPU slice" in notes


def test_google_gpu_found_by_its_name_without_the_word_gpu(settings):
    skus = [gcp_sku("Nvidia RTX PRO 6000 running in Belgium", ["europe-west1"], 4.0),
            gcp_sku("G4 Instance Core running in Belgium", ["europe-west1"], 0.03),
            gcp_sku("G4 Instance Ram running in Belgium", ["europe-west1"], 0.004)]
    rows, _ = gpu_prices.gcp_best(skus, settings)
    rtx = next(r for r in rows if r["gpu"] == "RTX PRO 6000")
    assert rtx["machine_hour"] == round(8 * 4.0 + 384 * 0.03 + 1440 * 0.004, 4)


def test_google_rtx_pro_6000_by_its_catalog_name(settings):
    # Google's G4 GPU SKU is "RTX 6000 96GB" (from the run log, 2026-12-01); its flex-start twin is left out.
    skus = [gcp_sku("RTX 6000 96GB running in Belgium", ["europe-west1"], 4.5),
            gcp_sku("RTX 6000 96GB attached to DWS Defined Duration VMs running in Belgium", ["europe-west1"], 2.0),
            gcp_sku("G4 Instance Core running in Belgium", ["europe-west1"], 0.03),
            gcp_sku("G4 Instance Ram running in Belgium", ["europe-west1"], 0.004)]
    rows, _ = gpu_prices.gcp_best(skus, settings)
    rtx = next(r for r in rows if r["gpu"] == "RTX PRO 6000")
    assert rtx["machine_hour"] == round(8 * 4.5 + 384 * 0.03 + 1440 * 0.004, 4) and "flex" not in rtx["sku"]


# -- Trends (2026-12-01) ---------------------------------------------------------------------------------------------

def test_trend_is_like_for_like_so_a_new_provider_does_not_move_it(settings):
    store = Store(":memory:")
    day1, day2, day3 = NOW - timedelta(days=2), NOW - timedelta(days=1), NOW
    row = lambda prov, usd: gpu_prices._best_row("H100", prov, "x", 1, {"r": usd})  # noqa: E731
    gpu_prices._save(store, settings, [row("azure", 10.0), row("aws", 6.0)], day1)
    gpu_prices._save(store, settings, [row("azure", 9.0), row("aws", 6.0), row("latitude", 1.0)], day2)  # a cheap newcomer
    gpu_prices._save(store, settings, [row("azure", 9.0), row("aws", 5.4), row("latitude", 1.0)], day3)
    providers = settings.gpu_prices.providers
    (t,) = gpu_prices.trends(store, settings, providers, ["H100"], NOW.date().isoformat())
    # Day 2: azure -10%, aws 0%, latitude 0% (its own first price) -> median 0%; day 3: -10%, -10%, 0% -> median -10%.
    assert [p["value"] for p in t["points"]] == [0.0, 0.0, -10.0] and t["change"] == -10.0 and t["providers"] == 3
    (none,) = gpu_prices.trends(store, settings, providers, ["B300"], NOW.date().isoformat())
    assert none is None


def test_trend_row_renders(tmp_path, no_keys):
    res = CliRunner().invoke(app, ["build", "--dry-run", "--out", str(tmp_path)])
    assert res.exit_code == 0, res.output
    front = (tmp_path / "index.html").read_text()
    assert '<tr class="gg-trend" data-pin><th scope="row"' in front and ">30-day trend</th>" in front
