#!/usr/bin/env bash
set -Eeuo pipefail
systemctl --user start xiaodanshi-web.service xiaodanshi-bot.service
systemctl --user --no-pager --full status xiaodanshi-web.service xiaodanshi-bot.service
