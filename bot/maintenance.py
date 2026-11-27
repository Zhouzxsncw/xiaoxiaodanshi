import shutil
import time
from pathlib import Path

from .util import (
    BASE_DIR,
    LOG_DIR,
    SHOT_DIR,
    STATE_DIR,
    load_accounts,
    load_json,
    log,
    now_str,
    save_json,
    setup_logging,
)

MAINT = STATE_DIR / "maintenance.json"
PROFILE_CACHE_DIRS = [
    "Cache", "Code Cache", "GPUCache", "ShaderCache", "GrShaderCache",
    "DawnCache", "GraphiteDawnCache", "Application Cache", "Media Cache",
]
PROFILE_CACHE_SUBDIRS = ["Service Worker/CacheStorage", "Service Worker/ScriptCache"]


def _cfg():
    auto, _ = load_accounts()
    return auto.get("maintenance", {}) or {}


def _load():
    return load_json(MAINT, {}) or {}


def _save(d):
    save_json(MAINT, d)


def _age_days(path):
    try:
        return (time.time() - path.stat().st_mtime) / 86400
    except Exception:
        return 0


def _remove_file(p, stats):
    try:
        size = p.stat().st_size
        p.unlink()
        stats["removed"] += 1
        stats["freed"] += size
    except Exception:
        pass


def safe_cleanup():
    cfg = _cfg()
    log_days = float(cfg.get("keep_logs_days", 7))
    shot_days = float(cfg.get("keep_screenshots_days", 30))
    dump_days = float(cfg.get("keep_dumps_days", 14))
    stats = {"removed": 0, "freed": 0}

    for p in LOG_DIR.glob("*.png"):
        if _age_days(p) > log_days:
            _remove_file(p, stats)
    for p in SHOT_DIR.glob("*.png"):
        if _age_days(p) > shot_days:
            _remove_file(p, stats)
    dump_dir = BASE_DIR / "agent" / "runtime_dump"
    if dump_dir.exists():
        for p in dump_dir.iterdir():
            if p.is_file() and _age_days(p) > dump_days:
                _remove_file(p, stats)

    console = LOG_DIR / "console.log"
    try:
        if console.exists() and console.stat().st_size > 5 * 1024 * 1024:
            with open(console, "w", encoding="utf-8") as f:
                f.write(f"--- truncated by maintenance {now_str()} ---\n")
    except Exception:
        pass

    d = _load()
    d["safe_cleanup_at"] = now_str()
    d["safe_cleanup_removed"] = stats["removed"]
    _save(d)
    log.info("安全清理完成：删除 %s 个旧文件，释放 %.1f KB",
             stats["removed"], stats["freed"] / 1024)
    return stats


def clean_profile_caches(name):
    prof = STATE_DIR / f"pw-profile-{name}"
    if not prof.exists():
        return 0
    removed = 0
    for base in (prof, prof / "Default"):
        for d in PROFILE_CACHE_DIRS:
            p = base / d
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)
                removed += 1
        for d in PROFILE_CACHE_SUBDIRS:
            p = base / d
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)
                removed += 1
    log.info("[%s] 已清理浏览器缓存目录 %s 个（Cookie/登录态保留）", name, removed)
    return removed


def maybe_profile_cleanup(name, manual=False):
    if manual:
        return 0
    cfg = _cfg()
    days = float(cfg.get("profile_cache_days", 7))
    d = _load()
    last = (d.get("profile_cleanup") or {}).get(name)
    if last:
        try:
            last_ts = time.mktime(time.strptime(last, "%Y-%m-%d %H:%M:%S"))
            if time.time() - last_ts < days * 86400:
                return 0
        except Exception:
            pass
    n = clean_profile_caches(name)
    d = _load()
    d.setdefault("profile_cleanup", {})[name] = now_str()
    d["profile_cleanup_total"] = int(d.get("profile_cleanup_total", 0)) + 1
    _save(d)
    return n


def maybe_safe_cleanup():
    cfg = _cfg()
    days = float(cfg.get("safe_cleanup_days", 7))
    d = _load()
    last = d.get("safe_cleanup_at")
    if last:
        try:
            last_ts = time.mktime(time.strptime(last, "%Y-%m-%d %H:%M:%S"))
            if time.time() - last_ts < days * 86400:
                return None
        except Exception:
            pass
    return safe_cleanup()


def bot_running():
    hb = load_json(STATE_DIR / "heartbeat.json", {}) or {}
    try:
        return (time.time() - float(hb.get("epoch") or 0)) < 180
    except Exception:
        return False


def cleanup_cli(profiles=False):
    setup_logging("cleanup.log")
    safe_cleanup()
    if not profiles:
        return
    if bot_running():
        log.warning("机器人正在运行，跳过 profile 缓存清理；请先停止机器人再执行 --profiles")
        return
    _, accounts = load_accounts()
    for a in accounts:
        if not a.get("enabled", True):
            continue
        name = a["name"]
        if (STATE_DIR / f"manual-{name}.lock").exists():
            log.info("[%s] 手动窗口中，跳过缓存清理", name)
            continue
        clean_profile_caches(name)
