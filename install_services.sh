#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    echo "尚未安装运行环境，请先执行 ./setup_ubuntu.sh" >&2
    exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
    echo "未找到 systemctl。" >&2
    exit 1
fi
if ! systemctl --user show-environment >/dev/null 2>&1; then
    echo "当前用户 systemd 会话不可用；请在 Ubuntu 桌面会话中执行，或先配置用户服务环境。" >&2
    exit 1
fi

unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$unit_dir"
escaped_root="${ROOT//%/%%}"
for name in xiaodanshi-bot xiaodanshi-web; do
    content="$(<"$ROOT/systemd/$name.service")"
    content="${content//__PROJECT_DIR__/$escaped_root}"
    printf '%s\n' "$content" > "$unit_dir/$name.service"
    chmod 644 "$unit_dir/$name.service"
done
systemctl --user daemon-reload

if [[ "${1:-}" == "--enable" ]]; then
    systemctl --user enable xiaodanshi-web.service xiaodanshi-bot.service
    echo "已启用登录后自动启动，但本次未启动服务。"
else
    echo "用户服务已安装，未启用开机/登录自启。"
fi
echo "启动全部：$ROOT/start_all.sh"
echo "查看状态：$ROOT/status.sh"
