#!/usr/bin/env bash
# Push the brainpack to one workstation over SSH/rsync.
#   HOST=user@host  REMOTE_HOME=/home/user  OBSIDIAN_PATH=/path/to/vault/Hermes  (optional)
set -Eeuo pipefail
BASE="${HERMES_KNOWLEDGE_BASE:-/opt/hermes-bridge/knowledge}"
HOST="${HOST:?set HOST=user@host}"
REMOTE_HOME="${REMOTE_HOME:-}"
BRAINPACK="$BASE/brainpack/"
[ -d "$BRAINPACK" ] || { echo "missing brainpack: $BRAINPACK" >&2; exit 2; }
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=10"
if [ -n "$REMOTE_HOME" ]; then
  ssh $SSH_OPTS "$HOST" "mkdir -p '$REMOTE_HOME/Hermes' '$REMOTE_HOME/Hermes/workstation-assets'"
  rsync -az --exclude='/bin/***' -e "ssh $SSH_OPTS" "$BRAINPACK" "$HOST:$REMOTE_HOME/Hermes/"
  if [ -d "$BASE/workstation-assets" ]; then
    rsync -az -e "ssh $SSH_OPTS" "$BASE/workstation-assets/" "$HOST:$REMOTE_HOME/Hermes/workstation-assets/"
  fi
  if [ -n "${OBSIDIAN_PATH:-}" ]; then
    ssh $SSH_OPTS "$HOST" "mkdir -p '$OBSIDIAN_PATH/_Hermes Sync'"
    if [ -d "$BASE/outbox/_Hermes Sync" ]; then
      rsync -az --delete -e "ssh $SSH_OPTS" "$BASE/outbox/_Hermes Sync/" "$HOST:$OBSIDIAN_PATH/_Hermes Sync/"
    fi
  fi
else
  rsync -az --exclude='/bin/***' -e "ssh $SSH_OPTS" "$BRAINPACK" "$HOST:Hermes/"
fi
echo "pushed brainpack to $HOST"
