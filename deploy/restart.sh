#!/usr/bin/env bash
# Restart JARVIS and show its status.   sudo bash deploy/restart.sh
set -euo pipefail
systemctl restart jarvis
sleep 3
systemctl --no-pager --lines=15 status jarvis
