#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if [[ ! -r /etc/os-release ]]; then
    echo "无法识别操作系统；本脚本面向 Ubuntu 22.04。" >&2
    exit 1
fi
source /etc/os-release
if [[ "${ID:-}" != "ubuntu" ]]; then
    echo "当前系统不是 Ubuntu；本脚本面向 Ubuntu 22.04。" >&2
    exit 1
fi
if [[ "${VERSION_ID:-}" != "22.04" ]]; then
    echo "警告：当前为 Ubuntu ${VERSION_ID:-未知}，迁移目标版本是 22.04。" >&2
fi
if [[ "$(uname -m)" != "x86_64" ]]; then
    echo "Google Chrome 官方稳定版安装包需要 x86_64；当前为 $(uname -m)。" >&2
    exit 1
fi

if [[ "$(id -u)" -eq 0 ]]; then
    SUDO=()
else
    if ! command -v sudo >/dev/null 2>&1; then
        echo "需要 sudo 安装系统依赖。" >&2
        exit 1
    fi
    SUDO=(sudo)
fi

export DEBIAN_FRONTEND=noninteractive
"${SUDO[@]}" apt-get update
"${SUDO[@]}" apt-get install -y \
    python3 python3-venv python3-tk python3-dev build-essential \
    curl ca-certificates xdg-utils fonts-noto-cjk \
    libgl1 libglib2.0-0 libnss3 libatk1.0-0 libatk-bridge2.0-0 \
    libcups2 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 \
    libxfixes3 libxrandr2 libgbm1 libasound2 libpango-1.0-0 libcairo2

if ! command -v google-chrome >/dev/null 2>&1; then
    chrome_deb="$(mktemp --suffix=.deb)"
    trap 'rm -f -- "$chrome_deb"' EXIT
    curl -fL --retry 3 \
        "https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb" \
        -o "$chrome_deb"
    "${SUDO[@]}" apt-get install -y "$chrome_deb"
    rm -f -- "$chrome_deb"
    trap - EXIT
fi

python3 -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/python" -m pip install --upgrade pip setuptools wheel
"$ROOT/.venv/bin/python" -m pip install -r "$ROOT/requirements.txt"

chmod +x "$ROOT/setup_ubuntu.sh" "$ROOT/dev.sh" "$ROOT"/*.sh
chmod 700 "$ROOT/config" "$ROOT/state" "$ROOT/legacy-windows"
find "$ROOT/config" "$ROOT/state" "$ROOT/legacy-windows" -type d -exec chmod 700 {} +
find "$ROOT/config" "$ROOT/state" "$ROOT/legacy-windows" -type f -exec chmod 600 {} +

"$ROOT/.venv/bin/python" "$ROOT/scripts/check_migration.py" --runtime

current_tz="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
if [[ "$current_tz" != "Asia/Shanghai" ]]; then
    echo "提示：系统时区为 ${current_tz:-未知}。服务固定使用 Asia/Shanghai；手动命令请通过 ./dev.sh 运行。"
fi

echo "安装完成。下一步："
echo "  cd \"$ROOT\""
echo "  ./install_services.sh"
echo "  ./start_dashboard.sh"
echo "  逐账号执行 ./dev.sh bot.py login --account <账号名>"
echo "  ./start_all.sh"
