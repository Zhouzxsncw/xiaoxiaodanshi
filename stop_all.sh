#!/usr/bin/env bash
set -Eeuo pipefail
systemctl --user stop xiaodanshi-bot.service xiaodanshi-web.service
systemctl --user --no-pager --full status xiaodanshi-bot.service xiaodanshi-web.service || true
