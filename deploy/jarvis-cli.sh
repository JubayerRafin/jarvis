#!/usr/bin/env bash
# Run a JARVIS command as the service user, e.g.:
#   sudo bash deploy/jarvis-cli.sh spend
#   sudo bash deploy/jarvis-cli.sh check
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
set -a
# shellcheck disable=SC1091
. /etc/jarvis/jarvis.env
set +a
cd "$APP_DIR"
exec sudo -u jarvis --preserve-env=ANTHROPIC_API_KEY,TELEGRAM_BOT_TOKEN,TELEGRAM_ALLOWED_CHAT_ID,GITHUB_TOKEN,GMAIL_CLIENT_ID,GMAIL_CLIENT_SECRET,GMAIL_REFRESH_TOKEN \
    "$APP_DIR/.venv/bin/python" -m jarvis --config "$APP_DIR/config.toml" "${@:-check}"
