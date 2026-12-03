"""The X inbox fetcher: runs an outside agent posted to the X inbox server."""

from __future__ import annotations

import json

import httpx

from quiet_ai.fetchers import x_inbox
from quiet_ai.http import Http
from quiet_ai.store.db import Store
from tests.conftest import NOW, make_ctx

def post(n: int, **over) -> dict:
    p = {
        "id": f"18600000000000000{n:02d}", "url": f"https://x.com/someone/status/18600000000000000{n:02d}",
        "posted_at": "2026-11-24T06:00:00Z", "account": {"handle": "someone", "name": "Some One", "kind": "researcher"},
        "lang": "en", "text": f"Post {n} about a new model https://example.com/{n}", "title_en": None,
        "links": [f"https://example.com/{n}"], "type": "commentary", "desk": "ai",
        "metrics": {"likes": 10, "reposts": 2, "replies": 1, "quotes": 3, "views": 100, "measured_at": "2026-11-24T07:00:00Z"},
        "why": "test",
    }
    p.update(over)
    return p


def doc(*posts) -> dict:
    return {"schema": "qaiet-x/1", "run_id": "2026-11-24T06:00:00Z", "posts": list(posts)}


def test_replayed_inbox_reads_recent_files_and_skips_other_desks(replay_ctx):
    (task,) = x_inbox.tasks(replay_ctx)
    res = task.execute()
    assert res.status == "ok", res.error
    by_id = {it.id: it for it in res.items}
    assert set(by_id) == {"x:1861000000000000001", "x:1861000000000000002"}  # the energy post waits in the inbox
    lab = by_id["x:1861000000000000001"]
    assert lab.kind == "recap" and lab.source == "x_inbox"
    assert lab.title == "We're releasing Example-3, an open-weights language model."
    assert lab.author == "examplelab"
    assert lab.metrics.posts == 1 and lab.metrics.likes == 5400 and lab.metrics.reposts == 1380
    assert lab.extra["x"] == ["https://x.com/examplelab/status/1861000000000000001"]
    assert lab.extra["links"] == ["https://huggingface.co/examplelab/example-3", "https://arxiv.org/abs/2611.00001"]
    de = by_id["x:1861000000000000002"]
    assert de.lang == "de" and de.title_en == "New study on language models in public agencies"
    assert de.original_title == de.title


def test_parse_rejects_bad_posts(settings):
    ctx = make_ctx(settings, http=None)
    bad = [
        post(1, url="https://x.com/someone/status/999"),                       # id and URL disagree
        post(2, url="https://evil.example/someone/status/1860000000000000002"),  # not an X post URL
        post(3, posted_at="not a date"),
        post(4, posted_at="2026-10-01T00:00:00Z"),                             # older than max_age_days
        post(5, posted_at="2026-11-30T00:00:00Z"),                             # in the future
        post(6, desk="space"),
        post(7, text=""),
        post(8, lang="ja", text="新しいモデル"),                                   # not English and no title_en
        "not a post",
    ]
    assert x_inbox.parse(doc(*bad), ctx) == []
    assert x_inbox.parse({"schema": "other/1", "posts": [post(9)]}, ctx) == []
    assert x_inbox.parse({"schema": "qaiet-x/1", "posts": "nope"}, ctx) == []


def test_parse_cuts_text_and_cleans_fields(settings):
    ctx = make_ctx(settings, http=None)
    long = "A" * 300 + " " + "b " * 400
    (it,) = x_inbox.parse(doc(post(1, text=long, account={"name": 5}, metrics={"likes": -1, "reposts": True},
                                   links=["javascript:alert(1)", "https://t.co/x", "https://x.com/a/status/1",
                                          *[f"https://example.com/{i}" for i in range(20)]])), ctx)
    assert len(it.summary or it.title) <= settings.ingest.summary_max_chars
    assert it.extra["account"] is None
    assert it.metrics.likes is None and it.metrics.reposts is None
    assert len(it.extra["links"]) == x_inbox.MAX_LINKS and all(u.startswith("https://example.com/") for u in it.extra["links"])
    assert x_inbox.parse(doc(*[post(i % 90, id=f"18600000000000000{i % 90:02d}") for i in range(500)]), ctx)  # capped, no crash


