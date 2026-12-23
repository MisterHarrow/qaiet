# China's AI application layer: plan

Drafted 2026-12-20 for Benjamin to approve step by step. **Step 1 is built** (2026-12-20, on Benjamin's go-ahead): the "What China installs" section on the AI page, after Rising, sorted by the hand list only. Decision 1 (Apple's terms) is settled: allowed (Benjamin, 2026-12-22). Decision 2 is settled too: Haiku sorts every named chart app the hand list doesn't know, once each, in the daily publish only (Benjamin, 2026-12-22: "Turn it on", after the estimate of about $0.04–0.10 once, for roughly 900 named apps, then $0.10–0.15 a month). **Step 2 is built** (2026-12-22, Benjamin: "build step 2 with the countries you suggested"): the top free chart in us, jp, kr, in, br, de, id and sa beside China, and the Productivity and Photo & Video charts in China and the US (those two storefronts were my pick; decision 3 can change them). Updated 2026-12-22: steps 2 and 3 now cover other countries on Apple and Google Play via AppBrain (sources checked that day); monthly-user rankings were looked at and skipped (section 4).

## Summary

- **The gap:** for China we see the press (ITHome, QbitAI, TechNode, Pandaily, Sixth Tone), models (ModelScope, Hugging Face) and one builder board (V2EX 分享创造). We don't see what people in China actually *use* AI for: which apps, for which jobs, and what builders there are shipping on top of models.
- **What this adds:**
  1. **The App Store chart in China:** which AI apps people install, sorted by use case, with daily rank moves. A figure strip, like the GPU and model prices: no model calls, never labeled.
  2. **Juejin (掘金):** the hot lists of China's largest developer community, "AI" and "AI coding". These are builder posts like V2EX's: what people build, run and pay for.
  3. **The same charts elsewhere:** Apple in other countries and by category, and Google Play in 31 countries through AppBrain's public ranking pages, so China reads against the rest of the world.
  4. **More builder feeds that are RSS already**, so only config changes: linux.do's daily top and more V2EX nodes (each one Benjamin's call; see step 5).
- **Cost:** the chart is free (one or two keyless requests per publish, no model calls). Juejin and the extra feeds add Chinese headlines to the relevance, translation and label calls Haiku already makes for V2EX. That is a small, unmeasured cost, measured in step 4 before anything goes live.
- **What doesn't work:** Gitee, GitCode, Xiaohongshu, Zhihu, Bilibili, Jike and the Coze store are closed to us (section 4). Most Chinese builders publish on GitHub and ModelScope, which we already read.

## 1. Sources, checked (2026-12-20)

Checked with the generic user agent (`settings.http.user_agent`), robots.txt first.

