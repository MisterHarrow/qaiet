"""The builder sources added 2026-12-02: ModelScope, Hugging Face collections and three builder communities."""

from __future__ import annotations

from datetime import timedelta

from quiet_ai.config import load_sources
from quiet_ai.fetchers import huggingface, modelscope
from quiet_ai.pipeline import cluster, momentum
from quiet_ai.store.db import Store
from quiet_ai.store.models import Item, Metrics
from tests.conftest import NOW, make_ctx
from tests.test_api_fetchers import mock_http


def test_modelscope_reads_models_and_studios(settings):
    models = {"success": True, "data": {"models": [
        {"id": "Qwen/Qwen3.8-27B", "display_name": "Qwen3.8-27B", "description": "通义千问 3.8", "downloads": 120000, "likes": 900,
         "tasks": ["text-generation"], "created_at": "2026-11-20T08:00:00Z",
         "tags": ["license:Apache-2.0", "library:transformers", "task:text-generation", "custom_tag:MoE"], "private": False},
        {"id": "someone/private", "private": True}]}}
    studios = {"success": True, "data": {"studios": [
        {"id": "IndexTeam/IndexTTS-2-Demo", "owner": "IndexTeam", "description": "", "likes": 3182, "view_count": 903255,
         "sdk_type": "gradio", "created_at": "2025-09-10T02:28:23.000Z", "tags": [], "private": False}]}}
    ctx = make_ctx(settings, mock_http(settings, {"/models": models, "/studios": studios}))
    m = modelscope.fetch(ctx, "models", "downloads", 100)
    assert [i.id for i in m] == ["ms:model:qwen/qwen3.8-27b"]
    assert m[0].kind == "model" and m[0].url == "https://www.modelscope.cn/models/Qwen/Qwen3.8-27B"
    assert m[0].summary == "通义千问 3.8" and m[0].metrics.downloads == 120000
    assert m[0].extra["tags"] == ["text-generation", "MoE"] and m[0].extra["pipeline_tag"] == "text-generation"
    s = modelscope.fetch(ctx, "studios", "likes", 50)
    assert s[0].kind == "space" and s[0].summary == "gradio studio" and s[0].metrics.likes == 3182


def test_hf_collections_link_their_entries_and_skip_reading_lists(settings):
    body = [
        {"slug": "ai-sage/gigachat-4-6b056cc6a74e5568cd3a44bf", "title": "GigaChat 4", "description": "A family of MoE models.",
         "upvotes": 37, "owner": {"name": "ai-sage"}, "items": [
             {"type": "model", "id": "ai-sage/GigaChat4-708B-A41B"}, {"type": "model", "id": "ai-sage/GigaChat4-708B-A41B-GGUF"},
             {"type": "dataset", "id": "ai-sage/gigachat-evals"}]},
        {"slug": "someone/genius-papers-69752b9899db6f06e533563a", "title": "Papers", "upvotes": 121, "owner": {"name": "someone"},
         "items": [{"type": "paper", "id": "2605.06548"}]},
    ]
    ctx = make_ctx(settings, mock_http(settings, {"/api/collections": body}))
    items = huggingface.fetch_collections(ctx)
    assert len(items) == 1
    c = items[0]
    assert c.kind == "model" and c.title == "GigaChat 4 (ai-sage collection)" and c.metrics.likes == 37
    assert c.summary == "A family of MoE models. A collection of 2 models, 1 dataset."
    assert c.published_at.year == 2026  # from the id at the end of the slug
    assert "https://huggingface.co/ai-sage/GigaChat4-708B-A41B" in c.extra["links"]
    # It joins its models' story by link; two collections of one owner don't share a key.
    assert "huggingface.co/ai-sage/gigachat4-708b-a41b" in cluster.link_keys(c.kind, c.url, c.extra)
    assert cluster.norm_key("https://huggingface.co/collections/ai-sage/a-1") != cluster.norm_key("https://huggingface.co/collections/ai-sage/b-2")


