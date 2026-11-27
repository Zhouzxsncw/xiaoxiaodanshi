#!/usr/bin/env bash
set -Eeuo pipefail
systemctl --user start xiaodanshi-web.service
systemctl --user --no-pager --full status xiaodanshi-web.service
