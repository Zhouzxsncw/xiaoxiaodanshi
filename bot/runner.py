import copy
import json
import os
import time
import traceback
from datetime import datetime

from .actions import (
    do_alchemy,
    do_beast,
    do_farm,
    do_gather,
    do_signin,
    force_switch_gather,
    probe_status,
    _parse_recipes,
)
from .browser import GameBrowser
from .companion import do_companion
from .meditation import do_meditation
from .maintenance import maybe_profile_cleanup, maybe_safe_cleanup
from .util import (
    BASE_DIR,
    STATE_DIR,
    deep_merge,
    fmt_epoch,
    load_accounts,
    load_json,
    load_state,
    log,
    now_epoch,
    now_str,
    pid_alive,
    save_json,
    save_state,
    setup_logging,
)

TASKS = [
    ("signin", "签到", "signin", do_signin),
    ("meditation", "洞府静修", "meditation", do_meditation),
    ("gather", "采药", "gather", do_gather),
    ("alchemy", "炼丹", "alchemy", do_alchemy),
    ("farm", "灵田", "farm", do_farm),
    ("beast", "灵兽", "beast", do_beast),
    ("companion", "道侣", "companion", do_companion),
]


def _enabled(cfg, key):
    return bool(cfg.get(key, {}).get("enabled", True))


def _due_at(state, key):
    try:
        return float(state.get("next_due", {}).get(key) or 0)
    except Exception:
        return 0.0


def _earliest_due(state, cfg):
    dues = []
    for key, _, cfg_key, _ in TASKS:
        if not _enabled(cfg, cfg_key):
            continue
        dues.append(_due_at(state, key))
    if not dues:
        return now_epoch() + int(cfg.get("max_sleep_seconds", 21600))
    return min(dues) if min(dues) > 0 else now_epoch()


def _cfg_for(auto, acct):
    cfg = copy.deepcopy(auto)
    deep_merge(cfg, acct.get("overrides") or {})
    name = acct.get("name") or acct["account"]
    cfg.setdefault("browser", {})
    if not (acct.get("overrides") or {}).get("browser", {}).get("profile_dir"):
        cfg["browser"]["profile_dir"] = f"state/pw-profile-{name}"
    return cfg


