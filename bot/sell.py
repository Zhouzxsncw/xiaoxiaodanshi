import html as html_mod
import re
import urllib.parse
import urllib.request
from urllib.parse import urljoin

from .advice import build_advice, _parse_stones
from .live import _fetch, _load_cookies, _text
from .util import (
    STATE_DIR,
    load_accounts,
    log,
    parse_bag_html,
    parse_pill_forms_html,
    save_json,
)

FORM_RE = re.compile(
    r'<h2[^>]*>([^<]+)</h2>(?:(?!<h2)[\s\S])*?'
    r'<form method="post" action="([^"]+)"(?:(?!<h2)[\s\S])*?'
    r'name="_csrf" value="([^"]+)"(?:(?!<h2)[\s\S])*?'
    r'name="amount"[^>]*max="(\d+)"'
)


def _cookie_header(cookies):
    return "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies if c.get("name"))


def _parse_forms(html):
    forms = {}
    for m in FORM_RE.finditer(html or ""):
        action = m.group(2)
        if "/market/item/" not in action or not action.endswith("/sell"):
            continue
        name = html_mod.unescape(m.group(1)).strip()
        forms[name] = {"action": action, "csrf": m.group(3), "max": int(m.group(4))}
    return forms


SELL_TABS = {"200": "herb", "201": "seed", "400": "petHerb", "401": "petSeed"}


def _sell_tab(action):
    m = re.search(r"/market/item/(\d+)/", action or "")
    if m:
        return SELL_TABS.get(m.group(1), "")
    if "/market/pill/" in (action or ""):
        return "pill"
    return ""


def _post_form(base, action, csrf, amount, cookies, wen=None):
    url = urljoin(base + "/", action)
    payload = {"_csrf": csrf, "amount": str(amount)}
    tab = _sell_tab(action)
    if tab:
        payload["sell_tab"] = tab
    if wen is not None:
        payload["wen"] = str(wen)
    data = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Cookie": _cookie_header(cookies),
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": base + "/market?tab=sell",
        "Accept": "text/html,application/xhtml+xml",
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.geturl(), resp.read().decode("utf-8", "replace")


def execute_sales(account_name, sell_list, protected=None):
    auto, accounts = load_accounts()
    acct = next((a for a in accounts if a["name"] == account_name), None)
    if not acct:
        raise RuntimeError(f"账号不存在：{account_name}")
    base = auto.get("base_url", "https://og2.ycorb.com").rstrip("/")
    cookies = _load_cookies(account_name)
    if not cookies:
        raise RuntimeError("无登录 Cookie，请先让机器人登录一次")
    protect = set(protected or [])

    sold = []
    total = 0
    for it in sell_list:
        name = it.get("name")
        want = int(it.get("qty") or 0)
        price = int(it.get("price") or 0)
        if not name or want <= 0:
            continue
        if name in protect:
            log.info("[%s] 跳过短板保护药材：%s", account_name, name)
            continue
        try:
            _, html = _fetch(base + "/market?tab=sell", cookies)
            forms = _parse_forms(html)
            pill_forms = parse_pill_forms_html(html)
        except Exception as e:
            sold.append({"name": name, "qty": 0, "ok": False, "error": f"读取出售页失败：{e}"})
            continue
        wen = it.get("wen")
        pill_name = it.get("pill_name")
        f = pill_forms.get((pill_name, str(wen))) if pill_name and wen is not None else None
        if f is None:
            f = forms.get(name)
        if not f:
            sold.append({"name": name, "qty": 0, "ok": False, "error": "未找到出售表单"})
            continue
        qty = min(want, f["max"])
        if qty <= 0:
            sold.append({"name": name, "qty": 0, "ok": False, "error": "当前无可出售数量"})
            continue
        try:
            final, resp_html = _post_form(base, f["action"], f["csrf"], qty, cookies, wen=wen)
            err = re.search(r"(数量不足|灵石不足|出售失败|操作失败|验证失败|无权)", _text(resp_html))
            if err:
                sold.append({"name": name, "qty": qty, "ok": False, "error": err.group(1)})
                continue
            log.info("[%s] 出售成功：%s ×%s（+%s 灵石）", account_name, name, qty, qty * price)
            sold.append({"name": name, "qty": qty, "ok": True, "subtotal": qty * price})
            total += qty * price
        except Exception as e:
            sold.append({"name": name, "qty": qty, "ok": False, "error": str(e)})

    try:
        _, bag_html = _fetch(base + "/bag", cookies)
        bag_text = _text(bag_html)
        bag = parse_bag_html(bag_html)
        stones = _parse_stones(bag_text)
    except Exception:
        bag, stones = {}, None
    return {
        "ok": any(x["ok"] for x in sold),
        "sold": sold,
        "total": total,
        "stones": stones,
        "bag": bag,
    }


