# Setup guide

## 1. Lay out the hub

Hermes Bridge expects one Linux host (the "hub") that:

- holds one SQLite DB per CLI whose transcripts you want to index (schema below),
- runs the learn-back dashboard + runner,
- can SSH (BatchMode, key auth) to each workstation that should receive the brainpack.

Your transcript ingestion can come from anywhere — a collector that tails `~/.codex/sessions`, `~/.claude/projects`, OpenCode/Grok/Kimi history dirs, or an existing sync stack. Hermes Bridge only needs the resulting SQLite DBs. If you already run per-CLI sync services that write sessions/messages tables, you're already done with the hard part.

### Transcript DB schema

```
sessions(<id_col> TEXT PRIMARY KEY, title TEXT, ...)
messages(<id_col> TEXT, role TEXT, content TEXT,
          timestamp INTEGER, line_no INTEGER)
```

Table names and the id column are configured per lane in `learnback/config.json`.

The hub's own agent-session DBs (`/root/.hermes/state.db`, `/root/.hermes-work/state.db` by default) use this same shape with `sessions(id, source, title, started_at, ended_at, message_count)` and `messages(id, session_id, role, content, timestamp)` — that's what `hermes_query.py` queries.

## 2. Install

```bash
sudo bash install.sh
```

Installs to `/opt/hermes-bridge`, symlinks `hermes-status/search/recent/session` into `/usr/local/bin`, and drops the systemd units (not yet enabled).

## 3. Configure learn-back

```bash
cd /opt/hermes-bridge/learnback
cp config.example.json config.json
```

Edit:

- `lanes` — one entry per transcript DB: `db`, `sessions`, `messages`, `id_col`.
- `router_base` — any Anthropic-compatible `/v1/messages` endpoint (a local router like LiteLLM, or the real API). Optionally `api_key`.
- `model` — a small, cheap model works well (Haiku-class). Distillation quality matters more than reasoning power.
- `memory_path` — the agent memory file approvals get appended to.
- `bind_host`/`bind_port` — keep `127.0.0.1` unless you know why not; see docs/security.md.
- `auth_token` — set a long random string. The dashboard rejects every request without it (query param `?token=` or header `X-Auth-Token`).
- `since_hours` (optional) — only distill sessions whose latest message is within N hours; keeps the queue to recent work.

## 4. Smoke test first

```bash
python3 scripts/smoke-test.py
```

Builds a fake transcript DB + stub model router, runs the real runner and dashboard, and verifies: candidates filed, PII auto-rejected, auth enforced, approve writes to the memory file, no double-processing. Everything runs in a temp dir and cleans up.

## 5. Enable services

```bash
sudo systemctl enable --now hermes-learnback.service
sudo systemctl enable --now hermes-knowledge-sync.timer
sudo systemctl enable --now hermes-learnback-runner.timer
```

## 6. Give your CLIs query access (sudoers)

The design: CLIs run as your normal user; the wrapper runs as root via a narrow sudoers grant.

```
youruser ALL=(ALL) NOPASSWD: /opt/hermes-bridge/bridge/hermes-query-safe
```

Then `hermes-search`, `hermes-recent`, `hermes-session`, `hermes-status` (installed to `/usr/local/bin`) work from any shell.

## 7. Configure knowledge sync

```bash
cd /opt/hermes-bridge/knowledge
cp seeds.example.json seeds.json        # your client/entity/tool seed names
cp push-targets.example.json push-targets.json
```

Each push target: `host` (user@host), `home` (remote home dir), optional `obsidian_path` (an Obsidian vault folder to mirror the outbox into).

## 8. Full corpus run

With the queue service stopped or between timer ticks:

```bash
sudo /opt/hermes-bridge/learnback/full-run.sh
```

Walks every lane until exhausted, locked against the rotating runner.

## 9. Verify

```bash
hermes-status                          # sources + session counts + freshness
python3 scripts/smoke-test.py          # pipeline proof
curl -s "http://127.0.0.1:3312/api/state?token=$TOKEN"
```

Then open the dashboard over your tunnel/tailnet and work the queue. Approach: approve general, durable operator rules; reject client PII, stale metrics, project-local state. Rejecting is cheap — the same fact re-surfaces from the next batch if it matters.