def test_builder_communities_are_posts_in_their_own_language():
    feeds = {f.id: f for f in load_sources().feeds}
    assert {feeds[k].kind for k in ("v2ex_create", "geeknews", "zenn_ai")} == {"social"}
    assert (feeds["v2ex_create"].language, feeds["geeknews"].language, feeds["zenn_ai"].language) == ("zh", "ko", "ja")
    assert feeds["zenn_ai"].ai_focused and not feeds["v2ex_create"].ai_focused and not feeds["geeknews"].ai_focused


def test_rising_ranks_sources_without_trending_score_by_growth(settings):
    st = Store(":memory:")
    hf = Item(id="hf:model:a/b", source="hf_models", kind="model", url="https://huggingface.co/a/b", title="a/b",
              metrics=Metrics(trending_score=40, likes=10), fetched_at=NOW)
    def ms(n, downloads, at):
        return Item(id=f"ms:model:x/m{n}", source="modelscope_models", kind="model", url=f"https://www.modelscope.cn/models/x/m{n}",
                    title=f"x/m{n}", metrics=Metrics(downloads=downloads), fetched_at=at)
    hf_now = hf.model_copy(update={"metrics": Metrics(trending_score=40, likes=70)})
    st.upsert_items([hf, ms(1, 1000, NOW - timedelta(hours=24)), ms(2, 5000, NOW - timedelta(hours=24))], NOW - timedelta(hours=24))
    st.upsert_items([hf_now, ms(1, 1500, NOW), ms(2, 5100, NOW)], NOW)
    with st.conn:
        st.conn.execute("UPDATE items SET relevant = 1")
    out = momentum.rising(st, settings, NOW)
    models = [(r.item_id, r.signal) for r in out if r.kind == "model"]
    assert models[0] == ("hf:model:a/b", "+60 likes/day (70 total)")  # HF's list keeps its own quota, by likes gained
    assert ("ms:model:x/m1", "+500 downloads/day on ModelScope") in models  # growth, not size, ranks ModelScope
    assert [m for m, _ in models].index("ms:model:x/m1") < [m for m, _ in models].index("ms:model:x/m2")


def test_rising_ranks_hugging_face_by_likes_gained_in_each_period(settings):
    """Likes (papers: upvotes) per day over the period, not HF's current trending score (2026-12-15): a model that
    gained most this week leads the week, one that gained most today leads the day."""
    st = Store(":memory:")
    def hf(name, likes, at, trending=100, kind="model", source="hf_models"):
        return Item(id=f"hf:{kind}:{name}", source=source, kind=kind, url=f"https://huggingface.co/{name}", title=name,
                    metrics=Metrics(trending_score=trending, likes=likes), fetched_at=at)
    snaps = {  # hours ago: (steady likes, burst likes, paper upvotes)
        168: (0, 0, 0), 24: (700, 10, 5), 0: (800, 310, 25)}
    for h, (steady, burst, paper) in snaps.items():
        at = NOW - timedelta(hours=h)
        st.upsert_items([hf("o/steady", steady, at, trending=999), hf("o/burst", burst, at, trending=1),
                         hf("p1", paper, at, kind="paper", source="hf_papers")], at)
    with st.conn:
        st.conn.execute("UPDATE items SET relevant = 1")
    day = {r.item_id: r.signal for r in momentum.rising(st, settings, NOW, 24) if r.kind == "model"}
    week = [r.item_id for r in momentum.rising(st, settings, NOW, 168) if r.kind == "model"]
    assert list(day) == ["hf:model:o/burst", "hf:model:o/steady"]  # trending score no longer decides
    assert day["hf:model:o/burst"] == "+300 likes/day (310 total)"
    assert week == ["hf:model:o/steady", "hf:model:o/burst"]  # 800 in a week beats 310
    (paper,) = [r for r in momentum.rising(st, settings, NOW, 24) if r.kind == "paper"]
    assert paper.signal == "+20 upvotes/day (25 total)"
    assert momentum.per_day(3.46) == "3.5" and momentum.per_day(1.0) == "1" and momentum.per_day(0.04) == "0.04"
