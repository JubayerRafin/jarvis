#!/usr/bin/env bash
# One-time setup of JARVIS on a fresh Ubuntu 24.04 server (e.g. Hostinger KVM 1).
# Run as root from the cloned repo:   sudo bash /opt/jarvis/deploy/setup-ubuntu.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_USER=jarvis
ENV_FILE=/etc/jarvis/jarvis.env

[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo bash $0" >&2; exit 1; }

echo "==> Installing system packages"
apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3 python3-venv git sqlite3 ufw
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' \
    || { echo "Python 3.12+ is required (use Ubuntu 24.04)." >&2; exit 1; }

echo "==> Creating service user '$APP_USER'"
id -u "$APP_USER" >/dev/null 2>&1 \
    || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$APP_USER"

echo "==> Creating Python environment"
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

echo "==> Data directory (the only place the service can write)"
install -d -o "$APP_USER" -g "$APP_USER" -m 750 "$APP_DIR/data"

echo "==> Secrets file"
install -d -m 750 /etc/jarvis
if [ ! -f "$ENV_FILE" ]; then
    install -m 600 "$APP_DIR/.env.example" "$ENV_FILE"
    echo "    Created $ENV_FILE from .env.example"
fi

echo "==> systemd service"
for unit in jarvis.service jarvis-health.service jarvis-health.timer; do
    sed "s#/opt/jarvis#$APP_DIR#g" "$APP_DIR/deploy/$unit" > "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable jarvis >/dev/null
systemctl enable --now jarvis-health.timer >/dev/null

echo "==> Firewall: SSH only (the bot uses outbound polling, no open ports)"
ufw allow OpenSSH >/dev/null
ufw --force enable >/dev/null

git -C "$APP_DIR" config core.hooksPath hooks 2>/dev/null || true

cat <<MSG

Setup done. Next:
  1. sudo nano $ENV_FILE        # set TELEGRAM_BOT_TOKEN (and ANTHROPIC_API_KEY)
  2. sudo systemctl start jarvis
  3. Send /start to your bot. It replies with your chat ID.
  4. Put the ID in TELEGRAM_ALLOWED_CHAT_ID, then: sudo bash $APP_DIR/deploy/restart.sh
MSG