| Source | Endpoint | What it gives | robots.txt | Notes |
|---|---|---|---|---|
| App Store charts, China | `GET https://rss.marketingtools.apple.com/api/v2/cn/apps/top-free/100/apps.json` (also `top-paid`) | Rank, app ID, name, developer, release date, App Store URL. 100 rows at most | Allowed (no rules) | Keyless JSON. `genres` is empty and 200 rows fail, so 100 is the ceiling. There is no grossing chart in v2. The old iTunes feed (`itunes.apple.com/cn/rss/…`, which had grossing) is disallowed (`/*/rss/*`) |
| App Store charts, other countries | The same feed with another storefront (`us`, `jp`, `kr`, `in`, `br` …) | As above | Allowed | Checked 2026-12-22: all 20 storefronts tried answer (US, GB, DE, FR, JP, KR, IN, BR, ID, NG, ZA, RU, TR, SA, AE, MX, VN, TW, HK, SG, EG) |
| App Store charts by category | `GET https://apps.apple.com/<cc>/iphone/charts/<genre>` (also `ipad`, `mac`) | Top free and top paid in one category, e.g. `6007` Productivity, `6008` Photo & Video, `6017` Education; app IDs and names in the page's serialized data | Allowed (disallows only `/api/*`, `/v1/*`, search); the charts are in Apple's own sitemaps | HTML, no key. China's Productivity chart (2026-12-21) holds 千问, 豆包, DeepSeek, 元宝, Kimi and 小豆, which the overall top 100 partly misses |
| Google Play charts (AppBrain) | `GET https://www.appbrain.com/stats/google-play-rankings/<chart>/<category>/<cc>` | Google Play's top free, paid, grossing and new free, overall (`application`) or per category; 100 apps per page, 500 deep (`/2` …). Package names and titles in plain HTML | Allowed (disallows search, accounts and `/app_details/`) | 31 countries (us, gb, de, fr, jp, kr, in, br, id, mx, tr, sa, ru, ir, …), no mainland China (Play isn't there). Refreshed daily (`updated_time` 06:36 UTC on 2026-12-21). Its terms page sits behind a Cloudflare check, so unread; AppBrain sells ranking data in a paid tier |
| Juejin hot list | `GET https://api.juejin.cn/content_api/v1/content/article_rank?category_id=<id>&type=hot` | 20 posts per category: title, `content_id` (URL `https://juejin.cn/post/<id>`), views, likes, saves, comments, `hot_rank`, author | `api.juejin.cn/robots.txt` is a 404 (RFC 9309: no restrictions). `juejin.cn` disallows only `/search`, editors and settings | Keyless JSON. Categories from `tag_api/v1/query_category_briefs`: `6809637773935378440` 人工智能 (AI), `7717586684593831946` AI 编程 (AI coding). No summary (`brief` is empty), so title only |
| linux.do | `https://linux.do/top.rss?period=daily`, `/latest.rss` | Discourse RSS: the day's top threads | `User-agent: *` allows `/`. `Content-Signal: search=yes,ai-train=no,use=reference`. It also blocks named AI crawlers (ClaudeBot, CCBot, Bytespider …) | JSON (`/top.json`) answers 403 with a Cloudflare check: RSS only, never the JSON |
| V2EX nodes | `https://www.v2ex.com/feed/<node>.xml` | Node RSS | Allowed | Nodes that exist: `claude` (1,454 topics), `openai` (5,404), `cursor` (488), `localllm` (413), `gemini` (326), `deepseek` (153). `chatgpt`, `ai` and `llm` don't exist. `/api/topics/hot.json` (site-wide hot, keyless) also works |

### What the chart showed today

20 December, China top-free 100. AI-native apps:

- **Assistants:** 千问 #4, 豆包 #6, DeepSeek #80.
- **Creation:** 剪映 #8, 即梦 #98.
- **Office:** WorkBuddy (Tencent) #14, WPS #90.
- **Search and browser:** 夸克 #19, QQ浏览器 #67, 百度 #69.
- **Health:** 蚂蚁阿福 (Ant) #83.
- **AI drama:** 红果漫剧 #2, CLIFF: AI Drama #62.

Incumbents now brand themselves AI too: 支付宝 ("你的AI生活伙伴") #38. That split, AI-native versus AI-branded, is part of the story, so the plan keeps it (section 2).

### Juejin today

- **"AI":** a GPT-6.3 hands-on, "an AI music site with 30k visits vs. a two-button one with 230k", "680M tokens a day: fixing 4 cache misses", "a $7.5B-valued app that faded in 3 months".
- **"AI coding":** LangGraph fan-out, a local RAG demo, "why we removed 80% of our agent's tools", component libraries after AI writes UIs.

This is application-layer talk rather than model news.

## 2. How it fits the code

### App chart (`pipeline/app_charts.py`, `app_charts:` in `settings.yaml`)

- **Fetch:** `qa data` (publish and deploy), one request per chart and storefront. It goes through `http.py` (robots, generic user agent).
- **Store:** an `app_charts` table: date, storefront, chart, rank, app ID, name, developer, release date. One row per app per day, so moves need no extra source. As with `gpu_prices`, only the daily publish stores, so trends start once two days exist.
- **Which apps count as AI, and for what:** a hand-kept list, `app_charts.apps`. Keyed by App Store ID, each entry has a `use` (assistant, creation, office, search, health, education, companion, AI drama …) and a `tier` (`native` or `branded`).
  - Unlisted apps whose name matches an AI keyword (the `relevance.py` lists plus 智能体 and 大模型) count as "AI in the name, not yet sorted". The run log names them so the list can grow.
  - Haiku sorts each named app the hand list doesn't know, once (`app_charts.sort_new`, prompt `app_sort_v1`; decided 2026-12-22, section 5). The hand list wins; the page marks the model's sorting with °.
