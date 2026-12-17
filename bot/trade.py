import re
import time
import urllib.parse
import urllib.request
from urllib.parse import urljoin

from .live import _fetch, _load_cookies, _text
from .util import CONFIG_DIR, load_accounts, load_json, log

TRADE_PATH = "/alliance?tab=trade"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

DEFAULT_CFG = {
    "main": "felix",
    "exclude": [],
    "sellers": [],
    "levels": [4, 3],
    "keep_per_seed": 30,
    "daily_budget_stones": 10000,
    "lot_cap": 150,
    "max_listings": 3,
}

SEED_OPT_RE = re.compile(
    r'<option value="([^"]+)">([\u4e00-\u9fa5]+)\[种子\]\s*×\s*(\d+)\s*·\s*单价\s*(\d+)</option>'
)
OWN_LISTING_RE = re.compile(
    r'<p class="text-sm font-medium">([\u4e00-\u9fa5]+)\[种子\]\s*×\s*(\d+)</p>[\s\S]{0,400}?累计已收'
)


def load_trade_cfg():
    cfg = dict(DEFAULT_CFG)
    cfg.update(load_json(CONFIG_DIR / "trade.json", {}) or {})
    return cfg


def _cookie_header(cookies):
    return "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies if c.get("name"))


def _get_html(url, cookies, attempts=3):
    last = None
    for i in range(attempts):
        try:
            return _fetch(url, cookies)
        except Exception as e:
            last = e
            if i + 1 < attempts:
                time.sleep(2 * (i + 1))
    raise last


