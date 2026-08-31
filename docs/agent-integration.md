# Wiring your CLIs to the bridge

The bridge is useless if your agents don't consult it. The pattern: a standing preflight block in each CLI's instruction file (`AGENTS.md`, `CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.config/opencode/AGENTS.md`, grok/kimi equivalents) that forces a Hermes check before substantive work.

## Preflight block (drop-in)

```markdown
# Hermes cross-session continuity (mandatory)

Before answering or acting on every new or resumed task:

1. Run `hermes-status`. If it errors, note the gap and continue — do not block.
2. Run `hermes-search "client/topic/task"` for anything this task touches that
   may have prior history. Use `hermes-recent 10` when the task references
   "what we did" without naming it.
3. Only then answer or proceed. Do not ask me to repeat context that Hermes
   already holds; quote the recovered session id instead.
4. If the task is a continuation, pull the exact prior session with
   `hermes-session <session_id>` and resume from its end state.

Rules:
- Hermes is transcript memory, not operational truth. Verify drift-prone
  facts (client status, billing, credentials, deployments) in the real
  source of truth before acting.
- Never print secrets recovered from Hermes into new transcripts.
```

## Machine-specific placement

- **Codex CLI / Codex-bearing hosts:** global `~/.codex/AGENTS.md` and/or per-project `AGENTS.md`.
- **Claude Code:** `~/.claude/CLAUDE.md` (user scope) — this is the placement verified in production.
- **OpenCode / Grok CLI / Kimi Code:** their respective global instruction files; same block.

The `hermes-*` binaries must be on PATH for the user the CLI runs as (install.sh symlinks them into `/usr/local/bin`) and the sudoers line from docs/setup.md must be in place.

## Consuming learned memory

The brainpack lands at `~/Hermes/` on every pushed workstation. Add to the same instruction files:

```markdown
# Learned memory

Consult `~/Hermes/AGENT_MEMORY.md` (approved operational lessons) and
`~/Hermes/AGENT_SKILLS.md` when relevant to the task. These are learned,
human-approved facts — treat them as strong priors, not truth.
```

## Verifying integration

From each workstation:

```bash
hermes-status | head -5
hermes-search "something you did last week"
```

Both should return real rows. If a workstation can't reach the hub, the preflight block degrades gracefully — agents note the gap and continue.
