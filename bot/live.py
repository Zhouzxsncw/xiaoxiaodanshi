import html as html_mod
import re
import threading
import time
import urllib.request

from .actions import compute_advice
from .util import STATE_DIR, load_accounts, load_json, log, now_str, save_json


def _load_cookies(name):
    obj = load_json(STATE_DIR / f"cookies-{name}.json", None)
    if not obj or not obj.get("cookies"):
        return None
    return obj["cookies"]


def _cookie_header(cookies):
    return "; ".join(
        f"{c.get('name')}={c.get('value')}" for c in cookies if c.get("name")
    )


def _fetch(url, cookies, timeout=20):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Cookie": _cookie_header(cookies),
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.geturl(), resp.read().decode("utf-8", "replace")


def _text(html):
    t = re.sub(r"<script[\s\S]*?</script>", " ", html)
    t = re.sub(r"<style[\s\S]*?</style>", " ", t)
    t = re.sub(r"<[^>]+>", "\n", t)
    t = html_mod.unescape(t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n", t)
    return t


def _parse_status(realm_html, bag_html):
    info = {"at": now_str()}
    t = _text(realm_html)
    m = re.search(r"境界\s*\n\s*([^\n]+)", t)
    if m:
        info["realm"] = m.group(1).strip()
    m = re.search(r"灵气\s*\n\s*([\d,]+)\s*/\s*([\d,]+)", t)
    if m:
        info["spirit"] = {
            "cur": int(m.group(1).replace(",", "")),
            "max": int(m.group(2).replace(",", "")),
        }
    m = re.search(r"突破所需丹药\s*\n\s*([\u4e00-\u9fa5]+)\s*\n\s*(\d+)\s*/\s*(\d+)", t)
    info["has_pill_section"] = "突破所需丹药" in t
    if m:
        info["pill"] = {
            "name": m.group(1),
            "have": int(m.group(2)),
            "need": int(m.group(3)),
        }
    tb = _text(bag_html)
    m = re.search(r"我的灵石\s*\n\s*(\d+)", tb)
    if m:
        info["stones"] = int(m.group(1))
    info["advice"] = compute_advice(info)
    return info


def poll_account(acct, base_url):
    name = acct["name"]
    cookies = _load_cookies(name)
    if not cookies:
        return False
    try:
        final, realm_html = _fetch(base_url + "/realm", cookies)
        if "/login" in final:
            save_json(STATE_DIR / f"live-{name}.json",
                      {"at": now_str(), "needs_login": True, "error": "登录已失效"})
            return False
        _, bag_html = _fetch(base_url + "/bag", cookies)
        info = _parse_status(realm_html, bag_html)
        info["needs_login"] = False
        save_json(STATE_DIR / f"live-{name}.json", info)
        return True
    except Exception as e:
        save_json(STATE_DIR / f"live-{name}.json", {"at": now_str(), "error": str(e)})
        return False


def poll_all():
    auto, accounts = load_accounts()
    conf = auto.get("status_poll", {})
    if not conf.get("enabled", True):
        return 0
    base = auto.get("base_url", "https://og2.ycorb.com").rstrip("/")
    n = 0
    for acct in accounts:
        if not acct.get("enabled", True):
            continue
        try:
            if poll_account(acct, base):
                n += 1
        except Exception as e:
            log.warning("[%s] 实时同步失败：%s", acct["name"], e)
    return n


def start_poller():
    auto, _ = load_accounts()
    interval = int((auto.get("status_poll") or {}).get("interval_seconds", 60))
    interval = max(30, interval)
    log.info("实时状态同步：每 %s 秒", interval)

    def loop():
        time.sleep(3)
        while True:
            try:
                poll_all()
            except Exception as e:
                log.warning("实时同步线程异常：%s", e)
            time.sleep(interval)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t
