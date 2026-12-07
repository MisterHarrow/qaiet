#!/usr/bin/env python3
"""Start the Qaiet Times workflow (run.yml) with mode "auto": collect, or publish when today's edition is due.

GitHub drops scheduled runs under load (on 2026-12-04 only 2 of about 30 fired in 24 hours), but it doesn't drop
a workflow_dispatch. This runs from a systemd timer on the X inbox VM (qaiet-trigger.timer); the workflow's
planner (.github/scripts/plan.sh) decides what the run does, so an extra trigger costs nothing: a run that isn't
due collects (no model calls), and a publish happens once a day at most.

Standard library only. The token comes from the environment (EnvironmentFile=/etc/qaiet-trigger/env) and goes
only in the Authorization header, never on a command line or in a log.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

REPO = os.environ.get("QAIET_REPO", "MisterHarrow/qaiet")
WORKFLOW = os.environ.get("QAIET_WORKFLOW", "run.yml")
REF = os.environ.get("QAIET_REF", "main")


def main() -> int:
    token = os.environ.get("QAIET_DISPATCH_TOKEN", "").strip()
    if not token:
        print("QAIET_DISPATCH_TOKEN is not set (see /etc/qaiet-trigger/env)", file=sys.stderr)
        return 2
    url = f"https://api.github.com/repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches"
    body = json.dumps({"ref": REF, "inputs": {"mode": "auto"}}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "qaiet-trigger",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            print(f"dispatched {WORKFLOW} on {REF} (mode auto): HTTP {response.status}")
            return 0
    except urllib.error.HTTPError as error:
        detail = error.read(300).decode("utf-8", "replace")
        print(f"dispatch failed: HTTP {error.code} {detail}", file=sys.stderr)
    except (urllib.error.URLError, TimeoutError) as error:
        print(f"dispatch failed: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
