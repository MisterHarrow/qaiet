"""The X inbox: a small HTTP service the X agent (a Grok bot) posts its runs to, and the Qaiet Times
pipeline reads them from. Standard library only; one SQLite file.

    POST /x/runs              Authorization: Bearer $X_INBOX_WRITE_TOKEN   body: one `qaiet-x/1` document
    GET  /x/runs?since=<ISO>  Authorization: Bearer $X_INBOX_READ_TOKEN    -> {"runs": [document, ...]} oldest first
    GET  /healthz             no key                                       -> "ok"

The write and read keys are different, so a leaked write key can't read anything and a leaked read key can't
write. Documents are checked before they are stored (shape, post URLs and IDs, size, number of posts); posts that
fail are dropped and counted. The pipeline checks every post again (src/quiet_ai/fetchers/x_inbox.py).
Request bodies and keys are never logged. TLS is the platform's job (put it behind an HTTPS ingress).
"""

from __future__ import annotations

import hmac
import json
import os
import re
import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

SCHEMA = "qaiet-x/1"
POST_URL = re.compile(r"^https://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/(\d{1,25})/?$")


class Config:
    def __init__(self, env: dict | None = None):
        env = os.environ if env is None else env
        self.write_token = env.get("X_INBOX_WRITE_TOKEN", "")
        self.read_token = env.get("X_INBOX_READ_TOKEN", "")
        if len(self.write_token) < 32 or len(self.read_token) < 32 or self.write_token == self.read_token:
            raise SystemExit("X_INBOX_WRITE_TOKEN and X_INBOX_READ_TOKEN must be set, differ, and be at least 32 characters")
        self.db = env.get("X_INBOX_DB", "/data/inbox.db")
        self.host = env.get("X_INBOX_HOST", "0.0.0.0")  # 127.0.0.1 behind a reverse proxy on the same machine
        self.port = int(env.get("PORT", "8080"))
        self.keep_days = int(env.get("X_INBOX_KEEP_DAYS", "30"))
        self.max_bytes = int(env.get("X_INBOX_MAX_BYTES", "2000000"))
        self.max_posts = int(env.get("X_INBOX_MAX_POSTS", "300"))
        self.max_runs_per_hour = int(env.get("X_INBOX_MAX_RUNS_PER_HOUR", "30"))
        self.max_runs_out = int(env.get("X_INBOX_MAX_RUNS_OUT", "500"))


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def check(doc, max_posts: int) -> tuple[dict | None, int, str | None]:
    """(the document with only well-formed posts, how many were dropped, an error that refuses the whole document)."""
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None, 0, f'"schema" must be "{SCHEMA}"'
    run = parse_time(doc.get("run_id"))
    if run is None:
        return None, 0, '"run_id" must be an ISO 8601 time'
    posts = doc.get("posts")
    if not isinstance(posts, list):
        return None, 0, '"posts" must be a list'
    if len(posts) > max_posts:
        return None, 0, f"at most {max_posts} posts per run"
    kept = []
    for p in posts:
        m = POST_URL.match(str(p.get("url") or "")) if isinstance(p, dict) else None
        if not m or str(p.get("id")) != m.group(2) or not isinstance(p.get("text"), str) or parse_time(p.get("posted_at")) is None:
            continue
        kept.append(p)
    out = {"schema": SCHEMA, "run_id": iso(run), "window": doc.get("window") if isinstance(doc.get("window"), dict) else None,
           "posts": kept}
    errors = doc.get("errors")
    if isinstance(errors, list):
        out["errors"] = [str(e)[:300] for e in errors[:20]]
    return out, len(posts) - len(kept), None


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock, self.conn:
            self.conn.execute("CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, received_at TEXT NOT NULL, doc TEXT NOT NULL)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS runs_received ON runs(received_at)")

    def put(self, doc: dict, at: datetime, keep_days: int) -> bool:
        """Store a run (a resent run_id replaces the earlier one). True if it was new."""
        with self.lock, self.conn:
            new = self.conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (doc["run_id"],)).fetchone() is None
            self.conn.execute("INSERT OR REPLACE INTO runs(run_id, received_at, doc) VALUES (?, ?, ?)",
                              (doc["run_id"], iso(at), json.dumps(doc, ensure_ascii=False)))
            self.conn.execute("DELETE FROM runs WHERE received_at < ?", (iso(at - timedelta(days=keep_days)),))
        return new

    def recent_count(self, at: datetime) -> int:
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM runs WHERE received_at >= ?", (iso(at - timedelta(hours=1)),)).fetchone()[0]

    def since(self, since: datetime, limit: int) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT doc FROM runs WHERE received_at >= ? ORDER BY received_at, run_id LIMIT ?",
                                     (iso(since), limit)).fetchall()
        return [json.loads(r[0]) for r in rows]


def make_handler(cfg: Config, store: Store, clock=now_utc):
    class Handler(BaseHTTPRequestHandler):
        server_version = "x-inbox"
        sys_version = ""

        def log_message(self, fmt, *args):  # method, path and status only: never bodies or headers
            sys.stderr.write(f"{iso(clock())} {self.command} {urlsplit(self.path).path} {args[1] if len(args) > 1 else ''}\n")

        def _send(self, status: int, body) -> None:
            data = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8" if isinstance(body, str) else "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self, token: str) -> bool:
            got = self.headers.get("Authorization", "")
            return got.startswith("Bearer ") and hmac.compare_digest(got[7:].strip().encode(), token.encode())

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/healthz":
                return self._send(200, "ok")
            if url.path != "/x/runs":
                return self._send(404, {"error": "not found"})
            if not self._authorized(cfg.read_token):
                return self._send(401, {"error": "unauthorized"})
            since = parse_time((parse_qs(url.query).get("since") or [""])[0]) or clock() - timedelta(days=2)
            return self._send(200, {"runs": store.since(since, cfg.max_runs_out)})

        def do_POST(self):
            if urlsplit(self.path).path != "/x/runs":
                return self._send(404, {"error": "not found"})
            if not self._authorized(cfg.write_token):
                return self._send(401, {"error": "unauthorized"})
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._send(411, {"error": "Content-Length required"})
            if length <= 0 or length > cfg.max_bytes:
                return self._send(413, {"error": f"body must be 1 to {cfg.max_bytes} bytes"})
            at = clock()
            if store.recent_count(at) >= cfg.max_runs_per_hour:
                return self._send(429, {"error": "too many runs this hour"})
            try:
                doc = json.loads(self.rfile.read(length))
            except ValueError:
                return self._send(400, {"error": "body is not JSON"})
            clean, dropped, error = check(doc, cfg.max_posts)
            if error:
                return self._send(422, {"error": error})
            new = store.put(clean, at, cfg.keep_days)
            return self._send(201 if new else 200, {"run_id": clean["run_id"], "stored": len(clean["posts"]), "dropped": dropped,
                                                   "replaced": not new})

        def _not_allowed(self):
            self._send(405, {"error": "method not allowed"})

        do_PUT = do_DELETE = do_PATCH = _not_allowed

    return Handler


def main() -> None:
    cfg = Config()
    store = Store(cfg.db)
    server = ThreadingHTTPServer((cfg.host, cfg.port), make_handler(cfg, store))
    sys.stderr.write(f"x-inbox listening on {cfg.host}:{cfg.port}\n")
    server.serve_forever()


if __name__ == "__main__":
    main()
