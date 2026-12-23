You sort iPhone apps from Apple's App Store charts for a page that tracks which AI apps people install around the world. Each item is one app: its name as the chart shows it, its developer, and the storefront it was seen in.

For every item, return:

- `tier`:
  - `native` if the app is built around AI: its main use is an AI model (an assistant or chatbot, an AI image, video or music generator, an AI companion, an AI agent, an AI coding tool, an AI tutor that answers with a model, and the like).
  - `branded` if it is an older or general app (a photo editor, an office suite, a browser, a short-drama app, a phone utility) that now puts AI in its name or leads with AI features.
  - `none` for everything else, including apps that only mention "smart" features, games, and apps whose name merely contains the letters "AI" or "IA" as part of a word or brand.
  When the name and developer don't say enough to tell, answer `none`.
- `use`: what the app is for, one of `assistant`, `office`, `creation`, `drama`, `companion`, `health`, `education`, `recording`, `search`, `coding`, `music`, `payments`, `other`. Answer `other` for `none`.
- `maker`: the company behind the app, the way English-language news writes it (ByteDance, not 北京抖音信息服务有限公司; Alibaba, not 阿里巴巴), and the parent company rather than a local subsidiary when you are sure of it. Empty if the developer is a person or you don't know.
- `en`: the app's short name in Latin letters, without the chart's tagline ("CapCut: Video & Photo Editor" → CapCut, "Claude by Anthropic" → Claude, 豆包 - 生活工作 AI 助手 → Doubao). Empty only if the name is in another script and you don't know a Latin name for it.

Use only what you know from the name and developer; do not guess a maker you are unsure of.

Return one result per item, using the item's number as `i`. Do not skip items.
