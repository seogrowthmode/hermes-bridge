# Architecture

## The three layers

```
 workstations: Codex / Claude Code / Grok / Kimi / OpenCode ...
        │ transcripts collected into per-CLI SQLite DBs on the hub
        ▼
 ┌── hub host ──────────────────────────────────────────────┐
 │  hermes_query.py      search/recall over session DBs     │
 │  generate_knowledge_layer.py → brainpack/ → rsync push   │
 │  runner.py → distill → learnback.db (PENDING candidates) │
 │  server.py :3312 → human approves → MEMORY.md → export   │
 └──────────────────────────────────────────────────────────┘
```

1. **Transcript continuity.** Every CLI's sessions land in SQLite on the hub. `hermes_query.py` gives every machine FTS5 search (LIKE fallback) and exact-session recall. Transcripts are the truth for "what happened and when."
2. **Shared context.** `generate_knowledge_layer.py` distills recent sessions into a brainpack (context file, recent sessions, entity index, open loops, credential-redacted) pushed to every workstation every ~2 minutes.
3. **Approval-gated learning.** `runner.py` batches unprocessed sessions per lane, distills candidate facts through a small model, auto-rejects PII, and files PENDING rows. The dashboard human approves/rejects. Approvals append to the agent memory file, which `export_agent_memory.py` folds into the brainpack.

## Why the approval gate

Auto-remembering everything pollutes future sessions: stale metrics, client PII, one-off project state all become "facts." The gate keeps the system honest:

- the pipeline can *propose* lessons,
- only a human can *promote* them,
- rejected facts stay rejected when re-distilled (session-level `processed` table prevents re-processing the same session).

## Authority model

| Question | Answer lives in |
|---|---|
| What exactly was said/done, and when? | Transcript DBs (exact recall) |
| What's the current state of client X / system Y? | The real upstream system (SOT), never Hermes |
| What has the human blessed as durable? | Approved agent memory |
| What's a curated long-term procedure? | Skills / curated notes, promoted deliberately |

Hermes Bridge is a continuity layer, not a database of record.

## Components

- **`bridge/`** — `hermes_query.py` (commands: context, status, recent, search, session; graph commands optional and degrade gracefully), the allowlist wrapper `hermes-query-safe`, and user-facing `hermes-*` binaries designed for a narrow sudoers grant.
- **`knowledge/`** — brainpack generation, memory export, sync orchestration, parameterized push. Seeds (client/tool names) live in `seeds.json`, never in code.
- **`learnback/`** — runner (batch distill + PII filter), dashboard (auth, pagination, category filters, bulk actions), rotating and full-corpus shell drivers, all config in `config.json` with lanes.
- **`deploy/systemd/`** — units + timers.
- **`scripts/smoke-test.py`** — end-to-end proof with stub router + fake DB.

## Design choices worth knowing

- **Zero dependencies.** Python 3 stdlib + bash + sqlite3 + rsync + ssh. The whole point is that this survives on a quiet box for years.
- **Source discovery is dynamic.** `hermes_query.py` enumerates `SELECT DISTINCT source FROM sessions` rather than hardcoding a fleet list; override with `HERMES_SOURCES`.
- **Identifier validation.** Table/column names from config are validated `^[A-Za-z0-9_]+$` before SQL interpolation (they can't be bound parameters).
- **Batch-level provenance.** Facts record the lane + date-range + session count of their batch, not a session id — the distiller returns a flat list. Documented as a limitation.
- **Fail-lane isolation.** `full-run.sh` aborts a lane after 3 consecutive router failures instead of looping forever.
- **Locks.** `flock` on the learnback DB dir and sync lock prevent concurrent runners/syncs.

## What's deliberately NOT here

- The agency graph builder (1771-line entity/relation extractor) — kept private; `hermes_query.py` retains its query commands and skips gracefully when the graph DB is absent.
- Any real client names, hostnames, IPs, or seeds. Everything depersonalized.
- Session ingestors themselves (tailwind collectors for each CLI's history format) — schema is documented so any collector qualifies.
