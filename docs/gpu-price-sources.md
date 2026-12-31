# GPU price sources (AI desk, "GPU rent")

Checked 2026-11-29 and 2026-11-30. The code is `src/quiet_ai/pipeline/gpu_prices.py`; the settings are `gpu_prices:` in
`config/settings.yaml`. Every source is fetched once per publish or deploy (`qa data`), respecting robots.txt, with the
generic user agent. A failing source is a line in the run log and never stops the publish.

## Needs a key from Benjamin

Free accounts, but each needs a key. Put a key in the main checkout's `.env` (`/Users/ben/git/quiet-ai/.env`, for
local runs) **and** as a GitHub secret of the same name (`gh secret set NAME --repo MisterHarrow/qaiet`; the scheduled
publish and deploy read only the secrets). Keys travel in request headers only, never in URLs, settings or git.

Google, Alibaba and Tencent are wired into the fetch job with keys; AWS no longer needs one. For the others, a fetcher gets written once the key exists; adding
the key alone changes nothing on the page. Some providers ask for a card or ID check even for free use; adding one is
Benjamin's call.

| # | Provider | Where to create the key | Name it | Fetcher |
|---|---|---|---|---|
| 1 | AWS | Not needed any more | — | **Keyless since 2026-11-30**: the per-region price files behind AWS's pricing page (`aws_public_regions`, 10 regions). The signed Price List API stays as a fallback when those fail and `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` are set; the current key was rejected, so replacing it is optional. |
| 2 | Google Cloud | https://console.cloud.google.com/apis/credentials (done) | `GOOGLE_CLOUD_API_KEY` | Built and working. H200's parts are now found by machine family during the publish; the run log names them. |
| 3 | Sakura Internet (Japan) | https://secure.sakura.ad.jp/cloud/ → API keys ([how](https://manual.sakura.ad.jp/cloud/api/apikey.html)) | `SAKURA_API_TOKEN`, `SAKURA_API_SECRET` | To build. |
| 4 | Alibaba Cloud (China) | https://ram.console.alibabacloud.com/manage/ak (done: RAM user `qaiet`, API only, `AliyunECSReadOnlyAccess` + `AliyunBSSReadOnlyAccess`) | `ALIBABA_ACCESS_KEY_ID`, `ALIBABA_ACCESS_KEY_SECRET` | **Built** (2026-11-30): ECS OpenAPI signed with ACS3-HMAC-SHA256 (checked against Alibaba's published example), DescribeInstanceTypes then DescribePrice pay-as-you-go in five regions. Not yet run with the real key; the first publish or deploy after merging shows "Alibaba Cloud …" in the run log with the GPU models Alibaba lists (map new ones via `alibaba_gpu`). |
| 5 | Tencent Cloud (China) | https://console.tencentcloud.com/cam/capi (done: sub-user `qaiet`, programmatic only, `QcloudCVMReadOnlyAccess`) | `TENCENT_SECRET_ID`, `TENCENT_SECRET_KEY` | **Built** (2026-11-30): CVM DescribeZoneInstanceConfigInfos (prices included), TC3-HMAC-SHA256 (canonical request checked against Tencent's example; its example masks the secret, so the final HMAC is checked by structure), five regions. Not yet run with the real key; the run log lists Tencent's GPU families (map with `tencent_gpu` / `tencent_family`). 2026-12-15: with the real key the regions read listed only V100 and T4 families (GN7, GN10X, GN10Xp, BMG5t), and ap-singapore refused the whole-region call (`ZoneNotSupported`); a refused region is now asked zone by zone (DescribeZones), and the log names GPU types listed but sold out. The deploy after that still found Singapore refusing zone by zone. Of the table's chips Tencent rents only the A100 (GT4) by the hour, and it is often sold out: priced on 7 and 9 Dec (Guangzhou, Shanghai), none on 15 Dec. After 30 days without a price the column says "no price lately (its hourly A100 is often sold out)" (Benjamin, 2026-12-15: keep the column). |
| 6 | Huawei Cloud (China) | https://console-intl.huaweicloud.com/iam/#/mine/accessKey | `HUAWEI_ACCESS_KEY`, `HUAWEI_SECRET_KEY` | To build. |
| 7 | NAVER Cloud (Korea) | https://www.ncloud.com/mypage/manage/authkey | `NCLOUD_ACCESS_KEY`, `NCLOUD_SECRET_KEY` | Not needed for now: its GPU page is read without a key (L40S only; H100 and A100 show no price). A key would only add the API's fuller list. |
| 8 | Yandex Cloud (Russia) | https://console.yandex.cloud/ → service account → API key ([how](https://yandex.cloud/en/docs/iam/operations/api-key/create)) | `YANDEX_CLOUD_API_KEY` | To build. |
| 9 | Timeweb Cloud (Russia) | https://timeweb.cloud/my/api-keys | `TIMEWEB_API_TOKEN` | To build; its GPU servers are pre-order only so far. |
| 10 | UpCloud (Finland) | https://hub.upcloud.com/ → People → API access | `UPCLOUD_USERNAME`, `UPCLOUD_PASSWORD` | Low value: no data-centre GPUs in its price list. |
| — | Gcore (Luxembourg) | — | — | Read without a key from https://gcore.com/pricing/ai (allowed); its API host disallows robots, so the API isn't used. |

The console addresses were taken from each provider's documentation and not opened; if one has moved, the provider's
"API keys" or "access keys" documentation page names the current one.

