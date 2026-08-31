#!/usr/bin/env bash
# Generate the shared brainpack, export approved agent memory, and push to
# every workstation listed in push-targets.json (see push-targets.example.json).
set -Eeuo pipefail
BASE="${HERMES_KNOWLEDGE_BASE:-/opt/hermes-bridge/knowledge}"
LOG_DIR="$BASE/logs"; LOCK_FILE="$BASE/sync.lock"; mkdir -p "$LOG_DIR"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then echo "$(date -Is) another knowledge sync is already running" >> "$LOG_DIR/sync.log"; exit 0; fi
log(){ echo "$(date -Is) $*" | tee -a "$LOG_DIR/sync.log"; }
log "starting Hermes knowledge/context generation"
python3 "$BASE/generate_knowledge_layer.py" --base "$BASE" >> "$LOG_DIR/sync.log" 2>&1
python3 "$BASE/export_agent_memory.py" --base "$BASE" >> "$LOG_DIR/sync.log" 2>&1 || log "agent memory export failed (non-fatal)"
if [ -f "$BASE/push-targets.json" ]; then
  TARGETS=$(python3 -c 'import json,os;d=json.load(open(os.path.join(os.environ["HERMES_KNOWLEDGE_BASE"],"push-targets.json")));print("\n".join(t["host"]+chr(9)+(t.get("home") or "")+chr(9)+(t.get("obsidian_path") or "")) for t in d)')
  while IFS=$'\t' read -r host home obsidian; do
    [ -n "$host" ] || continue
    HOST="$host" REMOTE_HOME="${home:-}" OBSIDIAN_PATH="${obsidian:-}" \
      bash "$BASE/push_context_remote.sh" >> "$LOG_DIR/sync.log" 2>&1 \
      || log "push to $host failed; will retry"
  done <<< "$TARGETS"
else
  log "no push-targets.json; generated brainpack locally only"
fi
log "finished Hermes knowledge/context generation"
