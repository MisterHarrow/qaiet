"""X posts collected for us by an outside agent (a Grok bot), read from the X inbox server.

We never fetch x.com ourselves. The agent posts one JSON document per run (`qaiet-x/1`, its prompt is
docs/x-agent-prompt.md) to the inbox server (deploy/x-inbox/server.py), which checks and keeps it. This fetcher asks
the server for the runs of the last `days` days (one request) and turns each accepted post into a `recap` item:
like an AINews X bullet it joins a story by link or similarity, counts toward the `social` signal and is never
labeled by a model. Unlike one, a post that links a primary source (`x_inbox.primary_hosts`: a paper, repository,
model card, filing; `extra.primary`) may also start a story if it has some reach (`extra.starts`: an organisation's
account, or `start_min_likes` / `start_min_reposts`), so news that breaks on X can surface before the press. A post
below the floor still joins stories, and starts one in a later run once its metrics pass it. An organisation's own
announcement (`org_start_kinds`, `org_start_types`) may start a story without a primary-source link once it is widely
shared (`org_start_min_likes` / `org_start_min_reposts`): a lab's own post is itself the primary source.

The agent's output is untrusted: every post is checked again here (post URL shape, ID, date, desk, text length)
and the text is cut to the usual 500 characters. Posts not in English need the agent's `title_en`, so no
translation call is made for them. The read key (X_INBOX_TOKEN) goes in a header only; without it, or without
`x_inbox.url`, the source reports `disabled`.
"""

from __future__ import annotations

import os
import re
from datetime import timedelta
from urllib.parse import urlsplit

from quiet_ai.fetchers.base import Context, Task
from quiet_ai.store.models import Item, Metrics
from quiet_ai.text import canonical_url, clean_text, first_line, parse_iso

NAME = "x_inbox"
SOURCE = "x_inbox"
SCHEMA = "qaiet-x/1"
TOKEN_ENV = "X_INBOX_TOKEN"

_POST_URL = re.compile(r"^https://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/(\d{1,25})/?$")
_NOT_LINKS = ("x.com", "twitter.com", "t.co", "pic.twitter.com")
MAX_LINKS = 10


def tasks(ctx: Context) -> list[Task]:
    if not ctx.settings.x_inbox.enabled:
        return []
    return [Task(SOURCE, NAME, lambda: fetch(ctx))]


