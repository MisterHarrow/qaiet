"""The X inbox server (deploy/x-inbox/server.py), run on a local port with an in-memory database."""

from __future__ import annotations

import importlib.util
import threading
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

_spec = importlib.util.spec_from_file_location("x_inbox_server", Path(__file__).parents[1] / "deploy" / "x-inbox" / "server.py")
server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(server)

W, R = "w" * 40, "r" * 40


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t


@pytest.fixture
def inbox():
    cfg = server.Config({"X_INBOX_WRITE_TOKEN": W, "X_INBOX_READ_TOKEN": R, "X_INBOX_DB": ":memory:", "X_INBOX_MAX_RUNS_PER_HOUR": "3",
                         "X_INBOX_MAX_BYTES": "50000"})
    clock = Clock()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(cfg, server.Store(":memory:"), clock))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    with httpx.Client(base_url=f"http://127.0.0.1:{httpd.server_address[1]}") as c:
        yield c, clock
    httpd.shutdown()


def post(n: int, **over) -> dict:
    p = {"id": f"18600000000000000{n:02d}", "url": f"https://x.com/someone/status/18600000000000000{n:02d}",
         "posted_at": "2026-12-03T07:00:00Z", "text": f"post {n}", "desk": "ai"}
    return p | over


def doc(run="2026-12-03T08:00:00Z", posts=None) -> dict:
    return {"schema": "qaiet-x/1", "run_id": run, "posts": posts if posts is not None else [post(1)]}


def send(c, body, token=W):
    return c.post("/x/runs", json=body, headers={"Authorization": f"Bearer {token}"})


def test_post_then_read(inbox):
    c, clock = inbox
    r = send(c, doc(posts=[post(1), post(2, url="https://evil.example/a/status/1"), post(3, posted_at="soon")]))
    assert r.status_code == 201 and r.json() == {"run_id": "2026-12-03T08:00:00Z", "stored": 1, "dropped": 2, "replaced": False}
    assert send(c, doc(posts=[post(1), post(4)])).json()["replaced"] is True  # same run_id replaces
    runs = c.get("/x/runs", params={"since": "2026-12-02T00:00:00Z"}, headers={"Authorization": f"Bearer {R}"}).json()["runs"]
    assert [p["id"] for p in runs[0]["posts"]] == [post(1)["id"], post(4)["id"]]
    assert c.get("/x/runs", params={"since": "2026-12-04T00:00:00Z"}, headers={"Authorization": f"Bearer {R}"}).json() == {"runs": []}


def test_keys_are_separate_and_required(inbox):
    c, _ = inbox
    assert send(c, doc(), token=R).status_code == 401
    assert c.post("/x/runs", json=doc()).status_code == 401
    assert send(c, doc(), token=W[:-1]).status_code == 401
    assert c.get("/x/runs", headers={"Authorization": f"Bearer {W}"}).status_code == 401
    assert c.get("/x/runs").status_code == 401
    assert c.get("/healthz").text == "ok"
    assert c.get("/elsewhere").status_code == 404
    assert c.delete("/x/runs").status_code == 405


def test_bad_documents_are_refused(inbox):
    c, _ = inbox
    assert send(c, {"schema": "other", "run_id": "2026-12-03T08:00:00Z", "posts": []}).status_code == 422
    assert send(c, doc(run="yesterday")).status_code == 422
    assert send(c, doc(posts=[post(1)] * 301)).status_code in (413, 422)
    r = c.post("/x/runs", content=b"not json", headers={"Authorization": f"Bearer {W}", "Content-Type": "application/json"})
    assert r.status_code == 400
    big = doc(posts=[post(1, text="x" * 60000)])
    assert send(c, big).status_code == 413


def test_rate_limit_and_retention(inbox):
    c, clock = inbox
    for h in range(3):
        assert send(c, doc(run=f"2026-12-03T0{h}:00:00Z")).status_code == 201
    assert send(c, doc(run="2026-12-03T05:00:00Z")).status_code == 429
    clock.t += timedelta(days=31)
    assert send(c, doc(run="2027-01-03T08:00:00Z")).status_code == 201  # older runs are dropped on write
    runs = c.get("/x/runs", params={"since": "2026-01-01T00:00:00Z"}, headers={"Authorization": f"Bearer {R}"}).json()["runs"]
    assert [r["run_id"] for r in runs] == ["2027-01-03T08:00:00Z"]


def test_config_refuses_weak_or_shared_keys():
    with pytest.raises(SystemExit):
        server.Config({"X_INBOX_WRITE_TOKEN": "short", "X_INBOX_READ_TOKEN": R})
    with pytest.raises(SystemExit):
        server.Config({"X_INBOX_WRITE_TOKEN": W, "X_INBOX_READ_TOKEN": W})
