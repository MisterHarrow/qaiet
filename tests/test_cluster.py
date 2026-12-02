from __future__ import annotations

from datetime import timedelta

from quiet_ai.config import ClusterSettings, SourcesConfig
from quiet_ai.pipeline import cluster, embed, stories
from quiet_ai.pipeline.cluster import norm_key
from quiet_ai.store.db import Store, iso
from quiet_ai.store.models import Item, Metrics
from tests.conftest import NOW

EMB = embed.HashEmbedder()
CFG = ClusterSettings(join_threshold=0.5, strict_join_threshold=0.9, merge_threshold=0.9)


def add(store, items, now=NOW):
    for it in items:
        it.published_at = it.published_at or now
    store.upsert_items(items, now)
    with store.conn:
        store.conn.execute("UPDATE items SET relevant = 1, relevance_by = 'test' WHERE relevant IS NULL")
    embed.embed_pending(store, EMB, iso(now - timedelta(days=3)), 300, now)


def news(i, title, source="nyt", url=None, **kw):
    return Item(id=f"n{i}", source=source, kind="news", url=url or f"https://news.example/{i}", title=title, fetched_at=NOW, **kw)


def story_of(store, item_id):
    return store.conn.execute("SELECT story_id FROM items WHERE id = ?", (item_id,)).fetchone()[0]


def test_norm_key():
    assert norm_key("https://github.com/Org/Repo/tree/main/x") == "github.com/org/repo"
    assert norm_key("https://github.com/") is None
    assert norm_key("https://huggingface.co/papers/2611.01234") == "arxiv:2611.01234"
    assert norm_key("https://arxiv.org/abs/2611.01234v2") == "arxiv:2611.01234"
    assert norm_key("https://huggingface.co/Org/Model-7B") == "huggingface.co/org/model-7b"
    assert norm_key("https://www.ft.com/content/abc?utm_source=x") == "ft.com/content/abc"
    assert norm_key("https://example.com/") is None


def test_non_latin_headlines_wait_for_their_english_title():
    """Untranslated Japanese or Arabic headlines aren't embedded (so not clustered); once translated, the English title
    is embedded alone, without the untranslated summary."""
    st = Store(":memory:")
    add(st, [news(1, "エヌビディア、フアン氏をCEOに復帰", lang="ja", summary="長い日本語の要約"),
             news(2, "Nvidia brings back Huang", lang="en"), news(3, "Nvidia ger Huang jobbet igen", lang="sv")])
    embedded = {r[0] for r in st.conn.execute("SELECT item_id FROM embeddings")}
    assert embedded == {"n2", "n3"}  # Swedish is Latin script: close enough untranslated
    with st.conn:
        st.conn.execute("UPDATE items SET title_en = 'Nvidia returns Huang as CEO' WHERE id = 'n1'")
    assert embed.embed_pending(st, EMB, iso(NOW - timedelta(days=3)), 300, NOW) == 1
    assert embed.item_text("エヌビディア", "Nvidia returns Huang", "日本語の要約", 300, "ja") == "Nvidia returns Huang"
    assert embed.item_text("Nvidia ger", "Nvidia gives", "Svensk text", 300, "sv") == "Nvidia gives. Svensk text"


def test_similar_headlines_form_one_story_with_stable_id():
    st = Store(":memory:")
    add(st, [news(1, "Nvidia board reinstates Jensen Huang as chief executive"),
             news(2, "Nvidia board reinstates Jensen Huang as chief executive officer", source="ft"),
             news(3, "Local bakery wins national bread award", source="bbc")])
    cluster.run(st, EMB.name, CFG, NOW)
    s1 = story_of(st, "n1")
    assert s1 == cluster.story_id_for("n1") and story_of(st, "n2") == s1 and story_of(st, "n3") != s1

    # A later run adds a new item to the same story; existing assignments don't move.
    later = NOW + timedelta(hours=2)
    add(st, [news(4, "Nvidia board reinstates Jensen Huang as chief executive, shares jump", source="wsj")], now=later)
    stats = cluster.run(st, EMB.name, CFG, later)
    assert stats.placed == 1 and story_of(st, "n4") == s1 and story_of(st, "n1") == s1
    assert st.conn.execute("SELECT item_count FROM stories WHERE id = ?", (s1,)).fetchone()[0] == 3


def test_links_join_across_kinds():
    st = Store(":memory:")
    add(st, [news(1, "Lab releases open model", url="https://ex.com/story")])
    hn = Item(id="hn:1", source="hackernews", kind="hn", url="https://ex.com/story", title="Totally different words here",
              extra={"hn_url": "https://news.ycombinator.com/item?id=1"}, fetched_at=NOW)
    post = Item(id="bsky:1", source="bluesky", kind="social", url="https://bsky.app/profile/a/post/1", title="look",
                extra={"links": ["https://github.com/org/model"]}, fetched_at=NOW)
    repo = Item(id="github:org/model", source="github", kind="repo", url="https://github.com/org/model", title="org/model",
                metrics=Metrics(stars=10), fetched_at=NOW)
    add(st, [hn, post, repo], now=NOW + timedelta(minutes=5))
    stats = cluster.run(st, EMB.name, CFG, NOW + timedelta(minutes=5))
    assert story_of(st, "hn:1") == story_of(st, "n1")
    assert story_of(st, "bsky:1") == story_of(st, "github:org/model")
    assert stats.by_link >= 2


