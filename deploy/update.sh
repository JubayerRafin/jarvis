#!/usr/bin/env bash
# Pull the latest code, update dependencies, restart.   sudo bash deploy/update.sh
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
git -C "$APP_DIR" pull --ff-only
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"
bash "$APP_DIR/deploy/restart.sh"