## How the page shows it (Benjamin, 2026-12-01)

The default view is a grid of chips (grouped as Frontier, Workhorse, Previous, Inference, AMD) against where the data
centre is (North America, South America, Europe, Russia, Middle East, Africa, Asia, Oceania). Each cell is the
cheapest price to rent that chip there, from any company, with the provider under it and how many others list it. A
region name is placed by `gpu_prices.place`; a cloud in one place has a `location` in settings; clouds that publish one
price for all their data centres (OVH, Gcore, Nebius, Hyperstack, CoreWeave, Lambda, GMI, Latitude) sit in "Location
not stated" rather than being guessed. Beside it, tabs: the same grid by where the company is based, the full provider table, and prices by
region.

## Why a cell is empty (checked 2026-12-01)

Most dashes mean the provider doesn't rent that GPU at all: Hetzner only RTX PRO cards; Azure no B200, B300 or L40S;
the Russian and Chinese clouds no B-series (export controls), and Alibaba none of H100, H200 or L40S (its own list:
A100, A800, A10, L20N, "GPU H", MI308X); Tencent's international regions only older T4 and V100 machines (mainland
regions are now asked too). The rest:

- **Rented, but no public price:** NAVER H100 and A100 (a "-" on its page; its API with a key might show them),
  Exoscale B300, GB300 at CoreWeave, GMI and Gcore ("contact sales").
- **Rented, not mapped yet:** Azure's RTX PRO 6000 machines (NC…RTXPRO6000BSE_v6), because their GPU counts aren't
  confirmed.
- **Filled on 2026-12-01:** AWS L40S (g6e.48xlarge), B300 (p6-b300.48xlarge) and RTX PRO 6000 (g7e.48xlarge);
  Google's H200 (the catalog filter dropped "A3Ultra" names written without a space; priced since 2026-12-01). Google's
  B200 (A4) has no on-demand processor and memory prices, since Google sells A4 without on-demand capacity; its
  flex-start parts are used instead and labelled.

## Open and in use (no key)

| Column | Where | Source | Notes |
|---|---|---|---|
| Azure | United States | Retail Prices API | Cheapest region, every region in "Prices by region". |
| AWS | United States | Per-region price files behind its pricing page (b0.p.awsstatic.com) | USD on-demand Linux, 10 regions; no key. |
| CoreWeave | United States | Pricing page | USD on-demand price per machine, divided by its GPUs. |
| Lambda | United States | Pricing page | USD on-demand per GPU-hour (8-GPU machines; not the reserved plans), before tax. |
| Verda | Europe (Finland) | `api.verda.com/v1/instance-types` | USD, per location. |
| Hetzner | Europe (Germany) | GPU server page | EUR before VAT; hourly rate plus a one-time setup fee. |
| OVH | Europe (France) | Public order catalog | EUR before VAT; one price for every region. |
| Nebius | Europe (Netherlands) | Prices page | USD on-demand column (not spot). |
| Hyperstack | Europe (UK) | GPU pricing page | USD on-demand table (not reserved or spot). |
| STACKIT | Europe (Germany) | `pim.api.stackit.cloud/v1/skus` | EUR before VAT; GPU per flavor family from its docs (n1 A100 80GB, n2 L40S, n3 H100); metro variants left out. |
| Gcore | Europe (Luxembourg) | "GPU Cloud prices" table on its AI pricing page | USD on-demand per GPU (the first price of each cell). |
| Exoscale | Europe (Switzerland) | `portal.exoscale.com/api/pricing/opencompute` | USD; sizes 1/2/4/8 GPUs from its pricing page. RTX PRO 6000 only (its B300 has no public price). |
| Immers | Russia | Rate JSON behind its prices page | RUB; the GPU alone, processors and memory extra. |
| VK | Russia | Price list page | RUB per minute incl. VAT; 22% VAT taken out. |
| Cloud.ru | Russia | Tariff page | RUB before VAT. A Sberbank company: link only its price page. |
| GMI | Asia (founded in Taiwan) | Pricing page | USD "from" prices. |
| NAVER | Asia (Korea) | GPU server page | KRW before VAT; L40S only (H100, A100 unpriced). |
| E2E | Asia (India) | Schema.org offers on its pricing page | INR before GST. |
| Latitude | South America (founded in Brazil) | Pricing page | USD "starting at" prices. |
| CloudAfrica | Africa (South Africa) | GPU page | ZAR monthly packages before VAT, shown per hour as monthly / 730. |
| HOSTAFRICA | Africa (South Africa) | GPU servers page | ZAR monthly, shown per hour as monthly / 730. |

Currencies: euros, rand and rupees at the ECB's daily reference rate; roubles at ExchangeRate-API's open endpoint
(keyless, credited on the page; the ECB stopped its rouble rate in 2022).

## Open but not used

- Scaleway: its API host's robots.txt is `Disallow: /`.
- Selectel: prices sit in a client-side build file whose units are unclear; too fragile.
- Taiwan AI Cloud (TWSC): robots.txt `Disallow: /`.
- Chunghwa hicloud, Yotta, Magalu Cloud, Locaweb, Cassava, Liquid, Teraco, Africa Data Centres: no public GPU prices.
- CoreWeave, Lambda: prices only on marketing pages (not checked for parsing yet).

## Not checked

No provider's terms of use were checked for reusing price data.