def test_strict_kinds_need_high_similarity():
    st = Store(":memory:")
    add(st, [news(1, "Agent framework for building AI agents released")])
    repo = Item(id="github:a/b", source="github", kind="repo", url="https://github.com/a/b", title="a/b",
                summary="framework for building AI agents", fetched_at=NOW)
    add(st, [repo])
    cluster.run(st, EMB.name, CFG, NOW)
    assert story_of(st, "github:a/b") != story_of(st, "n1")


def test_active_view_counts_outlets():
    st = Store(":memory:")
    add(st, [news(1, "Nvidia board reinstates Jensen Huang as chief executive"),
             news(2, "Nvidia board reinstates Jensen Huang as chief executive officer", source="ft")])
    cluster.run(st, EMB.name, CFG, NOW)
    views = stories.active(st, SourcesConfig(feeds=[]), NOW, 72)
    assert len(views) == 1 and views[0].outlets == ["ft", "nyt"] and views[0].items == 2


def test_merge_needs_members_close_not_just_averages():
    """Two stories whose averages look alike but whose items don't (as on 2026-12-01, when a theme of AI-risk
    warnings merged into a market sell-off story) stay apart; tight stories still merge."""
    import numpy as np
    from collections import Counter

    def story(sid, first, members, at="2026-11-25T00:00:00+00:00"):
        vecs = [v / np.linalg.norm(v) for v in members]
        return cluster._Story(sid, np.mean(vecs, axis=0), len(vecs), first, at, at, Counter({"nvidia": 1}), loose=True, vecs=vecs)

    basis = np.eye(64)
    loose = lambda offset, w: [w * basis[0] + np.sqrt(1 - w * w) * basis[offset + i] for i in range(10)]
    cfg = ClusterSettings()
    # Members 0.36 to each other across stories, but the two averages are 0.85 alike.
    apart = {"a": story("a", "2026-11-21T10:00:00+00:00", loose(1, 0.6)), "b": story("b", "2026-11-21T10:30:00+00:00", loose(20, 0.6))}
    assert float(apart["a"].unit @ apart["b"].unit) >= cfg.merge_threshold
    assert cluster._merge(apart, cfg) == [] and set(apart) == {"a", "b"}
    assert cluster._merge(apart, ClusterSettings(merge_min_median=0)) == [("b", "a")]  # the old rule merged them
    close = {"a": story("a", "2026-11-21T10:00:00+00:00", loose(1, 0.95)), "b": story("b", "2026-11-21T10:30:00+00:00", loose(20, 0.95))}
    assert cluster._merge(close, cfg) == [("b", "a")] and len(close["a"].vecs) == 20
    # Too few vectors in the window to judge: merge as before.
    small = {"a": story("a", "2026-11-21T10:00:00+00:00", loose(1, 0.6)[:2]), "b": story("b", "2026-11-21T10:30:00+00:00", loose(20, 0.6))}
    small["a"].mean = small["b"].mean.copy()
    assert cluster._merge(small, cfg) == [("b", "a")]


def test_big_story_needs_neighbours_not_just_its_average():
    """A big story's average is generic: an item can be close to it while close to none of its members.
    Then it may not join; small stories, and big ones with too few vectors in the window, still judge by the average."""
    import numpy as np
    from collections import Counter

    basis = np.eye(64)
    members = [0.6 * basis[0] + 0.8 * basis[1 + i] for i in range(40)]  # a theme: each member about its own thing
    big = cluster._Story("a", np.mean(members, axis=0), 40, "x", "x", "x", Counter(), vecs=members)
    cfg = ClusterSettings()
    generic = basis[0]                                   # 0.6 to every member, about 0.99 to the average
    assert float(big.unit @ generic) > cfg.confident_threshold
    assert not cluster.has_neighbours(big, generic, 0.0, cfg)
    on_topic = 0.6 * basis[0] + 0.8 * (basis[1] + basis[2] + basis[3]) / np.sqrt(3)  # close to three members
    on_topic /= np.linalg.norm(on_topic)
    assert cluster.has_neighbours(big, on_topic, 0.0, cfg)
    assert cluster.has_neighbours(big, generic, 0.1, cfg)  # a shared name counts, as in the join
    big.count = 29
    assert cluster.has_neighbours(big, generic, 0.0, cfg)  # below big_story_size: the average decides
    big.count, big.vecs = 40, members[:2]
    assert cluster.has_neighbours(big, generic, 0.0, cfg)  # too few vectors to judge
    assert cluster.has_neighbours(cluster._Story("a", big.mean, 40, "x", "x", "x", vecs=members), generic, 0.0,
                                  ClusterSettings(big_story_size=0))


def test_small_stories_merge_at_a_lower_median():
    """Two small stories about one event (median ~0.52 between their items) merge; the same pair blocks once
    either story is big, where a low median means a theme taking in a story."""
    import numpy as np
    from collections import Counter

    basis = np.eye(64)
    w = np.sqrt(0.52)  # members of the two stories meet at 0.52
    def story(sid, first, offset, count):
        vecs = [w * basis[0] + np.sqrt(1 - w * w) * basis[offset + i] for i in range(10)]
        return cluster._Story(sid, np.mean(vecs, axis=0), count, first, first, first, Counter({"house": 1}), loose=True, vecs=vecs)

    cfg = ClusterSettings()
    pair = lambda na, nb: {"a": story("a", "2026-12-01T10:00:00+00:00", 1, na), "b": story("b", "2026-12-01T11:00:00+00:00", 20, nb)}
    assert cluster._merge(pair(9, 11), cfg) == [("b", "a")]
    assert cluster._merge(pair(9, 40), cfg) == []
    assert cluster._merge(pair(9, 11), ClusterSettings(merge_min_median_small=0)) == []
    assert cluster._merge(pair(9, 11), ClusterSettings(big_story_size=0)) == []