def run_cycle(b, acct_name, auto, state, force=False):
    results = {}
    now = now_epoch()

    for key, name, cfg_key, fn in TASKS:
        if not _enabled(auto, cfg_key):
            results[name] = "disabled"
            continue
        due = _due_at(state, key)
        if not force and due > now:
            results[name] = f"未到时间（{fmt_epoch(due)}）"
            continue
        log.info("[%s] 【%s】开始", acct_name, name)
        try:
            results[name] = fn(b, auto.get(cfg_key, {}), state)
            log.info("[%s] 【%s】结果：%s", acct_name, name, results[name])
        except Exception as e:
            log.error("[%s] 【%s】异常：%s", acct_name, name, e)
            log.debug(traceback.format_exc())
            results[name] = f"error: {e}"
            state.setdefault("next_due", {})[key] = now + 600
        save_state(state, acct_name)

    enabled_keys = [k for k, _, ck, _ in TASKS if _enabled(auto, ck)]
    dues = [_due_at(state, k) for k in enabled_keys]
    dues = [d for d in dues if d > 0]
    next_epoch = min(dues) if dues else now + int(auto.get("max_sleep_seconds", 21600))

    ran = any(
        isinstance(v, str) and v != "disabled" and not v.startswith("未到时间")
        for v in results.values()
    )
    if ran:
        try:
            probe_status(b, auto, state)
        except Exception as e:
            log.warning("[%s] 状态探测失败：%s", acct_name, e)

    state["last_cycle_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    state["last_cycle_results"] = results
    state["next_wake_at"] = fmt_epoch(next_epoch)
    save_state(state, acct_name)
    log.info("[%s] 本轮完成：%s", acct_name, json.dumps(results, ensure_ascii=False))
    log.info("[%s] 下次唤醒：%s", acct_name, fmt_epoch(next_epoch))
    return results, next_epoch


def _manual_lock(name):
    return STATE_DIR / f"manual-{name}.lock"


def _manual_active(name):
    lock = _manual_lock(name)
    if not lock.exists():
        return False
    info = load_json(lock, {}) or {}
    pid = info.get("pid")
    if pid:
        if pid_alive(pid):
            return True
        try:
            lock.unlink()
        except Exception:
            pass
        return False
    try:
        if time.time() - lock.stat().st_mtime < 6 * 3600:
            return True
        lock.unlink()
    except Exception:
        return True
    return False


def open_manual(account_name, minutes=0):
    """打开指定账号的可视浏览器，供手动操作；期间机器人跳过该账号。"""
    setup_logging("manual.log")
    auto, accounts = load_accounts()
    acct = _select_account(accounts, account_name)
    name = acct["name"]
    if _manual_active(name):
        log.info("[%s] 已在手动模式，无需重复打开", name)
        return False

    lock = _manual_lock(name)
    save_json(lock, {"pid": os.getpid(), "account": name, "created_at": now_str()})
    cfg = _cfg_for(auto, acct)
    cfg.setdefault("browser", {})["headless"] = False
    log.info("[%s] 正在打开手动操作窗口…", name)
    try:
        for attempt in range(1, 16):
            try:
                with GameBrowser(acct, cfg) as b:
                    b.ensure_login()
                    b.save_cookies()
                    b.goto("/", wait_ms=1500)
                    log.info("[%s] 手动窗口已打开；关闭浏览器窗口后自动恢复挂机", name)
                    timeout = int(float(minutes) * 60000) if minutes else 0
                    try:
                        b.context.wait_for_event("close", timeout=timeout)
                    except Exception:
                        pass
                log.info("[%s] 手动窗口已关闭，恢复自动挂机", name)
                return True
            except Exception as e:
                msg = str(e)
                if any(k in msg for k in ("user data directory is already in use",
                                          "ProcessSingleton", "SingletonLock")):
                    log.info("[%s] 配置目录被自动巡检占用，稍后重试（%s/15）", name, attempt)
                    time.sleep(3)
                    continue
                raise
        log.warning("[%s] 多次尝试后仍无法打开手动窗口", name)
        return False
    finally:
        try:
            lock.unlink()
        except Exception:
            pass


def capture_cookies(account_name=None):
    """为账号保存登录 Cookie，供面板进行轻量实时状态同步。"""
    setup_logging("cookies.log")
    auto, accounts = load_accounts()
    out = {}
    for acct in accounts:
        if not acct.get("enabled", True):
            continue
        name = acct["name"]
        if account_name and name != account_name:
            continue
        if _manual_active(name):
            log.info("[%s] 手动操作中，跳过 Cookie 采集", name)
            out[name] = "manual"
            continue
        cfg = _cfg_for(auto, acct)
        try:
            with GameBrowser(acct, cfg) as b:
                b.ensure_login()
                ok = b.save_cookies()
                out[name] = "ok" if ok else "fail"
        except Exception as e:
            log.error("[%s] Cookie 采集失败：%s", name, e)
            out[name] = f"error: {e}"
    return out


def run_once(account_name=None):
    setup_logging()
    auto, accounts = load_accounts()
    out = {}
    for acct in accounts:
        if not acct.get("enabled", True):
            continue
        if account_name and acct["name"] != account_name:
            continue
        name = acct["name"]
        if _manual_active(name):
            log.info("[%s] 手动操作中，跳过初始化巡检", name)
            out[name] = "manual-skip"
            continue
        maybe_profile_cleanup(name)
        cfg = _cfg_for(auto, acct)
        state = load_state(name)
        log.info("===== [%s] 初始化巡检 =====", name)
        with GameBrowser(acct, cfg) as b:
            b.ensure_login()
            b.save_cookies()
            results, _ = run_cycle(b, name, cfg, state, force=True)
            out[name] = results
    return out


def _write_heartbeat(next_epoch):
    try:
        save_json(STATE_DIR / "heartbeat.json", {
            "ts": now_str(),
            "epoch": time.time(),
            "pid": os.getpid(),
            "next_wake": fmt_epoch(next_epoch),
        })
    except Exception:
        pass


def run_loop():
    setup_logging()
    auto, accounts = load_accounts()
    max_sleep = int(auto.get("max_sleep_seconds", 21600))
    names = [a["name"] for a in accounts if a.get("enabled", True)]
    log.info("机器人启动（多账号定时排程）：%s，单次最长休眠=%ss", "、".join(names), max_sleep)
    maybe_safe_cleanup()

    while True:
        _write_heartbeat(now_epoch() + max_sleep)
        wakes = []
        for acct in accounts:
            if not acct.get("enabled", True):
                continue
            name = acct["name"]
            if _manual_active(name):
                log.info("[%s] 手动操作中，跳过自动巡检", name)
                wakes.append(now_epoch() + 600)
                continue
            maybe_profile_cleanup(name)
            cfg = _cfg_for(auto, acct)
            state = load_state(name)
            due = _earliest_due(state, cfg)
            if due <= now_epoch() + 1:
                log.info("===== [%s] 开始巡检 =====", name)
                try:
                    with GameBrowser(acct, cfg) as b:
                        b.ensure_login()
                        b.save_cookies()
                        run_cycle(b, name, cfg, state)
                        b.save_cookies()
                except Exception as e:
                    log.error("[%s] 巡检异常：%s", name, e)
                    log.debug(traceback.format_exc())
                    wakes.append(now_epoch() + 600)
                    continue
                state = load_state(name)
                due = _earliest_due(state, cfg)
            wakes.append(due)

        next_due = min(wakes) if wakes else now_epoch() + 600
        wait = min(max(10, next_due - now_epoch()), max_sleep)
        deadline = now_epoch() + wait
        log.info("休眠 %s 分钟，%s 后继续", round(wait / 60, 1), fmt_epoch(deadline))
        while now_epoch() < deadline:
            _write_heartbeat(deadline)
            time.sleep(min(30, max(1, deadline - now_epoch())))


def _select_account(accounts, name=None):
    enabled = [a for a in accounts if a.get("enabled", True)]
    if name:
        for a in accounts:
            if a["name"] == name:
                return a
        raise RuntimeError(f"未找到账号 {name}")
    if not enabled:
        raise RuntimeError("没有启用的账号")
    return enabled[0]


def sync_main(account_name=None):
    setup_logging()
    auto, accounts = load_accounts()
    targets = [a for a in accounts if a.get("enabled", True)]
    if account_name:
        targets = [_select_account(accounts, account_name)]
    out = {}
    for acct in targets:
        name = acct["name"]
        cfg = _cfg_for(auto, acct)
        state = load_state(name)
        log.info("===== [%s] 同步主丹方并切换最新采药地图 =====", name)
        with GameBrowser(acct, cfg) as b:
            b.ensure_login()
            recipes = _parse_recipes(b)
            main = next(iter(recipes), None)
            if main:
                prev = state.get("main_recipe")
                if main != prev:
                    if prev:
                        state["main_recipe_prev"] = prev
                    state["main_recipe"] = main
                else:
                    state["main_recipe"] = main
                log.info("[%s] 当前主丹方：%s（Lv.%s），上一主方：%s；灵田将按新主方最后药材优先",
                         name, main, recipes[main].get("level"),
                         state.get("main_recipe_prev") or "-")
            res = force_switch_gather(b, cfg.get("gather", {}), state)
            save_state(state, name)
            log.info("[%s] 同步结果：%s", name, res)
            out[name] = {"主丹方": main, "采药": res}
    return out


def discover(path="/", account_name=None):
    setup_logging()
    auto, accounts = load_accounts()
    acct = _select_account(accounts, account_name)
    name = acct["name"]
    cfg = _cfg_for(auto, acct)
    out_dir = BASE_DIR / "agent" / "runtime_dump"
    out_dir.mkdir(parents=True, exist_ok=True)
    with GameBrowser(acct, cfg) as b:
        b.ensure_login()
        b.goto(path, wait_ms=1500)
        page = b.page
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = path.strip("/").replace("/", "_").replace("?", "_").replace("=", "-") or "home"
        shot = out_dir / f"{name}_{base}_{stamp}.png"
        try:
            page.screenshot(path=str(shot), full_page=True)
        except Exception:
            shot = None
        data = {
            "account": name,
            "url": page.url,
            "title": page.title(),
            "text": b.body(),
            "screenshot": str(shot) if shot else None,
            "links": page.eval_on_selector_all(
                "a", "els => els.map(e => ({text: (e.innerText||'').trim().slice(0,100), href: e.getAttribute('href')}))"
            ),
            "buttons": page.eval_on_selector_all(
                "button", "els => els.map(e => ({text: (e.innerText||'').trim().slice(0,100), disabled: e.disabled}))"
            ),
            "inputs": page.eval_on_selector_all(
                "input", "els => els.map(e => ({type: e.type, id: e.id, value: e.value, placeholder: e.placeholder}))"
            ),
        }
        path_out = out_dir / f"{name}_{base}_{stamp}.json"
        save_json(path_out, data)
        log.info("[%s] 已导出：%s", name, path_out)
        return path_out


def print_states():
    setup_logging()
    _, accounts = load_accounts()
    out = {}
    for acct in accounts:
        out[acct["name"]] = load_state(acct["name"])
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return out


def login_manual(account_name=None):
    setup_logging()
    auto, accounts = load_accounts()
    acct = _select_account(accounts, account_name)
    cfg = _cfg_for(auto, acct)
    cfg.setdefault("browser", {})["headless"] = False
    with GameBrowser(acct, cfg) as b:
        b.ensure_login()
        b.save_cookies()
        log.info("[%s] 登录成功，会话已保存到 %s",
                 acct["name"], cfg["browser"].get("profile_dir"))
        try:
            input("按回车结束（浏览器将关闭）...")
        except EOFError:
            pass
