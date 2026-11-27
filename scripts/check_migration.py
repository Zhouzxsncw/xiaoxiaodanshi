import argparse
import importlib.metadata
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser(description="检查迁移配置、账号文件和 Ubuntu 运行依赖，不访问游戏服务器")
    parser.add_argument("--runtime", action="store_true", help="同时检查 Python 包和 Google Chrome")
    args = parser.parse_args()
    errors = []

    def require(condition, message):
        if not condition:
            errors.append(message)

    require(sys.version_info >= (3, 10), "需要 Python 3.10 或更高版本")

    def read_json(relative):
        path = ROOT / relative
        try:
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except Exception as exc:
            errors.append(f"{relative}: {exc}")
            return {}

    auto = read_json("config/automation.json")
    accounts_conf = read_json("config/accounts.json")
    read_json("config/account.json")
    accounts = accounts_conf.get("accounts", [])
    require(bool(accounts), "config/accounts.json 中没有账号")

    names = []
    for index, account in enumerate(accounts, 1):
        name = account.get("name")
        require(bool(name), f"第 {index} 个账号缺少 name")
        require(bool(account.get("account")), f"{name or index}: 缺少游戏账号")
        require(bool(account.get("password")), f"{name or index}: 缺少密码")
        if name:
            names.append(name)
    require(len(names) == len(set(names)), "账号 name 必须唯一")
    require((auto.get("browser") or {}).get("channel") == "chrome", "browser.channel 必须为 chrome")
    require((auto.get("status_poll") or {}).get("interval_seconds") == 600, "实时状态同步间隔必须保留为 600 秒")
    require((auto.get("status_poll") or {}).get("advice_interval_seconds") == 600, "建议同步间隔必须保留为 600 秒")
    require((auto.get("captcha") or {}).get("max_ocr_attempts") == 2, "验证码 OCR 次数必须保留为 2")

    for name in names:
        for prefix in ("state", "cookies", "live", "advice"):
            data = read_json(f"state/{prefix}-{name}.json")
            require(isinstance(data, dict) and bool(data), f"state/{prefix}-{name}.json 为空或格式错误")

    if args.runtime:
        for package in ("playwright", "ddddocr", "Pillow", "pystray"):
            try:
                importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                errors.append(f"缺少 Python 包：{package}")
        require(importlib.util.find_spec("tkinter") is not None, "缺少 tkinter，请安装 python3-tk")
        chrome = shutil.which("google-chrome") or shutil.which("google-chrome-stable")
        require(bool(chrome), "未找到 google-chrome")
        if chrome:
            result = subprocess.run([chrome, "--version"], capture_output=True, text=True, timeout=20)
            require(result.returncode == 0, "Google Chrome 无法执行")
            if result.returncode == 0:
                print(result.stdout.strip())

    if errors:
        for error in errors:
            print(f"错误：{error}", file=sys.stderr)
        return 1
    print(f"迁移检查通过：{len(accounts)} 个账号；项目目录 {ROOT}")
    print("账号：" + "、".join(names))
    print("浏览器：Google Chrome；面板同步：600 秒；检查过程未访问游戏服务器")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