- **Block (`block()`):**
  - Today's AI apps in the top 100, by rank, with their use and their move over 7 days.
  - New entrants this week.
  - Count per use case.
  - The AI-native share of the top 100, with a 30-day sparkline.
  - In a fold, the AI-branded incumbents.
- **Page:** a section on the AI page, "What China installs", after Rising and The gap (builders and users side by side). It follows the figure rules: ink only, never labeled, never sent to a model, never in the sentiment index.
  - Names are in Chinese with an English gloss from the hand list. Each links to its App Store page. No icons: the page loads no images.
  - Credit: "Apple App Store, China storefront". The About page lists it.
- **Fixtures:** `appcharts:cn:top-free` and `appcharts:cn:top-paid` under `tests/fixtures/http/`, recorded with `--record`.
- **Tests:** parse, ranking moves, the native/branded split, an unlisted AI name, and the 380px layout (`test_site.py`).

### Juejin (`fetchers/juejin.py`)

- **What it is:** a `builder_posts` source, like V2EX, GeekNews and Zenn: kind `social`, shown in a story's Builders line, counted toward its social signal. Its feed is JSON, so it needs a small fetcher. The source entry sets `country: CN`, `language: zh` and `ai_focused: true` (both categories are AI only, so no keyword or desk step).
- **Fetch:** two requests per collect run (both categories). Views, likes and saves go into `Metrics`.
- **Rising:** add `juejin` to `rising.by_source` (likes per day, quota 2). That way a fast-rising post can surface even without a story.
- **Titles:** they are Chinese, so they get `title_en` through `relevance.translate_missing`, like ITHome's.
- **About page:** Juejin is owned by ByteDance, which also sells Doubao and Trae, so posts about those tools may be favoured. The About page says who owns it, as it does for state-aligned outlets.
- **Fixtures:** `juejin:rank:ai` and `juejin:rank:ai-coding`.

### Feed additions (config only)

- `builder_posts`: `linux_do` (`top.rss?period=daily`) and V2EX node feeds (`claude`, `cursor`, `localllm`, …), each mixed-topic, so they go through relevance.
- These are about using tools more than making apps. They help the "how people use it" angle but are model- and tool-centric, so they come last.

## 3. Steps

