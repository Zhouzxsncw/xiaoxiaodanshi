import io
import json
import logging
import logging.handlers
import os
import re
import sys
import time
from datetime import datetime, date, timedelta
from pathlib import Path

def _resolve_base_dir():
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        try:
            probe = exe_dir / ".write_probe"
            probe.write_text("", encoding="utf-8")
            probe.unlink()
            return exe_dir
        except Exception:
            fallback = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "XiaoXiaoDanShi"
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback
    return Path(__file__).resolve().parent.parent


BASE_DIR = _resolve_base_dir()
CONFIG_DIR = BASE_DIR / "config"
STATE_DIR = BASE_DIR / "state"
LOG_DIR = BASE_DIR / "logs"
SHOT_DIR = BASE_DIR / "screenshots"


def ensure_dirs():
    for d in (CONFIG_DIR, STATE_DIR, LOG_DIR, SHOT_DIR):
        d.mkdir(parents=True, exist_ok=True)


def setup_logging(log_file="bot.log"):
    ensure_dirs()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:
        return root
    fh = logging.handlers.RotatingFileHandler(
        LOG_DIR / log_file, maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stdout is not None:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    return root


def pid_alive(pid):
    try:
        pid = int(pid)
    except Exception:
        return False
    try:
        if os.name == "nt":
            import ctypes

            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
                return True
            return False
        os.kill(pid, 0)
        return True
    except Exception:
        return False


log = logging.getLogger("bot")


def load_json(path, default=None):
    path = Path(path)
    if not path.exists():
        return default
    with io.open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


BAG_TABS = {
    "100": "丹方",
    "101": "丹药",
    "200": "灵药",
    "201": "灵药种子",
    "300": "灵兽丹方",
    "301": "灵兽丹药",
    "400": "灵兽灵药",
    "401": "灵兽灵药种子",
}


def parse_bag_html(html):
    """解析新版储物页：8 个分类标签都在 DOM 里，只显示当前标签。"""
    sections = {}
    for code, name in BAG_TABS.items():
        items = {}
        m = re.search(
            r'<section[^>]*x-show="tab===\'%s\'"[\s\S]*?</section>' % code,
            html or "",
        )
        if m:
            for a in re.finditer(r'<a href="/bag/%s/[^"]*"[\s\S]*?</a>' % code, m.group(0)):
                block = a.group(0)
                nm = re.search(r'class="[^"]*truncate[^"]*"[^>]*>([^<]+)</span>', block)
                cnt = re.search(r"×(\d+)", block)
                if not (nm and cnt):
                    continue
                key = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", nm.group(1)).strip()
                if key:
                    items[key] = items.get(key, 0) + int(cnt.group(1))
        sections[name] = items
    return sections


def parse_pill_bag_html(html):
    """解析储物里按丹纹拆分的丹药/灵兽丹药。返回 {(name, wen): {...}}。"""
    out = {}
    for m in re.finditer(r'<a href="/bag/(101|301)/\d+\?wen=(\d+)"[\s\S]*?</a>', html or ""):
        block = m.group(0)
        section = "丹药" if m.group(1) == "101" else "灵兽丹药"
        wen = m.group(2)
        nm = re.search(r'class="[^"]*truncate[^"]*"[^>]*>([^<]+)</span>', block)
        cnt = re.search(r"×(\d+)", block)
        if nm and cnt:
            name = nm.group(1).strip()
            out[(name, wen)] = {
                "section": section,
                "name": name,
                "wen": wen,
                "held": int(cnt.group(1)),
            }
    return out


def parse_pill_forms_html(html):
    """解析新版坊市“按纹出售”丹药表单。返回 {(name, wen): {...}}。"""
    pat = re.compile(
        r'<h2[^>]*>([^<]+)</h2>((?:(?!<h2)[\s\S])*?)'
        r'<form method="post" action="(/market/pill/\d+/sell)"[\s\S]*?'
        r'name="_csrf" value="([^"]+)"[\s\S]*?'
        r'name="wen" value="(\d+)"[\s\S]*?'
        r'name="amount"[^>]*max="(\d+)"'
    )
    out = {}
    for m in pat.finditer(html or ""):
        name = m.group(1).strip()
        ctx = m.group(2)
        action = m.group(3)
        csrf = m.group(4)
        wen = m.group(5)
        max_qty = int(m.group(6))
        price_m = re.search(r"单价\s*(\d+)\s*灵石", ctx)
        held_m = re.search(r"持有\s*(\d+)\s*颗", ctx)
        section = "灵兽丹药" if "灵兽丹药" in ctx else "丹药"
        out[(name, wen)] = {
            "section": section,
            "name": name,
            "wen": wen,
            "action": action,
            "csrf": csrf,
            "max": max_qty,
            "price": int(price_m.group(1)) if price_m else 0,
            "held": int(held_m.group(1)) if held_m else 0,
        }
    return out


DEFAULT_AUTOMATION = {
    "_note": "自动挂机默认配置。可在面板/配置文件中调整，修改后重启挂机生效。",
    "base_url": "https://og2.ycorb.com",
    "browser": {
        "channel": "chrome",
        "headless": True,
        "profile_dir": "state/pw-profile",
        "viewport": {"width": 1280, "height": 900},
    },
    "max_sleep_seconds": 21600,
    "status_poll": {
        "enabled": True,
        "interval_seconds": 600,
        "advice_interval_seconds": 600,
    },
    "maintenance": {
        "safe_cleanup_days": 7,
        "profile_cache_days": 7,
        "keep_logs_days": 7,
        "keep_screenshots_days": 30,
        "keep_dumps_days": 14,
    },
    "captcha": {
        "ocr_enabled": True,
        "max_ocr_attempts": 2,
        "manual_timeout_seconds": 600,
        "file_timeout_seconds": 300,
    },
    "signin": {"enabled": True},
    "meditation": {"enabled": True, "minutes": 5},
    "gather": {
        "enabled": True,
        "cap_hours": 6,
        "restart_margin_minutes": 2,
        "map": "latest_unlocked",
    },
    "alchemy": {
        "enabled": True,
        "cycle_minutes": 30,
        "idle_recheck_hours": 6,
        "use_batch": True,
        "recipe_priority": [
            "洗髓丹", "清霄凝露丹", "青苌滋元丹", "凝元丹", "聚气丹",
            "固元丹", "清蕴丹", "淬骨丹", "强筋丹", "活血丹",
        ],
    },
    "farm": {
        "enabled": True,
        "plant_all_empty": True,
        "max_plots": 30,
        "seed_name": None,
        "recipe_name": "auto",
    },
    "beast": {
        "enabled": True,
        "cap_hours": 6,
        "beast_name": "云苌鹿",
        "feed_pill": "青苌滋元丹",
        "feed_wen": 0,
        "feed_qty": 1,
        "feed_before_hours": 8,
    },
    "companion": {
        "enabled": True,
        "cap_hours": 6,
        "restart_margin_minutes": 2,
        "retry_minutes": 10,
        "idle_recheck_hours": 6,
    },
}


def ensure_first_run():
    """首次运行时生成默认配置；不会覆盖已有配置。"""
    ensure_dirs()
    path = CONFIG_DIR / "automation.json"
    if not path.exists():
        save_json(path, DEFAULT_AUTOMATION)
    return path


def load_config():
    account = load_json(CONFIG_DIR / "account.json", {}) or {}
    auto = load_json(CONFIG_DIR / "automation.json", {}) or {}
    if not account.get("account") or not account.get("password"):
        raise RuntimeError("config/account.json 中缺少 account/password")
    return account, auto


def load_accounts():
    """多账号配置；无 accounts.json 时回退单账号 account.json。"""
    auto = load_json(CONFIG_DIR / "automation.json", {}) or {}
    conf = load_json(CONFIG_DIR / "accounts.json", None)
    accounts = []
    if conf and isinstance(conf.get("accounts"), list):
        for a in conf["accounts"]:
            if a.get("account") and a.get("password"):
                a.setdefault("name", a["account"])
                accounts.append(a)
    else:
        legacy = load_json(CONFIG_DIR / "account.json", {}) or {}
        if legacy.get("account") and legacy.get("password"):
            legacy.setdefault("name", legacy["account"])
            accounts.append(legacy)
    if not accounts:
        raise RuntimeError("config/accounts.json 中没有可用账号")
    return auto, accounts


def deep_merge(base, over):
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def load_state(name=None):
    path = STATE_DIR / (f"state-{name}.json" if name else "state.json")
    return load_json(path, {}) or {}


def save_state(state, name=None):
    path = STATE_DIR / (f"state-{name}.json" if name else "state.json")
    state["updated_at"] = now_str()
    save_json(path, state)


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def now_epoch():
    return time.time()


def fmt_epoch(epoch):
    try:
        return datetime.fromtimestamp(float(epoch)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return "-"


def next_midnight_epoch():
    n = datetime.now() + timedelta(days=1)
    return datetime(n.year, n.month, n.day, 0, 0, 5).timestamp()


def today_str():
    return date.today().isoformat()


def parse_cn_minutes(text):
    """解析 '4 分钟' / '1 小时 23 分钟' / '不足 1 分钟' 为分钟数。"""
    t = text or ""
    m = re.search(r"(\d+)\s*小时", t)
    h = int(m.group(1)) if m else 0
    m = re.search(r"(\d+)\s*分钟", t)
    mi = int(m.group(1)) if m else 0
    if "不足" in t and not h and not mi:
        return 0
    return h * 60 + mi


def screenshot(page, tag="shot"):
    ensure_dirs()
    path = LOG_DIR / f"{tag}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.png"
    try:
        page.screenshot(path=str(path), full_page=True)
        return str(path)
    except Exception:
        return None


def one_line(text, limit=200):
    return re.sub(r"\s+", " ", (text or "")).strip()[:limit]


def sleep(sec):
    time.sleep(sec)