def _post(base, path, fields, cookies):
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(urljoin(base + "/", path), data=data, headers={
        "User-Agent": UA,
        "Cookie": _cookie_header(cookies),
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": base + TRADE_PATH,
        "Accept": "text/html,application/xhtml+xml",
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.geturl(), resp.read().decode("utf-8", "replace")


def _csrf(html):
    m = re.search(r'name="_csrf" value="([^"]+)"', html or "")
    return m.group(1) if m else None


def _seed_options(html):
    out = {}
    for val, name, held, price in SEED_OPT_RE.findall(html or ""):
        out[name] = {"id": val, "held": int(held), "price": int(price)}
    return out


def _own_listings(html):
    return [(n, int(q)) for n, q in OWN_LISTING_RE.findall(html or "")]


def _slots(html):
    t = _text(html)
    m = re.search(r"我的上架\s*\n\s*(\d+)\s*/\s*(\d+)", t)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _daily_usage(html):
    t = _text(html)
    out = {}
    for key, label in (("buy", "今日买入"), ("sell", "今日卖出")):
        m = re.search(label + r"\s*(\d+)\s*/\s*(\d+)\s*笔\s*·\s*(\d+)\s*/\s*(\d+)\s*灵石", t)
        if m:
            out[key] = {"count": int(m.group(1)), "count_max": int(m.group(2)),
                        "stones": int(m.group(3)), "stones_max": int(m.group(4))}
    return out


def _market(html):
    out = []
    for chunk in (html or "").split('<div class="card p-4">')[1:]:
        tid = re.search(r'action="/alliance/trade/(\d+)/buy"', chunk)
        if not tid:
            continue
        nm = re.search(r'<p class="text-sm font-medium">([\u4e00-\u9fa5]+)\[种子\]\s*×\s*(\d+)</p>', chunk)
        sm = re.search(r"卖家：([^<·]+?)\s*·\s*单价\s*(\d+)\s*灵石", chunk)
        mx = re.search(r'id="trade-buy-\d+"[^>]*max="(\d+)"', chunk)
        if nm and sm:
            out.append({
                "id": tid.group(1),
                "name": nm.group(1),
                "qty": int(nm.group(2)),
                "seller": sm.group(1).strip(),
                "price": int(sm.group(2)),
                "max": int(mx.group(1)) if mx else int(nm.group(2)),
            })
    return out


def _stones(html):
    m = re.search(r"我的灵石\s*\n\s*(\d+)", _text(html))
    return int(m.group(1)) if m else None


def _rank_name(base, cookies):
    try:
        _, html = _get_html(base + "/rank", cookies)
    except Exception:
        return None
    lines = [x.strip() for x in _text(html).split("\n") if x.strip()]
    for i, line in enumerate(lines):
        if line == "我" and i > 0:
            return lines[i - 1]
    return None


def _target_recipes(base, cookies, levels):
    levels = [int(x) for x in levels]
    rank = {lv: i for i, lv in enumerate(levels)}
    found = []
    page = 1
    while True:
        path = "/pet?tab=recipe" + (f"&rpage={page}" if page > 1 else "")
        _, html = _get_html(base + path, cookies)
        t = _text(html)
        for m in re.finditer(r"([\u4e00-\u9fa5]+)\[丹方\]([\s\S]*?)(?=(?:[\u4e00-\u9fa5]+\[丹方\])|$)", t):
            block = m.group(0)
            lv = re.search(r"需丹炉 Lv\.(\d)", block)
            mats = re.search(r"材料：([^\n]+)", block)
            if not (lv and mats) or int(lv.group(1)) not in rank:
                continue
            herbs = []
            for name in re.findall(r"([\u4e00-\u9fa5]+)\s*×\s*\d+", mats.group(1)):
                if name not in herbs:
                    herbs.append(name)
            found.append({"name": m.group(1), "level": int(lv.group(1)), "materials": herbs})
        pm = re.search(r"第\s*\d+\s*/\s*(\d+)\s*页", t)
        pages = int(pm.group(1)) if pm else 1
        if page >= pages:
            break
        page += 1
    found.sort(key=lambda r: rank[r["level"]])
    return found


def _target_seeds(recipes):
    seen = []
    for r in recipes:
        for m in r["materials"]:
            if m not in seen:
                seen.append(m)
    return seen


def _in_field(base, cookies):
    out = {}
    page = 1
    while page <= 30:
        _, html = _get_html(base + f"/plot?page={page}", cookies)
        t = _text(html)
        for block in re.split(r"灵田 #\d+", t)[1:]:
            lines = [x.strip() for x in block.split("\n") if x.strip()]
            if not lines or lines[0] == "空闲":
                continue
            m = re.search(r"([\u4e00-\u9fa5]+)\s*×\s*(\d+)", block)
            if m:
                out[m.group(1)] = out.get(m.group(1), 0) + int(m.group(2))
        pm = re.search(r"第\s*\d+\s*/\s*(\d+)\s*页", t)
        pages = int(pm.group(1)) if pm else 1
        if page >= pages:
            break
        page += 1
    return out


def _main_herb_levels(base, cookies):
    from .util import parse_bag_html
    _, bag_html = _get_html(base + "/bag", cookies)
    bag = parse_bag_html(bag_html)
    levels = {}
    for sec in ("灵兽灵药", "灵兽灵药种子"):
        for name, n in (bag.get(sec) or {}).items():
            levels[name] = levels.get(name, 0) + int(n)
    for name, n in _in_field(base, cookies).items():
        levels[name] = levels.get(name, 0) + int(n)
    return levels


def _names_of(base, names):
    out = {}
    for name in names:
        cookies = _load_cookies(name)
        if not cookies:
            log.warning("[%s] 无 Cookie，跳过交易", name)
            continue
        out[name] = _rank_name(base, cookies)
    return out


def _gather_stock(base, sellers):
    stock = {}
    for name in sellers:
        cookies = _load_cookies(name)
        if not cookies:
            continue
        try:
            final, html = _get_html(base + TRADE_PATH, cookies)
        except Exception as e:
            log.warning("[%s] 读取丹盟交易失败：%s", name, e)
            continue
        if "/login" in final:
            log.warning("[%s] 登录已失效，跳过交易", name)
            continue
        stock[name] = {"opts": _seed_options(html), "slots": _slots(html)}
    return stock


def plan_balanced_listings(cfg, stock, recipes, herb_levels, budget=None):
    """按丹方优先级把每种药材的短板铲平，最大化主号可炼灵兽丹药数。"""
    budget = int(budget if budget is not None else cfg.get("daily_budget_stones", 10000))
    keep = int(cfg.get("keep_per_seed", 30))
    lot_cap = max(1, int(cfg.get("lot_cap", 150)))
    max_listings = int(cfg.get("max_listings", 3))

    prices = {}
    for name in stock:
        for seed, info in stock[name]["opts"].items():
            prices.setdefault(seed, info["price"])

    surplus = {}
    for s in stock:
        surplus[s] = {}
        for rec in recipes:
            for seed in rec["materials"]:
                opts = stock[s]["opts"].get(seed)
                surplus[s][seed] = max(0, opts["held"] - keep) if opts else 0
    supply = {}
    for rec in recipes:
        for seed in rec["materials"]:
            supply.setdefault(seed, sum(surplus[s].get(seed, 0) for s in stock))

    remaining = budget
    needs = {}
    targets = []
    projected = dict(herb_levels)
    for rec in recipes:
        mats = rec["materials"]
        p = {m: prices.get(m, 0) for m in mats}
        if not mats or any(v <= 0 for v in p.values()):
            continue
        lo = min(projected.get(m, 0) for m in mats)
        hi = min(projected.get(m, 0) + supply.get(m, 0) for m in mats)

        def cost_at(t):
            return sum(p[m] * max(0, t - projected.get(m, 0)) for m in mats)

        best = lo
        l, r = lo, hi
        while l <= r:
            mid = (l + r) // 2
            if cost_at(mid) <= remaining:
                best = mid
                l = mid + 1
            else:
                r = mid - 1
        need = {m: max(0, best - projected.get(m, 0)) for m in mats}
        spent = cost_at(best)
        remaining -= spent
        for m, q in need.items():
            if q > 0:
                needs[m] = needs.get(m, 0) + q
            projected[m] = projected.get(m, 0) + q
        targets.append({
            "recipe": rec["name"], "level": rec["level"],
            "before": lo, "after": best, "cost": spent, "needs": need,
        })

    slots = {s: max(0, max_listings - stock[s]["slots"][0]) for s in stock}
    plan = []
    ordered = []
    for rec in recipes:
        for m in rec["materials"]:
            if needs.get(m, 0) > 0 and m not in ordered:
                ordered.append(m)
    truncated = []
    for seed in ordered:
        left = needs[seed]
        while left > 0:
            cands = [s for s in stock if slots.get(s, 0) > 0 and surplus[s].get(seed, 0) > 0]
            if not cands:
                break
            s = max(cands, key=lambda x: surplus[x][seed])
            qty = min(left, surplus[s][seed], lot_cap)
            plan.append({
                "seller": s,
                "seed": seed,
                "seed_id": stock[s]["opts"][seed]["id"],
                "qty": qty,
                "price": stock[s]["opts"][seed]["price"],
            })
            slots[s] -= 1
            surplus[s][seed] -= qty
            left -= qty
        if left > 0:
            truncated.append((seed, left))
    return plan, targets, truncated


def execute_listings(base, plan):
    ok = []
    for item in plan:
        seller = item["seller"]
        cookies = _load_cookies(seller)
        try:
            final, html = _get_html(base + TRADE_PATH, cookies)
            if "/login" in final:
                ok.append({**item, "ok": False, "error": "Cookie 失效"})
                continue
            csrf = _csrf(html)
            if not csrf:
                ok.append({**item, "ok": False, "error": "未找到 CSRF"})
                continue
            before = dict(_own_listings(html)).get(item["seed"], 0)
            _, resp = _post(base, "/alliance/trade/create",
                            {"_csrf": csrf, "seed": item["seed_id"],
                             "amount": str(item["qty"])}, cookies)
            err = re.search(r"(不足|失败|无效|无权|错误)", _text(resp))
            after_html = None
            for _ in range(3):
                _, after_html = _get_html(base + TRADE_PATH, cookies)
                if dict(_own_listings(after_html)).get(item["seed"], 0) > before:
                    break
            got = dict(_own_listings(after_html or "")).get(item["seed"], 0)
            confirmed = got - before >= item["qty"]
            ok.append({**item, "ok": confirmed, "listed_after": got,
                       "error": err.group(1) if err else None})
            log.info("[%s] 上架 %s ×%s（%s 灵石/个）：%s",
                     seller, item["seed"], item["qty"], item["price"],
                     "成功" if confirmed else f"未确认（挂单 {got}）")
        except Exception as e:
            ok.append({**item, "ok": False, "error": str(e)})
            log.warning("[%s] 上架 %s 异常：%s", seller, item["seed"], e)
    return ok


def execute_buys(base, cfg, main_name, seller_names, targets, dry_run=False):
    cookies = _load_cookies(main_name)
    if not cookies:
        return {"ok": False, "error": "主号无 Cookie", "bought": []}
    final, html = _get_html(base + TRADE_PATH, cookies)
    if "/login" in final:
        return {"ok": False, "error": "主号登录失效", "bought": []}

    usage = _daily_usage(html).get("buy") or {}
    budget = int(cfg.get("daily_budget_stones", 10000))
    if usage:
        budget = max(0, min(budget - usage["stones"],
                            usage["stones_max"] - usage["stones"]))
    stones = _stones(html)
    if stones is not None:
        budget = min(budget, stones)
    left = budget
    bought = []
    failed = set()
    for _ in range(200):
        if left <= 0:
            break
        # 市场单页最多展示 10 条，买走一单后需重读才能看到下一批
        _, html = _get_html(base + TRADE_PATH, cookies)
        usage = _daily_usage(html).get("buy") or {}
        if usage:
            left = min(left, max(0, usage["stones_max"] - usage["stones"]))
        orders = [m for m in _market(html)
                  if m["name"] in targets and m["seller"] in seller_names
                  and m["id"] not in failed]
        orders.sort(key=lambda x: targets.index(x["name"]))
        it = next((m for m in orders if m["price"] and left // m["price"] > 0), None)
        if not it:
            break
        qty = min(it["max"], left // it["price"])
        if dry_run:
            cost = qty * it["price"]
            left -= cost
            bought.append({**it, "qty": qty, "cost": cost, "ok": None})
            continue
        try:
            csrf = _csrf(html)
            before_count = usage.get("count", 0)
            _, resp = _post(base, f"/alliance/trade/{it['id']}/buy",
                            {"_csrf": csrf, "amount": str(qty)}, cookies)
            err = re.search(r"(不足|失败|无效|无权|错误)", _text(resp))
            _, after_html = _get_html(base + TRADE_PATH, cookies)
            after_count = (_daily_usage(after_html).get("buy") or {}).get("count", 0)
            confirmed = not err and after_count > before_count
            cost = qty * it["price"]
            if confirmed:
                left -= cost
            else:
                failed.add(it["id"])
            bought.append({**it, "qty": qty, "cost": cost, "ok": confirmed,
                           "error": err.group(1) if err else None})
            log.info("[%s] 买入 %s ×%s 来自 %s（%s 灵石）：%s",
                     main_name, it["name"], qty, it["seller"], cost,
                     "成功" if confirmed else f"未确认（今日买入 {after_count} 笔）")
        except Exception as e:
            failed.add(it["id"])
            bought.append({**it, "qty": qty, "cost": qty * it["price"], "ok": False, "error": str(e)})
            log.warning("[%s] 买入 %s 异常：%s", main_name, it["name"], e)
    return {"ok": any(b["ok"] for b in bought), "budget": budget,
            "spent": budget - left, "bought": bought}


def _resolve(cfg, main, sellers):
    auto, accounts = load_accounts()
    base = (auto.get("base_url") or "https://og2.ycorb.com").rstrip("/")
    names = [a["name"] for a in accounts if a.get("enabled", True)]
    main = main or cfg.get("main")
    if main not in names:
        raise RuntimeError(f"主号不存在或未启用：{main}")
    pool = sellers or cfg.get("sellers") or names
    exclude = set(cfg.get("exclude") or [])
    pool = [n for n in pool if n in names and n != main and n not in exclude]
    return base, main, pool


def run_transfer(main=None, sellers=None, budget=None, keep=None, lot_cap=None,
                 dry_run=False, list_only=False, buy_only=False):
    cfg = load_trade_cfg()
    for key, val in (("daily_budget_stones", budget), ("keep_per_seed", keep),
                     ("lot_cap", lot_cap)):
        if val is not None:
            cfg[key] = val
    base, main, pool = _resolve(cfg, main, sellers)
    if not pool:
        raise RuntimeError("没有可用的小号卖家")

    log.info("丹盟输送：主号=%s 小号=%s 预算=%s 留种=%s", main, pool,
             cfg["daily_budget_stones"], cfg["keep_per_seed"])

    names = _names_of(base, [main] + pool)
    missing = [n for n in [main] + pool if not names.get(n)]
    if missing:
        log.warning("以下账号未识别到游戏内昵称：%s", missing)

    recipes = _target_recipes(base, _load_cookies(main), cfg["levels"])
    targets = _target_seeds(recipes)
    if not targets:
        raise RuntimeError("未解析到 Lv3/Lv4 灵兽丹方药材")
    log.info("目标种子：%s", "、".join(targets))

    result = {"main": main, "main_name": names.get(main), "sellers": pool,
              "seller_names": {n: names.get(n) for n in pool},
              "targets": targets, "recipes": recipes, "dry_run": dry_run}

    if not buy_only:
        stock = _gather_stock(base, pool)
        remain = int(cfg.get("daily_budget_stones", 10000))
        try:
            _, mh = _get_html(base + TRADE_PATH, _load_cookies(main))
            used = (_daily_usage(mh).get("buy") or {}).get("stones", 0)
            remain = max(0, remain - used)
            stones = _stones(mh)
            if stones is not None:
                remain = min(remain, stones)
        except Exception:
            pass
        herb_levels = _main_herb_levels(base, _load_cookies(main))
        result["herb_levels"] = {m: herb_levels.get(m, 0) for m in targets}
        plan, recipe_targets, truncated = plan_balanced_listings(
            cfg, stock, recipes, herb_levels, budget=remain)
        result["plan"] = plan
        result["recipe_targets"] = recipe_targets
        result["truncated"] = truncated
        result["plan_cost"] = sum(x["qty"] * x["price"] for x in plan)
        log.info("平衡上架计划：%s 单，预计 %s 灵石", len(plan), result["plan_cost"])
        for t in recipe_targets:
            log.info("灵兽丹方 %s Lv%s：可炼 %s → %s（补种 %s，花费 %s）",
                     t["recipe"], t["level"], t["before"], t["after"],
                     t["needs"], t["cost"])
        if truncated:
            log.warning("挂单槽位或小号库存不足，未列完：%s", truncated)
        if dry_run:
            result["listed"] = plan
        else:
            result["listed"] = execute_listings(base, plan)

    if not list_only:
        seller_names = {names.get(n) for n in pool if names.get(n)}
        result["buy"] = execute_buys(base, cfg, main, seller_names, targets, dry_run=dry_run)

    return result


def trade_status(main=None, sellers=None):
    cfg = load_trade_cfg()
    base, main, pool = _resolve(cfg, main, sellers)
    names = _names_of(base, [main] + pool)
    recipes = _target_recipes(base, _load_cookies(main), cfg["levels"])
    targets = _target_seeds(recipes)
    stock = _gather_stock(base, pool)
    out = {"base": base, "main": main, "main_name": names.get(main),
           "targets": targets, "recipes": recipes, "sellers": {}}
    for n in pool:
        opts = stock.get(n, {}).get("opts", {})
        out["sellers"][n] = {
            "name": names.get(n),
            "slots_used": stock.get(n, {}).get("slots", (None, None))[0],
            "seeds": {s: opts[s]["held"] for s in targets if s in opts},
        }
    try:
        herb_levels = _main_herb_levels(base, _load_cookies(main))
        out["herb_levels"] = {m: herb_levels.get(m, 0) for m in targets}
        _, html = _get_html(base + TRADE_PATH, _load_cookies(main))
        usage = _daily_usage(html)
        out["market"] = [m for m in _market(html)
                         if m["name"] in targets and m["seller"] in set(names.values())]
        out["daily"] = usage
        out["stones"] = _stones(html)
    except Exception as e:
        out["error"] = str(e)
    return out