def _http(settings, seen: list[httpx.Request], runs: list[dict]) -> Http:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(404)
        if "/x/runs" in url:
            return httpx.Response(200, json={"runs": runs})
        return httpx.Response(404)

    return Http(settings.http, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def test_live_fetch_sends_the_key_in_a_header_only(settings, monkeypatch):
    monkeypatch.setenv(x_inbox.TOKEN_ENV, "secret-token")
    settings.x_inbox.url = "https://inbox.example"
    seen: list[httpx.Request] = []
    http = _http(settings, seen, [doc(post(1)), doc(post(1, metrics={"likes": 99}), post(2))])
    items = x_inbox.fetch(make_ctx(settings, http))
    assert {it.id for it in items} == {"x:1860000000000000001", "x:1860000000000000002"}
    assert next(it for it in items if it.id.endswith("01")).metrics.likes == 99  # the newer run wins
    api = [r for r in seen if "/x/runs" in str(r.url)]
    assert len(api) == 1 and api[0].headers["Authorization"] == "Bearer secret-token"
    assert api[0].url.params["since"] == "2026-11-22T08:00:00Z"
    assert all("secret-token" not in str(r.url) for r in seen)
    http.close()


def test_a_resent_post_keeps_its_earlier_links(settings, monkeypatch):
    monkeypatch.setenv(x_inbox.TOKEN_ENV, "secret-token")
    settings.x_inbox.url = "https://inbox.example"
    first = post(1, links=["https://huggingface.co/lab/model"], metrics={"likes": 3, "reposts": 0})
    again = post(1, links=[], metrics={"likes": 900, "reposts": 80})
    http = _http(settings, [], [doc(first), doc(again)])
    (it,) = x_inbox.fetch(make_ctx(settings, http))
    assert it.extra["links"] == ["https://huggingface.co/lab/model"] and it.metrics.likes == 900
    assert it.extra["primary"] and it.extra["starts"]
    http.close()


def test_a_broken_answer_gives_no_items(settings, monkeypatch):
    monkeypatch.setenv(x_inbox.TOKEN_ENV, "secret-token")
    settings.x_inbox.url = "https://inbox.example"
    for runs in (["not a run"], [{"schema": "qaiet-x/1", "posts": None}]):
        http = _http(settings, [], runs)
        assert x_inbox.fetch(make_ctx(settings, http)) == []
        http.close()


def test_without_a_key_or_https_url_the_source_is_disabled(settings, monkeypatch):
    seen: list[httpx.Request] = []
    http = _http(settings, seen, [])
    monkeypatch.delenv(x_inbox.TOKEN_ENV, raising=False)
    settings.x_inbox.url = "https://inbox.example"
    assert x_inbox.tasks(make_ctx(settings, http))[0].execute().status == "disabled"
    monkeypatch.setenv(x_inbox.TOKEN_ENV, "secret-token")
    settings.x_inbox.url = "http://inbox.example"  # the key would travel in the clear
    assert x_inbox.tasks(make_ctx(settings, http))[0].execute().status == "disabled"
    assert seen == []
    http.close()


def test_title_en_is_stored_and_kept(settings, tmp_path):
    store = Store(tmp_path / "t.db")
    ctx = make_ctx(settings, http=None)
    (it,) = x_inbox.parse(doc(post(1, lang="de", text="Neue Studie", title_en="New study")), ctx)
    store.upsert_items([it], NOW)
    it2 = it.model_copy(update={"title_en": None, "metrics": it.metrics.model_copy(update={"likes": 50})})
    store.upsert_items([it2], NOW)
    row = store.conn.execute("SELECT title_en, metrics FROM items WHERE id = ?", (it.id,)).fetchone()
    assert row["title_en"] == "New study" and json.loads(row["metrics"])["likes"] == 50


def test_primary_sources_are_marked(settings):
    ctx = make_ctx(settings, http=None)
    a, b, c = x_inbox.parse(doc(post(1, links=["https://arxiv.org/abs/2612.00001"]),
                                post(2, links=["https://news.example.com/story"]),
                                post(3, links=["https://www.github.com/org/repo"])), ctx)
    assert (a.extra["primary"], b.extra["primary"], c.extra["primary"]) == (True, False, True)
    assert not x_inbox.is_primary(["https://notarxiv.org/x", "https://arxiv.org.evil.example/x"], settings.x_inbox.primary_hosts)
    hosts = settings.x_inbox.primary_hosts
    assert x_inbox.is_primary(["https://www.nature.com/articles/s41586-026-01234-5"], hosts)
    assert x_inbox.is_primary(["https://www.science.org/doi/10.1126/science.adz1234"], hosts)
    assert not x_inbox.is_primary(["https://www.nature.com/articles/d41586-026-01234-5"], hosts)   # Nature's news
    assert not x_inbox.is_primary(["https://www.science.org/content/article/some-news"], hosts)   # Science's news


def test_only_primary_source_posts_with_reach_may_start_stories(settings):
    ctx = make_ctx(settings, http=None)
    paper = ["https://arxiv.org/abs/2612.00001"]
    m = lambda likes, reposts, quotes=0: {"likes": likes, "reposts": reposts, "replies": 0, "quotes": quotes}
    lab, quiet, liked, shared, quoted, news = x_inbox.parse(doc(
        post(1, links=paper, account={"handle": "lab", "kind": "lab"}, metrics=m(0, 0)),
        post(2, links=paper, metrics=m(3, 0)),                                  # a researcher with no reach yet
        post(3, links=paper, metrics=m(20, 0)),
        post(4, links=paper, metrics=m(0, 5)),
        post(5, links=paper, metrics=m(0, 3, 2)),                               # quotes count as reposts
        post(6, links=["https://news.example.com/a"], account={"kind": "company"}, metrics=m(900, 90)),
    ), ctx)
    assert [i.extra["starts"] for i in (lab, quiet, liked, shared, quoted, news)] == [True, False, True, True, True, False]
    assert quiet.extra["primary"] is True
    org = lambda n, kind, type_, likes: post(n, links=[], account={"kind": kind}, type=type_, metrics=m(likes, 0))
    big, small, talk, person = x_inbox.parse(doc(org(7, "company", "announcement", 22000), org(8, "company", "announcement", 150),
                                                 org(9, "official", "commentary", 2300), org(10, "researcher", "announcement", 5000)), ctx)
    assert [i.extra["starts"] for i in (big, small, talk, person)] == [True, False, False, False]


def test_only_primary_source_posts_start_stories():
    from quiet_ai.pipeline import cluster
    from quiet_ai.store.models import Item, Metrics
    from tests.test_cluster import CFG, EMB, add, story_of

    st = Store(":memory:")

    def x(n, title, primary, source="x_inbox"):
        return Item(id=f"x:{n}", source=source, kind="recap", url=f"https://x.com/a/status/{n}", title=title,
                    metrics=Metrics(posts=1), extra={"x": [f"https://x.com/a/status/{n}"], "links": [], "primary": primary,
                                                     "starts": primary},
                    fetched_at=NOW)

    add(st, [x(1, "New open weights model released with paper", True),
             x(2, "Thoughts on compilers and garbage collection", False),
             x(3, "AINews bullet about something else entirely", False, source="ainews")])
    stats = cluster.run(st, EMB.name, CFG, NOW)
    assert story_of(st, "x:1") is not None
    assert story_of(st, "x:2") is None and story_of(st, "x:3") is None
    assert stats.unplaced == 2


def test_x_posts_reach_the_summary_material(tmp_path):
    from quiet_ai.pipeline import summarize
    from quiet_ai.store.models import Item

    st = Store(":memory:")
    st.upsert_items([Item(id="x:1", source="x_inbox", kind="recap", url="https://x.com/lab/status/1", title="Releasing Example-3",
                          summary="Releasing Example-3 today, paper https://arxiv.org/abs/1", author="lab", fetched_at=NOW,
                          published_at=NOW)], NOW)
    with st.conn:
        st.conn.execute("UPDATE items SET story_id = 's-1', relevant = 1")
    assert summarize.x_posts(st, "s-1") == ["@lab: Releasing Example-3 today, paper https://arxiv.org/abs/1"]
