# China's AI application layer: plan

Drafted 2026-12-20 for Benjamin to approve step by step. **Step 1 is built** (2026-12-20, on Benjamin's go-ahead): the "What China installs" section on the AI page, after Rising, sorted by the hand list only. Decisions 1 (Apple's terms) and 2 (a model sorting new apps) in section 5 are still open.

## Summary

- **The gap:** for China we see the press (ITHome, QbitAI, TechNode, Pandaily, Sixth Tone), models (ModelScope, Hugging Face) and one builder board (V2EX 分享创造). We don't see what people in China actually *use* AI for: which apps, for which jobs, and what builders there are shipping on top of models.
- **What this adds:**
  1. **The App Store chart in China:** which AI apps people install, sorted by use case, with daily rank moves. A figure strip, like the GPU and model prices: no model calls, never labeled.
  2. **Juejin (掘金):** the hot lists of China's largest developer community, "AI" and "AI coding". These are builder posts like V2EX's: what people build, run and pay for.
  3. **More builder feeds that are RSS already**, so only config changes: linux.do's daily top and more V2EX nodes (each one Benjamin's call; see step 4).
- **Cost:** the chart is free (one or two keyless requests per publish, no model calls). Juejin and the extra feeds add Chinese headlines to the relevance, translation and label calls Haiku already makes for V2EX. That is a small, unmeasured cost, measured in step 3 before anything goes live.
- **What doesn't work:** Gitee, GitCode, Xiaohongshu, Zhihu, Bilibili, Jike and the Coze store are closed to us (section 4). Most Chinese builders publish on GitHub and ModelScope, which we already read.

## 1. Sources, checked (2026-12-20)

Checked with the generic user agent (`settings.http.user_agent`), robots.txt first.

| Source | Endpoint | What it gives | robots.txt | Notes |
|---|---|---|---|---|
| App Store charts, China | `GET https://rss.marketingtools.apple.com/api/v2/cn/apps/top-free/100/apps.json` (also `top-paid`) | Rank, app ID, name, developer, release date, App Store URL. 100 rows at most | Allowed (no rules) | Keyless JSON. `genres` is empty and 200 rows fail, so 100 is the ceiling. There is no grossing chart in v2. The old iTunes feed (`itunes.apple.com/cn/rss/…`, which had grossing) is disallowed (`/*/rss/*`) |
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
  - No model call. Having Haiku sort each new app once would cost well under a cent a month, but it's a paid step: Benjamin decides (section 5).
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
2. **Storefronts to compare** (no cost, Benjamin decides): the same chart for `us` (and perhaps `jp`, `kr`), shown as one column per country, so China's pattern (AI drama, health, office agents) reads against another market. One request per storefront per publish.
3. **Juejin:** fetcher, source entry, Rising entry and fixtures. Before it goes live, measure what it adds: one `--record` collect plus counting new items a day, so Benjamin sees the Haiku cost (relevance and translation) per day before saying yes.
4. **linux.do and V2EX nodes** (Benjamin decides, one by one):
   - **linux.do:** allowed for generic clients, but it says AI crawlers aren't welcome. Our agent isn't on its list, but the site is read for an AI-labeled digest.
   - **Both:** noisy (proxy nodes and account sharing on linux.do, subscription chatter on V2EX).
5. **Later, probe only:** the Cyberspace Administration of China's batches of registered generative-AI services (生成式人工智能服务已备案信息). That would be the official list of deployed services, by company and use. robots.txt on `www.cac.gov.cn` allows the announcements; I haven't checked whether the 2026 batches exist or what format their attachments use.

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
| Android stores (Huawei, Xiaomi, 应用宝) | Not probed. China has no single Android chart, and each store would be its own scraper |

## 5. For Benjamin to decide

1. **Apple's terms:** the chart feed is Apple's marketing tool. We show rank, name, developer and a link to the App Store, with no icons. Is that use acceptable to you, or should we ask Apple?
2. **Sorting apps:** hand list only, or Haiku sorting each new app once (under a cent a month; a paid step)?
3. **Storefronts to compare** (step 2).
4. **Juejin:** go live after step 3's cost measurement?
5. **linux.do** and which **V2EX nodes**.
