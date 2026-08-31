# Hermes Bridge

**Cross-CLI transcript continuity with human-approved learning for AI coding agents.**

You run several AI CLIs — Codex, Claude Code, Grok, Kimi, OpenCode, whatever — and each one forgets everything the moment a session ends. Ask a question in Claude that you answered in Codex last week, and you get a blank stare.

Hermes Bridge is a small, stdlib-only toolkit that fixes this in three layers:

1. **Transcript continuity** — every CLI's session transcripts are indexed into SQLite on one hub host. Every machine gets `hermes-status`, `hermes-search`, `hermes-recent`, and `hermes-session` commands for full-text recall of exact prior work, across every CLI.
2. **A shared context brainpack** — a generated Markdown context bundle (recent sessions, entity index, open loops, learned memory) that is pushed to every workstation every few minutes, so every CLI starts with the same situational awareness.
3. **Approval-gated learning** — a distillation pipeline reads session history, asks a small model to extract durable operational lessons, and files them as *candidates*. **Nothing becomes durable agent memory until a human approves it in a web dashboard.** PII-bearing facts are auto-rejected before they ever reach the queue.

```
 Codex     Claude    Grok      Kimi     OpenCode      ...any CLI writing
   │         │        │         │         │              sessions to SQLite
   └─────────┴────────┴────┬────┴─────────┴──────────────┘
                           │  ingest transcripts
                           ▼
        ┌──────────────── hub host (Linux) ────────────────┐
        │  session DBs ──► hermes_query.py (search/recall) │
        │       │                                          │
        │       ▼                                          │
        │  generate_knowledge_layer.py ──► brainpack/ ──► rsync push
        │       │            (HERMES_CONTEXT.md, open      to every
        │       │             loops, entity index)         workstation
        │       ▼                                          │
        │  runner.py ── distill batches ──► learnback.db   │
        │       │            (PENDING candidates)          │
        │       ▼                                          │
        │  server.py :3312 ── human approves ──► MEMORY.md│
        │                                │                 │
        │                                ▼                 │
        │                     export_agent_memory.py ──────┤
        │                        (AGENT_MEMORY.md joins    │
        │                         the brainpack push)      │
        └─────────────────────────────────────────────────┘
```

The interesting part is not "memory." Lots of projects do agent memory. The interesting part is the **authority model**:

- Transcripts are the truth for "what happened and when" — searchable, exact, unsanitized (but credential-redacted in exports).
- Learned facts are quarantined until a human approves them. The system can *propose* lessons; it cannot *promote* them.
- Neither layer is production truth. Client/billing/ops state lives in its real source of truth; Hermes is continuity, not a database of record.

## What's in the box

| Path | What it does |
|---|---|
| `bridge/hermes_query.py` | Search / recall / status / recent-session commands over the hub's session DBs (FTS5 with LIKE fallback, graph commands optional) |
| `bridge/hermes-query-safe`, `bridge/bin/*` | Allowlist wrapper + user-facing `hermes-*` commands (designed to run via passwordless `sudo`) |
| `knowledge/generate_knowledge_layer.py` | Builds the brainpack: context file, recent sessions, entity index, open loops; redacts credential-looking strings |
| `knowledge/export_agent_memory.py` | Exports the agent's approved learned memory + skill inventory into the brainpack |
| `knowledge/sync_knowledge.sh` | Orchestrates generation + push to remote workstations |
| `knowledge/push_context_remote.sh` | Parameterized rsync push to any workstation over SSH |
| `learnback/runner.py` | Batches unprocessed sessions per lane, distills candidate facts via an Anthropic-compatible endpoint, PII-filters, files PENDING |
| `learnback/server.py` | The approval dashboard: paginated pending queue, category filters, per-page bulk actions, optional token auth |
| `learnback/auto-run.sh`, `full-run.sh` | Rotating single-batch runner and full-corpus walk (flock-locked against each other) |
| `deploy/systemd/` | Unit + timer templates for the dashboard, the runner, and the sync |
| `install.sh` | Copies to `/opt/hermes-bridge`, links `hermes-*` commands, installs units |
| `scripts/smoke-test.py` | End-to-end test with a stub model router and a fake transcript DB — proves ingest → distill → PII filter → approve → memory write |

Everything is Python 3 standard library and bash. No dependencies to install.

## Quick start

```bash
git clone <this repo> && cd hermes-bridge
sudo bash install.sh                 # installs to /opt/hermes-bridge by default
cd /opt/hermes-bridge

# 1. Point the learn-back at your transcript DBs and a distill model
cp learnback/config.example.json learnback/config.json
$EDITOR learnback/config.json        # lanes, router_base, memory_path, auth_token

# 2. Prove the pipeline works end-to-end (uses a stub router + fake DBs)
python3 scripts/smoke-test.py

# 3. Run it
sudo systemctl enable --now hermes-learnback.service hermes-knowledge-sync.timer hermes-learnback-runner.timer
```

Then wire your CLIs to actually consult it — see `docs/agent-integration.md` for a drop-in `AGENTS.md`/`CLAUDE.md` preflight block that forces every session to run `hermes-status` + `hermes-search` before answering.

Full setup details: `docs/setup.md`. Architecture and design decisions: `docs/architecture.md`. Read `docs/security.md` before exposing the dashboard anywhere.

## Expected transcript schema

The learn-back runner works against any SQLite DB with this shape (table names and the session-id column are configurable per lane):

```
sessions(<id_col> TEXT PRIMARY KEY, title TEXT, ...)
messages(<id_col> TEXT, role TEXT, content TEXT,
          timestamp INTEGER, line_no INTEGER)
```

If your ingestion already writes sessions + messages tables like this (any sync/collector that archives CLI transcripts qualifies), the runner picks it up by configuring a lane entry:

```json
"lanes": {
  "claude": {
    "db": "/var/lib/mysync/claude_sessions.db",
    "sessions": "claude_sessions",
    "messages": "claude_messages",
    "id_col": "thread_id"
  }
}
```

## Security posture

- **The dashboard binds to `127.0.0.1` by default.** Put it behind Tailscale/WireGuard, an SSH tunnel, or a reverse proxy with TLS — and set an `auth_token` regardless.
- The distillation prompt forbids credentials/PII, and `runner.py` **auto-rejects any candidate containing phone numbers or email addresses** before it reaches the queue.
- `generate_knowledge_layer.py` redacts credential-looking strings (`password:`, `api_key=`, high-entropy tokens) from anything written into the brainpack.
- No secrets belong in this repo or in the DBs it reads; the safe wrapper exists so CLIs get query-only access, not raw DB handles.

## Honest limitations

- **Provenance is batch-level.** A fact is recorded against the date-range of the batch it came from, not the exact session. (The distiller returns a flat fact list; a fact→session mapping is a v2 improvement.)
- **No dedupe.** Similar facts can appear multiple times in the queue. Approve the best one, reject the rest — or contribute a dedupe pass.
- **Single shared token auth** on the dashboard. Fine for a tailnet; not fine for the open internet.
- **The agency graph builder is not included** in this release — `hermes_query.py` keeps its query commands and degrades gracefully if the graph DB is absent.
- Tested on one real multi-host deployment (three machines, five CLIs, ~29k sessions); schema assumptions are documented above rather than generalized.

## Related work

This sits in a growing space — MARM, Continuum, sessiongrep (local session-memory layers), and Mem0/Letta/Zep (agent memory platforms). The pattern this repo contributes is the **approval gate**: distilled lessons from your own history are quarantined until a human promotes them, and transcript truth is kept separate from operational truth.

## License

MIT — see `LICENSE`.
