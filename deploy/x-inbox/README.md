# X inbox

A small HTTP service the X agent (a Grok bot) posts its runs to, and the Qaiet Times pipeline reads them from.
`server.py` is standard-library Python with one SQLite file; `Dockerfile` builds it. Tests:
`tests/test_x_inbox_server.py`.

| | |
|---|---|
| `POST /x/runs` | the bot: one `qaiet-x/1` document (see `docs/x-agent-prompt.md`), `Authorization: Bearer <write key>` |
| `GET /x/runs?since=<ISO time>` | the pipeline: `{"runs": [...]}` received since then, oldest first, `Authorization: Bearer <read key>` |
| `GET /healthz` | `ok`, no key |

## The agent's prompt

`docs/x-agent-prompt.md` is the prompt itself, nothing else: paste the whole file into the Grok bot's instructions. Its runs go to the X inbox server
(`deploy/x-inbox/`), where the pipeline reads them (`fetchers/x_inbox.py`).

The bot's write key (`X_INBOX_WRITE_TOKEN`) should be set in the bot's webhook settings as a header, outside the
prompt, if Grok allows that: the bot reads X posts, and a post can try to talk it into sending the key somewhere. If
it can only go in the prompt, the harm is limited: the key can only add runs to the inbox (no reading, nothing on
the site), every post is checked on the server and again in the pipeline, and the key can be replaced on the server.

Changes: 2026-12-03, after the first run (106 posts, 64 of them outlets sharing their own articles): outlet posts
only when the post itself is the news, at most one per outlet and a tenth of the run; a news article is no longer a
primary source; new rule 3 (people in the story); thread continuations left out. Later the same day, after a test
run (38 posts, 18 linking primary sources, but 8 of those with 3 likes or fewer and no commentary at all): a reach
floor for individuals' posts, a reminder that rule 4 still counts, a "How to search" section, short links expanded,
links found in the author's replies, executives' account kind, agency posts without news left out. Then, after a
30-minute test run that left out fresh posts below the reach floor: every run searches the last 24 hours, so a post
that gains reach later is still found.

## Settings (environment)

| Variable | Default | |
|---|---|---|
| `X_INBOX_WRITE_TOKEN` | required | the bot's key; at least 32 characters |
| `X_INBOX_READ_TOKEN` | required | the pipeline's key; at least 32 characters, different from the write key |
| `X_INBOX_DB` | `/data/inbox.db` | put `/data` on a persistent volume |
| `PORT` | `8080` | |
| `X_INBOX_KEEP_DAYS` | `30` | runs older than this are deleted |
| `X_INBOX_MAX_BYTES` | `2000000` | largest accepted body |
| `X_INBOX_MAX_POSTS` | `300` | posts per run |
| `X_INBOX_MAX_RUNS_PER_HOUR` | `30` | |

Make each key with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` and put them straight into the
platform's secret store; never in git or a chat.

## Deploying on a plain VM (how it runs now)

On a Debian VM (Ankra Cloud, Stockholm, 2026-12-03): `server.py` in `/opt/x-inbox/`, run by systemd as the user
`x-inbox` (`vm/x-inbox.service`, listening on 127.0.0.1:8080 only), its database in `/var/lib/x-inbox/`, the two
keys in `/etc/x-inbox/env` (generated on the VM; root and the service only). Caddy (`vm/Caddyfile`) serves HTTPS
and gets its own certificate. nftables lets in SSH, 80 and 443 only. To update the server, copy `server.py` to
`/opt/x-inbox/` and `sudo systemctl restart x-inbox`. To read a key: `sudo grep READ /etc/x-inbox/env`.

## Deploying as a container

1. Build the image from this folder and run it with the two keys as secrets and a small volume at `/data`.
2. Expose it over HTTPS only (the platform's ingress does TLS). The pipeline refuses a plain `http://` URL.
3. Set `x_inbox.url` in `config/settings.yaml` to its base URL, and the read key as the GitHub secret
   `X_INBOX_TOKEN` (https://github.com/MisterHarrow/qaiet/settings/secrets/actions/new).
4. Give the Grok bot the URL and the write key (in its webhook settings if it has them, not its prompt).

To replace a key, change the secret on the platform and restart the service.