1. **App chart, China** (no cost): fetcher, table, block, section, About page, fixtures and tests. Then `qa build` and checks in light and dark mode, at desktop width and at 380px. Benjamin approves the use-case list (about 25 apps to start) and the section's place on the page.
2. **Apple elsewhere** (no cost, Benjamin decides which countries): top free for a set of storefronts (for example `us`, `jp`, `kr`, `in`, `br`, `de`, `id`, `sa`), plus the Productivity and Photo & Video charts in China and a few others. About 15–30 requests per publish. The page adds a country grid: the AI share per country, the apps that chart in many countries, and their makers. `app_charts.storefronts` becomes a list; the table already has a `storefront` column. In India, Indonesia and much of Africa few people use iPhones, and the page says so.
3. **Google Play via AppBrain** (no cost; Benjamin decides after reading AppBrain's terms, decision 4): a fetcher for AppBrain's ranking pages (`top_free` and `top_new_free`, overall and Productivity, in the countries of step 2 that AppBrain covers), one request per chart and country per publish, in the same `app_charts` table with a `store` column (`apple`, `play`). Play apps are matched by package name, so the hand list gains `packages:` beside `ids:`. "Top new free" is where new AI apps show first. The credit names AppBrain and Google Play. If the terms rule it out, ask AppBrain.
4. **Juejin:** fetcher, source entry, Rising entry and fixtures. Before it goes live, measure what it adds: one `--record` collect plus counting new items a day, so Benjamin sees the Haiku cost (relevance and translation) per day before saying yes.
5. **linux.do and V2EX nodes** (Benjamin decides, one by one):
   - **linux.do:** allowed for generic clients, but it says AI crawlers aren't welcome. Our agent isn't on its list, but the site is read for an AI-labeled digest.
   - **Both:** noisy (proxy nodes and account sharing on linux.do, subscription chatter on V2EX).
6. **Later, probe only:** the Cyberspace Administration of China's batches of registered generative-AI services (生成式人工智能服务已备案信息). That would be the official list of deployed services, by company and use. robots.txt on `www.cac.gov.cn` allows the announcements; I haven't checked whether the 2026 batches exist or what format their attachments use.

## 4. Not chosen

| Source | Why not |
|---|---|
| Gitee | robots.txt disallows `/api/v*`. `/explore` returns a JS bot check (HTTP 405) |
| GitCode | `api.gitcode.com/robots.txt` disallows everything. `gitcode.com/robots.txt` is a 404, but its pages are JS-rendered |
| Xiaohongshu | `User-agent: *` / `Disallow: /` |
| Zhihu | Most content needs a login. Its robots.txt is written for named search engines |
| Bilibili | Its ranking API needs request signing (wbi). Doing that would be working around a protection |
| Jike (即刻) | Needs a login |
| Coze store | `/store/agent` now redirects to a JS-only TRAE page |
| 36Kr, 机器之心 | No feed (bot check or HTML); see `global-coverage-plan.md` |
| AICPB (AI产品榜) | Monthly AI-app rankings by active users, but `/api` is disallowed and the rankings are its product; licence unknown |
| iTunes legacy RSS (grossing) | Disallowed (`/*/rss/*`) |
| Android stores, mainland China | Probed 2026-12-22. Huawei AppGallery: robots.txt allows only the home and Featured pages; its data API answers 403 "InterfaceCode Verification failed" (signed requests). 应用宝: HTTP 567 (anti-bot). Xiaomi: allowed, but its web chart is frozen (no Doubao, DeepSeek or Qwen in its top 100). OPPO, vivo, Meizu, 360, Baidu, Coolapk: no web chart, or one loaded through disallowed paths. Their charts live in the phone apps |
| Qimai (七麦), Diandian, Chandashi, ASO100 | Commercial app-data services. Qimai's robots.txt allows everything, but its API answers "Access Error" without its request signature |
| Google Play directly | Charts load through `/_/…batchexecute`, which robots.txt disallows (`Disallow: /_`); the chart pages hold no app list without it. Paid APIs (SerpApi, Apify) exist. AppBrain (step 3) is the free route |
| AppFigures, Sensor Tower, AppMagic | AppFigures' top-apps pages answer 403; Sensor Tower and AppMagic load their charts with JavaScript from APIs |
| Monthly-user rankings (QuestMobile, AIGCRank) | Skipped (Benjamin, 2026-12-22). QuestMobile's free figures come twice a year through the press; AIGCRank's app ranking is monthly but has nothing after July 2026. No feed, so hand-entered and months old |
| Open-source chart archives | Checked 2026-12-22: `guillaume-rygn/store-data`, `e-hai/Appstore_Top_30`, `hacisimsek/chartlog` and others. All started in late 2026, run by one person and unlicensed (chartlog's code is MIT); the complete ones read Apple's old RSS, the Lookup API and Play's `batchexecute`, all disallowed for us. Nothing to adopt |

## 5. For Benjamin to decide

1. **Apple's terms:** decided (Benjamin, 2026-12-22): "allowed". We show rank, name, developer and a link to the App Store, with no icons, from the marketing feed and the chart pages.
2. **Sorting apps:** decided (Benjamin, 2026-12-22): "Turn it on". Haiku sorts each new app once, in the daily publish; estimated about $0.04–0.10 the first time and $0.10–0.15 a month, within the $30 LLM cap.
3. **Countries and categories** for Apple (step 2).
4. **AppBrain** (step 3): read its terms (behind a Cloudflare check, so I couldn't) or ask AppBrain, then yes or no.
5. **Juejin:** go live after step 4's cost measurement?
6. **linux.do** and which **V2EX nodes**.
