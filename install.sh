#!/usr/bin/env bash
# Install the Hermes bridge to /opt/hermes-bridge (override: HERMES_BRIDGE_DEST).
set -Eeuo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="${HERMES_BRIDGE_DEST:-/opt/hermes-bridge}"

install -d "$DEST"
cp -r "$SRC/bridge" "$SRC/knowledge" "$SRC/learnback" "$SRC/scripts" "$DEST/"
cp "$SRC/README.md" "$SRC/LICENSE" "$DEST/" 2>/dev/null || true
chmod +x "$DEST"/bridge/hermes-query-safe "$DEST"/bridge/bin/* \
          "$DEST"/knowledge/*.sh "$DEST"/learnback/*.sh "$DEST"/scripts/*.py

for cmd in hermes-status hermes-search hermes-recent hermes-session; do
  ln -sf "$DEST/bridge/bin/$cmd" "/usr/local/bin/$cmd"
done

if command -v systemctl >/dev/null 2>&1 && [ -d /etc/systemd/system ]; then
  cp "$SRC"/deploy/systemd/*.service "$SRC"/deploy/systemd/*.timer /etc/systemd/system/ 2>/dev/null || true
  systemctl daemon-reload
  echo "systemd units installed (not enabled). Configure $DEST/learnback/config.json first, then:"
  echo "  systemctl enable --now hermes-learnback.service hermes-knowledge-sync.timer hermes-learnback-runner.timer"
fi

echo
echo "Next steps:"
echo "  1. cp $DEST/learnback/config.example.json $DEST/learnback/config.json  && edit it"
echo "  2. python3 $SRC/scripts/smoke-test.py   # prove the pipeline end-to-end"
echo "  3. sudoers line for CLI access (see docs/setup.md)"
