"""The workflow's "Save database" check (run.yml): a run killed mid-write must not upload a broken database.

On 2026-12-05 a publish hit the timeout mid-write; the step saved the database file without its rollback journal,
which broke an index and failed every publish until 2026-12-07.
"""

from __future__ import annotations

import re
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

WORKFLOW = Path(__file__).parents[1] / ".github" / "workflows" / "run.yml"


def check_script() -> str:
    step = WORKFLOW.read_text().split("- name: Save database", 1)[1]
    return textwrap.dedent(re.search(r"python3 - <<'PY'\n(.*?)\n\s*PY\n", step, re.S).group(1))


def killed_mid_write(data: Path) -> Path:
    db = data / "quiet-ai.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT UNIQUE)")
    conn.executemany("INSERT INTO t(v) VALUES (?)", [(f"row{i}" * 20,) for i in range(20000)])
    conn.commit()
    conn.close()
    # A small page cache makes SQLite write changed pages into the file before the commit; then the process dies.
    writer = ("import os, signal, sqlite3; c = sqlite3.connect('quiet-ai.db'); c.execute('PRAGMA cache_size=10');"
              "c.execute('BEGIN'); c.execute(\"UPDATE t SET v = v || 'x'\"); os.kill(os.getpid(), signal.SIGKILL)")
    subprocess.run([sys.executable, "-c", writer], cwd=data)
    assert (data / "quiet-ai.db-journal").exists()
    return db


def run_check(tmp_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", check_script()], cwd=tmp_path, capture_output=True, text=True)


def test_interrupted_write_is_rolled_back_before_saving(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    db = killed_mid_write(data)
    out = run_check(tmp_path)
    assert out.returncode == 0, out.stdout + out.stderr
    assert not (data / "quiet-ai.db-journal").exists()
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM t WHERE v LIKE '%x'").fetchone()[0] == 0


def test_broken_database_is_not_saved(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    db = data / "quiet-ai.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE s(id TEXT PRIMARY KEY, v TEXT)")
        conn.executemany("INSERT INTO s VALUES (?, ?)", [(f"id{i}", "x" * 50) for i in range(2000)])
        conn.execute("PRAGMA writable_schema = ON")
        # Point the table's index at the table's own root page: "wrong # of entries in index", like 2026-12-05.
        root = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = 's'").fetchone()[0]
        conn.execute("UPDATE sqlite_master SET rootpage = ? WHERE type = 'index'", (root,))
    out = run_check(tmp_path)
    assert out.returncode == 1
    assert "integrity check" in out.stdout
