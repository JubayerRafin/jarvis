#!/usr/bin/env bash
# Manual, consistent backup of the database (tasks, memory, approvals, costs).
# Secrets are not included. Nightly off-server backups come in Phase 5.
#   sudo bash deploy/backup-now.sh
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$APP_DIR/data/backups"
install -d -o jarvis -g jarvis -m 750 "$DEST"
FILE="$DEST/jarvis-$(date -u +%Y%m%d-%H%M%S).db"
sudo -u jarvis sqlite3 "$APP_DIR/data/jarvis.db" ".backup '$FILE'"
sudo -u jarvis sqlite3 "$FILE" "PRAGMA integrity_check;" | grep -qx ok
echo "Backup written and verified: $FILE"
