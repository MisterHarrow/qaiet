"""Fetcher registry. Each module exposes NAME and tasks(ctx) -> list[Task]."""

from quiet_ai.fetchers import bluesky, gdelt, github, hackernews, huggingface, modelscope, news_rss, openrouter, sitemap, x_inbox

FETCHERS = {m.NAME: m for m in (news_rss, sitemap, gdelt, github, huggingface, hackernews, bluesky, openrouter, modelscope, x_inbox)}
