#!/usr/bin/env bash
# Round-robin one batch per lane for the learn-back approval queue.
set -euo pipefail
BASE="${HERMES_LEARNBACK_BASE:-/opt/hermes-bridge/learnback}"
export HERMES_LEARNBACK_BASE="$BASE"
exec 9>"$BASE/full-run.lock"
flock -n 9 || exit 0
mapfile -t LANES < <(python3 -c 'import json,os;print("\n".join(json.load(open(os.path.join(os.environ["HERMES_LEARNBACK_BASE"],"config.json")))["lanes"].keys()))')
[ "${#LANES[@]}" -gt 0 ] || { echo "no lanes configured in $BASE/config.json" >&2; exit 1; }
n=$(cat "$BASE/lane-rotation" 2>/dev/null || echo 0)
lane="${LANES[$((n % ${#LANES[@]}))]}"
echo "$((n + 1))" > "$BASE/lane-rotation"
python3 "$(cd "$(dirname "$0")" && pwd)/runner.py" "$lane" "${1:-40}"
