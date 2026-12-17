import re
import urllib.parse
import urllib.request

from .live import _fetch, _load_cookies, _text
from .util import load_accounts, log

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def _post(base, path, fields, cookies):
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(base + path, data=data, headers={
        "User-Agent": UA,
        "Cookie": "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies if c.get("name")),
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": base + "/daily",
        "Accept": "text/html,application/xhtml+xml",
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", "replace")


def claim_account(name, base):
    cookies = _load_cookies(name)
    if not cookies:
        return {"ok": False, "error": "无 Cookie"}
    try:
        final, html = _fetch(base + "/daily", cookies)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if "/login" in final:
        return {"ok": False, "error": "登录失效"}
    if "一键领取" not in _text(html):
        return {"ok": True, "claimed": False}
    csrf = re.search(r'name="_csrf" value="([^"]+)"', html)
    if not csrf:
        return {"ok": False, "error": "未找到 CSRF"}
    try:
        _post(base, "/daily/claim-all", {"_csrf": csrf.group(1)}, cookies)
        _, after = _fetch(base + "/daily", cookies)
        still = "一键领取" in _text(after)
        return {"ok": not still, "claimed": not still}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def claim_all_rewards():
    auto, accounts = load_accounts()
    base = (auto.get("base_url") or "https://og2.ycorb.com").rstrip("/")
    out = {}
    for acct in accounts:
        if not acct.get("enabled", True):
            continue
        name = acct["name"]
        res = claim_account(name, base)
        out[name] = res
        if res.get("claimed"):
            log.info("[%s] 每日任务奖励已领取", name)
        elif not res.get("ok"):
            log.warning("[%s] 每日任务领取失败：%s", name, res.get("error"))
    return out
