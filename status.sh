#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
systemctl --user --no-pager --full status xiaodanshi-bot.service xiaodanshi-web.service || true
"$ROOT/.venv/bin/python" "$ROOT/scripts/check_migration.py"
if curl -fsS --max-time 5 http://127.0.0.1:8765/api/status >/dev/null; then
    echo "Dashboard API：正常（http://127.0.0.1:8765）"
else
    echo "Dashboard API：当前不可访问" >&2
fi
