# Workflow trigger

GitHub drops scheduled runs under load. On 2026-12-04 only 2 of about 30 scheduled runs of `run.yml` fired in 24
hours: no collect ran, every morning retry from 06:30 to 07:30 was dropped, and the publish that finally started at
07:50 had a day's backlog (5,108 items) and took 40 minutes, so the page went live at 08:31.

A `workflow_dispatch` isn't dropped. So a systemd timer on the X inbox VM (Ankra Cloud, Stockholm;
`deploy/x-inbox/README.md`) dispatches `run.yml` with mode `auto`:

- 06:32 Stockholm: just after the publish is due (`publish_at` in `config/settings.yaml`).
- Every odd hour at :47: the collect runs, and a retry if the morning's publish failed.

`auto` is planned like the 2-hourly collect run (`.github/scripts/plan.sh`): it publishes only when it's past
`publish_at` and the live page doesn't have today's edition yet, and otherwise only collects (no model calls). So a
trigger never adds a second publish, and the workflow's own crons stay as the backstop.

| File | On the VM |
|---|---|
| `trigger.py` | `/opt/qaiet-trigger/trigger.py`: standard-library Python, one POST to the GitHub API |
| `qaiet-trigger.service` | `/etc/systemd/system/`: a oneshot as a dynamic user, retried twice on failure |
| `qaiet-trigger.timer` | `/etc/systemd/system/`: the times above, in Stockholm time |
| the token | `/etc/qaiet-trigger/env`, root only: `QAIET_DISPATCH_TOKEN=...` |

## The token (Benjamin)

A fine-grained personal access token (https://github.com/settings/personal-access-tokens/new):

- Repository access: only `MisterHarrow/qaiet`.
- Permissions: Actions, read and write. Nothing else (Metadata, read, is added by GitHub).
- Expiry: your choice; note the date, since the trigger stops working when it expires (the crons still run).

What it can do: start, cancel and re-run this repository's workflows and delete their runs and logs. It can't read
secrets, push code or change settings. Someone holding it could start publishes, which cost model money, so it
lives only on the VM, root only, and never in git or a chat; the monthly cap (`llm.monthly_budget_usd`) still
applies to every run.

## Installing it

Copy the three files to the VM (from the repository root):

```sh
scp deploy/trigger/trigger.py deploy/trigger/qaiet-trigger.service deploy/trigger/qaiet-trigger.timer <vm>:
```

On the VM:

```sh
sudo install -D -m 0755 trigger.py /opt/qaiet-trigger/trigger.py
sudo install -m 0644 qaiet-trigger.service qaiet-trigger.timer /etc/systemd/system/
sudo install -d -m 0700 /etc/qaiet-trigger
sudo bash -c 'umask 077; read -rsp "Token: " t; echo; printf "QAIET_DISPATCH_TOKEN=%s\n" "$t" > /etc/qaiet-trigger/env'
sudo systemctl daemon-reload
sudo systemctl enable --now qaiet-trigger.timer
```

Check it:

```sh
systemctl list-timers qaiet-trigger.timer          # the next two times
sudo systemctl start qaiet-trigger.service          # one run now (collects, or publishes if due)
journalctl -u qaiet-trigger.service -n 20           # "dispatched run.yml on main (mode auto): HTTP 204"
```

The run shows in the Actions tab as a `workflow_dispatch`; its plan job prints what it chose.

To replace the token, write the new one to `/etc/qaiet-trigger/env` the same way; the next run uses it. To stop
the trigger: `sudo systemctl disable --now qaiet-trigger.timer`. If `publish_at` changes, move the 06:32 line in
the timer with it.