def plain_beast_pill_plan(forms, keep=1):
    """从坊市出售表单里挑出无纹灵兽丹药，每种保留 keep 颗；有纹不动。"""
    plan = []
    for (name, wen), f in sorted((forms or {}).items()):
        if f.get("section") != "灵兽丹药" or str(wen) != "0":
            continue
        held = min(int(f.get("held") or 0), int(f.get("max") or 0))
        price = int(f.get("price") or 0)
        qty = held - max(0, int(keep))
        if qty <= 0 or price <= 0:
            continue
        plan.append({
            "name": name,
            "wen": "0",
            "held": held,
            "keep": int(keep),
            "qty": qty,
            "price": price,
            "subtotal": qty * price,
        })
    return plan


def sell_plain_beast_pills(account_name, keep=1, limit=None):
    """出售无纹灵兽丹药，每种保留 keep 颗；limit 用于小批量验证。"""
    auto, _ = load_accounts()
    base = auto.get("base_url", "https://og2.ycorb.com").rstrip("/")
    cookies = _load_cookies(account_name)
    if not cookies:
        raise RuntimeError("无登录 Cookie，请先让机器人登录一次")
    _, html = _fetch(base + "/market?tab=sell", cookies)
    plan = plain_beast_pill_plan(parse_pill_forms_html(html), keep)
    left = int(limit) if limit else None
    sold = []
    total = 0
    for item in plan:
        if left is not None and left <= 0:
            break
        _, fresh = _fetch(base + "/market?tab=sell", cookies)
        f = parse_pill_forms_html(fresh).get((item["name"], "0"))
        if not f:
            sold.append({"name": item["name"], "qty": 0, "ok": False, "error": "未找到出售表单"})
            continue
        held = min(int(f.get("held") or 0), int(f.get("max") or 0))
        qty = held - max(0, int(keep))
        if left is not None:
            qty = min(qty, left)
        if qty <= 0:
            sold.append({"name": item["name"], "qty": 0, "ok": False, "error": "当前无可出售数量"})
            continue
        price = int(f.get("price") or 0)
        try:
            _, resp_html = _post_form(base, f["action"], f["csrf"], qty, cookies, wen="0")
            err = re.search(r"(数量不足|灵石不足|出售失败|操作失败|验证失败|无权)", _text(resp_html))
            if err:
                sold.append({"name": item["name"], "qty": qty, "ok": False, "error": err.group(1)})
                continue
            log.info("[%s] 出售无纹灵兽丹药：%s ×%s（+%s 灵石）",
                     account_name, item["name"], qty, qty * price)
            sold.append({"name": item["name"], "qty": qty, "ok": True,
                         "price": price, "subtotal": qty * price})
            total += qty * price
            if left is not None:
                left -= qty
        except Exception as e:
            sold.append({"name": item["name"], "qty": qty, "ok": False, "error": str(e)})
    return {"ok": any(x["ok"] for x in sold), "sold": sold, "total": total}


def sell_advice_for(account_name):
    auto, accounts = load_accounts()
    acct = next((a for a in accounts if a["name"] == account_name), None)
    if not acct:
        return {"ok": False, "error": f"账号不存在：{account_name}"}
    base = auto.get("base_url", "https://og2.ycorb.com").rstrip("/")
    adv = build_advice(acct, base)
    if not adv or adv.get("needs_login") or adv.get("error"):
        return {"ok": False, "error": "建议不可用或登录已失效"}
    sell_list = adv.get("sell") or []
    if not sell_list:
        return {"ok": False, "error": "建议中没有可出售项"}
    result = execute_sales(account_name, sell_list, adv.get("protected"))
    try:
        new_adv = build_advice(acct, base)
        if new_adv:
            save_json(STATE_DIR / f"advice-{account_name}.json", new_adv)
        result["advice"] = new_adv
    except Exception:
        result["advice"] = None
    return result
