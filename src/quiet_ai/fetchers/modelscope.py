"""ModelScope (Alibaba's model hub, China), keyless OpenAPI: the most downloaded models and the most liked
studios (apps, like Hugging Face Spaces). robots.txt allows /openapi/, and the site's llms.txt asks programs to
use this API. Sorted by newest it is mostly personal uploads, so the all-time lists are read and Rising ranks
them by growth per day across runs (`rising.by_source`)."""

from __future__ import annotations

from quiet_ai.fetchers.base import Context, Task
from quiet_ai.store.models import Item, Metrics
from quiet_ai.text import clean_text, parse_iso

NAME = "modelscope"
API = "https://www.modelscope.cn/openapi/v1"
SITE = "https://www.modelscope.cn"
PAGE = 50  # the API's page size


def tasks(ctx: Context) -> list[Task]:
    return [
        Task("modelscope_models", NAME, lambda: fetch(ctx, "models", "downloads", ctx.settings.modelscope.models_limit)),
        Task("modelscope_studios", NAME, lambda: fetch(ctx, "studios", "likes", ctx.settings.modelscope.studios_limit)),
    ]


def fetch(ctx: Context, what: str, sort: str, limit: int) -> list[Item]:
    items: dict[str, Item] = {}
    for page in range(1, -(-limit // PAGE) + 1):
        r = ctx.http.get(f"{API}/{what}", key=f"modelscope:{what}:{page}", params={"sort": sort, "page_size": PAGE, "page_number": page})
        body = r.json()
        if not body.get("success", True):
            raise ValueError(f"modelscope {what}: {body.get('message') or 'not successful'}")
        rows = (body.get("data") or {}).get(what) or []
        for d in rows:
            if d.get("private") or not d.get("id"):
                continue
            it = _model(d, ctx) if what == "models" else _studio(d, ctx)
            items.setdefault(it.id, it)
        if len(rows) < PAGE:
            break
    return list(items.values())[:limit]


def tags(raw: list[str]) -> list[str]:
    """ModelScope tags without licences and libraries; `custom_tag:` and `task:` prefixes dropped."""
    out = []
    for t in raw or []:
        kind, _, value = t.partition(":")
        if not value:
            out.append(t)
        elif kind in ("custom_tag", "task"):
            out.append(value)
    return list(dict.fromkeys(out))[:8]


def _model(d: dict, ctx: Context) -> Item:
    rid = d["id"]
    tasks_ = d.get("tasks") or []
    return Item(
        id=f"ms:model:{rid.lower()}",
        source="modelscope_models",
        kind="model",
        url=f"{SITE}/models/{rid}",
        title=rid,
        lang="en",  # the title is the repository id; a Chinese description stays in the summary
        published_at=parse_iso(d.get("created_at")),
        author=rid.split("/")[0] if "/" in rid else None,
        summary=clean_text(d.get("description"), ctx.settings.ingest.summary_max_chars) or (", ".join(tasks_) or None),
        metrics=Metrics(likes=d.get("likes"), downloads=d.get("downloads")),
        extra={"tags": tags(d.get("tags")), "pipeline_tag": tasks_[0] if tasks_ else None, "platform": "modelscope",
               "display_name": d.get("display_name")},
        fetched_at=ctx.now,
    )


def _studio(d: dict, ctx: Context) -> Item:
    rid = d["id"]
    return Item(
        id=f"ms:space:{rid.lower()}",
        source="modelscope_studios",
        kind="space",
        url=f"{SITE}/studios/{rid}",
        title=rid,
        lang="en",
        published_at=parse_iso(d.get("created_at")),
        author=d.get("owner") or (rid.split("/")[0] if "/" in rid else None),
        summary=clean_text(d.get("description"), ctx.settings.ingest.summary_max_chars) or (f"{d['sdk_type']} studio" if d.get("sdk_type") else None),
        metrics=Metrics(likes=d.get("likes")),
        extra={"tags": tags(d.get("tags")), "views": d.get("view_count"), "platform": "modelscope", "display_name": d.get("display_name")},
        fetched_at=ctx.now,
    )