def fetch(ctx: Context) -> list[Item] | tuple[list[Item], str]:
    cfg = ctx.settings.x_inbox
    token = os.environ.get(TOKEN_ENV)
    if ctx.http.mode != "replay" and not (token and cfg.url.startswith("https://")):
        return [], "disabled"  # no server (or not HTTPS) or no key yet: nothing to read
    since = (ctx.now - timedelta(days=cfg.days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = ctx.http.get(f"{cfg.url.rstrip('/')}/x/runs", key="x_inbox:runs", params={"since": since},
                     headers={"Authorization": f"Bearer {token}", "Accept": "application/json"} if token else {})
    body = r.json()
    runs = body.get("runs") if isinstance(body, dict) else None
    items: dict[str, Item] = {}
    for doc in runs if isinstance(runs, list) else []:
        for it in parse(doc, ctx):
            items[it.id] = _merge(items.get(it.id), it, cfg)  # runs come oldest first, so the newest metrics win
    return list(items.values())


def _merge(old: Item | None, new: Item, cfg) -> Item:
    """A post sent again: the newer copy wins, but links (and title_en) an earlier copy had are kept, since a
    re-send may come without them (2026-12-03: MiniMax's re-sent release post had lost its links)."""
    if old is None:
        return new
    links = list(dict.fromkeys(old.extra["links"] + new.extra["links"]))[:MAX_LINKS]
    primary = is_primary(links, cfg.primary_hosts)
    extra = {**new.extra, "links": links, "primary": primary,
             "starts": can_start(primary, new.extra.get("account_kind"), new.extra.get("type"), new.metrics.likes,
                                 new.metrics.reposts, cfg)}
    return new.model_copy(update={"extra": extra, "title_en": new.title_en or old.title_en})


def _s(value, max_chars: int) -> str | None:
    """Cleaned text, or None for anything that isn't a string."""
    return clean_text(value, max_chars) if isinstance(value, str) else None


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _links(values) -> list[str]:
    out: list[str] = []
    for u in values if isinstance(values, list) else []:
        if not isinstance(u, str) or not u.startswith(("http://", "https://")):
            continue
        host = urlsplit(u).netloc.lower().removeprefix("www.")
        if any(host == h or host.endswith("." + h) for h in _NOT_LINKS):
            continue
        c = canonical_url(u)
        if c not in out:
            out.append(c)
    return out[:MAX_LINKS]


def is_primary(links: list[str], hosts: list[str]) -> bool:
    """Whether a post links a primary source (paper, repository, model card, filing): such a post may start a story.
    An entry is a host (its subdomains count too) or a host and path prefix ("nature.com/articles/s"), for journals
    whose site also carries news."""
    for u in links:
        parts = urlsplit(u)
        host = parts.netloc.lower().removeprefix("www.")
        for entry in hosts:
            h, slash, prefix = entry.lower().partition("/")
            if (host == h or host.endswith("." + h)) and (not slash or parts.path.startswith("/" + prefix)):
                return True
    return False


def can_start(primary: bool, kind: str | None, type_: str | None, likes: int | None, reposts: int | None, cfg) -> bool:
    """Whether a post may start a story. Either it links a primary source and has some reach (an organisation's
    account passes without a count, anyone else needs the likes or reposts), or it is an organisation's own
    announcement that is widely shared, links or not. Account kind and post type are the agent's word."""
    likes, reposts = likes or 0, reposts or 0
    if primary and (kind in cfg.start_kinds or likes >= cfg.start_min_likes or reposts >= cfg.start_min_reposts):
        return True
    return (kind in cfg.org_start_kinds and type_ in cfg.org_start_types
            and (likes >= cfg.org_start_min_likes or reposts >= cfg.org_start_min_reposts))


def parse(doc: dict, ctx: Context) -> list[Item]:
    """The accepted posts of one `qaiet-x/1` document as recap items."""
    cfg, ing = ctx.settings.x_inbox, ctx.settings.ingest
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or not isinstance(doc.get("posts"), list):
        return []
    oldest = ctx.now - timedelta(days=ing.max_age_days)
    items = []
    for p in doc["posts"][: cfg.max_posts]:
        if not isinstance(p, dict):
            continue
        m = _POST_URL.match(str(p.get("url") or ""))
        if not m or str(p.get("id")) != m.group(2):
            continue
        handle, post_id = m.group(1), m.group(2)
        posted = parse_iso(p.get("posted_at")) if isinstance(p.get("posted_at"), str) else None
        if posted is None or posted < oldest or posted > ctx.now + timedelta(hours=1):
            continue
        desk = p.get("desk") if isinstance(p.get("desk"), str) else None
        if desk not in cfg.desks:
            continue
        raw = p.get("text") if isinstance(p.get("text"), str) else ""
        text = clean_text(raw, ing.summary_max_chars)
        if not text:
            continue
        lang = p.get("lang") if isinstance(p.get("lang"), str) and re.fullmatch(r"[a-z]{2,3}", p["lang"]) else None
        title_en = _s(p.get("title_en"), 200)
        if lang and lang != "en" and not title_en:
            continue  # we'd need a model call to translate it; the agent is asked for title_en
        title = first_line(raw) or text
        account = p.get("account") if isinstance(p.get("account"), dict) else {}
        met = p.get("metrics") if isinstance(p.get("metrics"), dict) else {}
        url = f"https://x.com/{handle}/status/{post_id}"
        links = _links(p.get("links"))
        reposts = [c for c in (_count(met.get("reposts")), _count(met.get("quotes"))) if c is not None]
        likes, shared = _count(met.get("likes")), (sum(reposts) if reposts else None)
        kind, ptype = _s(account.get("kind"), 20), _s(p.get("type"), 20)
        primary = is_primary(links, cfg.primary_hosts)
        items.append(Item(
            id=f"x:{post_id}", source=SOURCE, kind="recap", url=url, title=title,
            original_title=title if lang and lang != "en" else None, title_en=title_en if lang and lang != "en" else None,
            lang=lang, published_at=posted, author=handle,
            summary=text if text != title else None,
            metrics=Metrics(posts=1, likes=likes, reposts=shared, comments=_count(met.get("replies"))),
            extra={"x": [url], "links": links, "primary": primary, "starts": can_start(primary, kind, ptype, likes, shared, cfg),
                   "account": _s(account.get("name"), 120), "account_kind": kind, "type": ptype,
                   "desk": desk, "run": _s(doc.get("run_id"), 40)},
            fetched_at=ctx.now,
        ))
    return items
