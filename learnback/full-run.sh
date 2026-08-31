#!/usr/bin/env bash
# Full-corpus learn-back run: walks every configured lane until exhausted.
# Locked against the rotating auto-runner. Progress in full-run-progress.txt.
# Each lane aborts after 3 consecutive router failures so a broken lane can
# never wedge the whole run.
set -uo pipefail
BASE="${HERMES_LEARNBACK_BASE:-/opt/hermes-bridge/learnback}"
export HERMES_LEARNBACK_BASE="$BASE"
RUNNER="$(cd "$(dirname "$0")" && pwd)/runner.py"
exec 9>"$BASE/full-run.lock"
if ! flock -n 9; then echo "full run already active"; exit 0; fi
mapfile -t ORDER < <(python3 -c 'import json,os;print("\n".join(json.load(open(os.path.join(os.environ["HERMES_LEARNBACK_BASE"],"config.json")))["lanes"].keys()))')
for lane in "${ORDER[@]}"; do
  echo "=== LANE $lane start $(date -Is)" >> "$BASE/full-run-progress.txt"
  fails=0
  while :; do
    out=$(python3 "$RUNNER" "$lane" 40 2>&1)
    if echo "$out" | grep -q "no unprocessed"; then
      echo "LANE $lane COMPLETE $(date -Is)" >> "$BASE/full-run-progress.txt"
      break
    fi
    if echo "$out" | grep -q "distill attempt 3 failed"; then
      fails=$((fails+1))
      echo "LANE $lane router failure #$fails $(date -Is)" >> "$BASE/full-run-progress.txt"
      if [ "$fails" -ge 3 ]; then echo "LANE $lane ABORTED after 3 failures" >> "$BASE/full-run-progress.txt"; break; fi
      sleep 90
    else
      fails=0
      echo "$(date -Is) $lane: $(echo "$out" | grep -oE 'batch [0-9]+: [0-9]+ candidate' | tail -1)" >> "$BASE/full-run-progress.txt"
    fi
    sleep 12
  done
done
echo "ALL LANES COMPLETE $(date -Is)" >> "$BASE/full-run-progress.txt"
