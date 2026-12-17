import re
import threading
import time

from .live import _fetch, _load_cookies, _text
from .util import (
    STATE_DIR,
    load_accounts,
    load_json,
    load_state,
    log,
    now_str,
    parse_bag_html,
    parse_pill_bag_html,
    parse_pill_forms_html,
    save_json,
)

BEAST_PILLS = {"青苌滋元丹", "聚财纳宝丹", "清霄凝露丹", "寻玑宝丹"}

MAJOR = {
    "炼体": 1, "炼气": 2, "筑基": 3, "开光": 4, "融合": 5, "心动": 6,
    "金丹": 7, "元婴": 8, "化神": 9, "炼虚": 10, "合体": 11, "大乘": 12, "渡劫": 13,
}
MAP_THRESHOLDS = ["炼体1层", "炼体4层", "炼体7层", "炼气1层", "筑基1层", "开光1层", "融合1层", "心动1层"]


def _lines(text):
    return [x.strip() for x in (text or "").split("\n") if x.strip()]


def _rank(realm):
    m = re.match(r"(炼体|炼气|筑基|开光|融合|心动|金丹|元婴|化神|炼虚|合体|大乘|渡劫)(\d+)层", realm or "")
    if not m:
        return -1
    return MAJOR[m.group(1)] * 100 + int(m.group(2))


def _parse_realm(text):
    lines = _lines(text)
    info = {}
    for i, line in enumerate(lines):
        if line == "境界" and i + 1 < len(lines):
            info["realm"] = lines[i + 1]
        if line == "灵气" and i + 1 < len(lines):
            m = re.match(r"([\d,]+)\s*/\s*([\d,]+)", lines[i + 1])
            if m:
                info["spirit"] = {"cur": int(m.group(1).replace(",", "")),
                                  "max": int(m.group(2).replace(",", ""))}
    return info


def _parse_stones(text):
    lines = _lines(text)
    for i, line in enumerate(lines):
        if line == "我的灵石" and i + 1 < len(lines):
            m = re.match(r"(\d+)", lines[i + 1])
            if m:
                return int(m.group(1))
    return None


def _parse_prices(text):
    lines = _lines(text)
    prices = {}
    for i, line in enumerate(lines):
        m = re.match(r"^持有\s*(\d+)", line)
        if not m:
            continue
        j = i - 1
        name = lines[j] if j >= 0 else ""
        for k in range(i + 1, min(i + 6, len(lines))):
            pm = re.match(r"^单价\s*(\d+)\s*灵石$", lines[k])
            if pm:
                price = int(pm.group(1))
                if name not in prices:
                    prices[name] = price
                break
    return prices


def _parse_recipes(text):
    recipes = {}
    pat = re.compile(r"([\u4e00-\u9fa5]+)\[丹方\]([\s\S]*?)(?=(?:[\u4e00-\u9fa5]+\[丹方\])|$)")
    for m in pat.finditer(text or ""):
        name = m.group(1)
        block = m.group(0)
        mats = re.search(r"材料：([^\n]+)", block)
        if not mats:
            continue
        lv = re.search(r"需丹炉 Lv\.(\d)", block)
        herbs = re.findall(r"([\u4e00-\u9fa5]+)\s*×\s*\d+", mats.group(1))
        recipes[name] = {"level": int(lv.group(1)) if lv else 0, "materials": herbs}
    return recipes


def _parse_market(text):
    recipes = []
    for m in re.finditer(r"([\u4e00-\u9fa5]+)\[丹方\]\n[^\n]*\n(\d+)\s*灵石\n材料：([^\n]+)\n购买丹方", text or ""):
        recipes.append({
            "name": m.group(1),
            "price": int(m.group(2)),
            "materials": re.findall(r"([\u4e00-\u9fa5]+)\s*×\s*\d+", m.group(3)),
        })
    furnaces = []
    for m in re.finditer(r"([\u4e00-\u9fa5]+)\nLv\.(\d)\n(\d+)\s*灵石\n购买丹炉", text or ""):
        furnaces.append({"name": m.group(1), "level": int(m.group(2)), "price": int(m.group(3))})
    return recipes, furnaces


def _parse_city(text):
    out = []
    for m in re.finditer(r"所需境界：([^\n]+)\n(\d+)\s*灵石\n传送", text or ""):
        out.append({"realm": m.group(1).strip(), "cost": int(m.group(2))})
    return out


def _next_map(realm, city):
    cur = _rank(realm)
    best = None
    for r in [c["realm"] for c in city] + MAP_THRESHOLDS:
        rk = _rank(r)
        if rk > cur and (best is None or rk < best[0]):
            best = (rk, r)
    return best[1] if best else None


def build_advice(acct, base_url):
    name = acct["name"]
    cookies = _load_cookies(name)
    if not cookies:
        return None
    try:
        final, realm_html = _fetch(base_url + "/realm", cookies)
        if "/login" in final:
            return {"at": now_str(), "needs_login": True}
        _, bag_html = _fetch(base_url + "/bag", cookies)
        _, market_html = _fetch(base_url + "/market?tab=sell", cookies)
        _, recipes_html = _fetch(base_url + "/pill?tab=recipe", cookies)
        _, beast_recipes_html = _fetch(base_url + "/pet?tab=recipe", cookies)
        _, city_html = _fetch(base_url + "/city", cookies)
    except Exception as e:
        return {"at": now_str(), "error": str(e)}

    realm_info = _parse_realm(_text(realm_html))
    bag_text = _text(bag_html)
    market_text = _text(market_html)
    bag = parse_bag_html(bag_html)
    pill_bag = parse_pill_bag_html(bag_html)
    pill_forms = parse_pill_forms_html(market_html)
    stones = _parse_stones(bag_text)
    prices = _parse_prices(market_text)
    recipes_text = _text(recipes_html)
    recipes = _parse_recipes(recipes_text)
    pm = re.search(r"第\s*\d+\s*/\s*(\d+)\s*页", recipes_text)
    for page in range(2, (int(pm.group(1)) if pm else 1) + 1):
        try:
            _, html = _fetch(base_url + f"/pill?tab=recipe&rpage={page}", cookies)
            recipes.update(_parse_recipes(_text(html)))
        except Exception as e:
            log.warning("丹方第 %s 页读取失败：%s", page, e)
    beast_recipes = _parse_recipes(_text(beast_recipes_html))
    purch_recipes, furnaces = _parse_market(market_text)
    city = _parse_city(_text(city_html))
    realm = realm_info.get("realm")
    next_map = _next_map(realm, city)
    pill_locked = _rank(realm) < (_rank(next_map) if next_map else 10**9)

    normal_herbs = bag.get("灵药", {})
    normal_seeds = bag.get("灵药种子", {})
    beast_herbs = bag.get("灵兽灵药", {})
    beast_seeds = bag.get("灵兽灵药种子", {})

    sell = []
    protected = set()

    def add_sell(section, item, held, keep_n, kind):
        if item in protected:
            return
        qty = max(0, held - keep_n)
        price = prices.get(item, 0)
        if qty > 0 and price > 0:
            sell.append({"section": section, "name": item, "held": held, "keep": keep_n,
                         "qty": qty, "price": price, "subtotal": qty * price, "kind": kind})

    st = load_state(name)
    area = (st.get("last_gather_start") or {}).get("area")
    gather_names = set()
    for rec in (st.get("gather_stats") or {}).get(area) or []:
        gather_names.update((rec.get("drops") or {}).keys())
    main = None
    for rname, rinfo in recipes.items():
        if rname in BEAST_PILLS:
            continue
        rmats = rinfo.get("materials") or []
        if rmats and all(
            normal_seeds.get(f"{rm}[种子]", 0) > 0 or rm in gather_names
            for rm in rmats
        ):
            main = rname
            break
    if not main:
        main = next((n for n in recipes if n not in BEAST_PILLS), None)
    mats = recipes[main]["materials"] if main else []
    prev_main = st.get("main_recipe_prev")
    bottleneck_name = None
    bottleneck = 0
    reserve = 5
    seed_keep = {}
    if mats:
        bottleneck_name = min(mats, key=lambda m: normal_herbs.get(m, 0))
        bottleneck = normal_herbs.get(bottleneck_name, 0)
        reserve = bottleneck + 10
        protected.add(bottleneck_name)
        for m in mats:
            add_sell("灵药", m, normal_herbs.get(m, 0), reserve, "主方药材")
        for m, c in normal_herbs.items():
            if m not in mats:
                add_sell("灵药", m, c, 5, "非主方药材（留5）")
        # 新版灵田按“主方可炼丹数最大化”种三味药材，主方每味种子都要保留
        for m in mats:
            seed_keep[f"{m}[种子]"] = 10
        if prev_main and prev_main in recipes:
            pm = recipes[prev_main].get("materials") or []
            for m in pm:
                seed_keep[f"{m}[种子]"] = 10
    else:
        for m, c in normal_herbs.items():
            add_sell("灵药", m, c, 5, "非主方药材（留5）")
        for s in normal_seeds:
            seed_keep[s] = 10

    for s, c in normal_seeds.items():
        k = seed_keep.get(s, 0)
        add_sell("灵药种子", s, c, k, "瓶颈种子（留10）" if k else "非瓶颈种子")

    beast_seed_keep = {}
    if beast_recipes:
        for rname, rinfo in beast_recipes.items():
            bmats = rinfo.get("materials") or []
            if not bmats:
                continue
            bn = min(bmats, key=lambda m: beast_herbs.get(m, 0))
            bres = beast_herbs.get(bn, 0) + 10
            protected.add(bn)
            for m in bmats:
                add_sell("灵兽灵药", m, beast_herbs.get(m, 0), bres, f"灵兽药材（{rname}）")
            for m in bmats:
                beast_seed_keep[f"{m}[种子]"] = 10
    else:
        for m, c in beast_herbs.items():
            add_sell("灵兽灵药", m, c, 5, "灵兽药材（无配方留5）")
        for s in beast_seeds:
            beast_seed_keep[s] = 10

    for s, c in beast_seeds.items():
        k = beast_seed_keep.get(s, 0)
        add_sell("灵兽灵药种子", s, c, k, "灵兽瓶颈种子（留10）" if k else "灵兽非瓶颈种子")

    protected_pills = set(BEAST_PILLS)
    if main:
        protected_pills.add(main)
    if prev_main:
        protected_pills.add(prev_main)
    m = re.search(r"突破所需丹药\s*\n\s*([\u4e00-\u9fa5]+)", _text(realm_html))
    if m:
        protected_pills.add(m.group(1).strip())
    for (name, wen), form in pill_forms.items():
        if name in protected_pills:
            continue
        held = int(pill_bag.get((name, wen), {}).get("held", 0) or 0)
        if held <= 0:
            continue
        qty = min(held, int(form.get("max") or held))
        price = int(form.get("price") or 0)
        if qty <= 0 or price <= 0:
            continue
        label = "无纹" if str(wen) == "0" else f"{wen}纹"
        sell.append({
            "section": form.get("section") or "丹药",
            "name": f"{name}·{label}",
            "bag_name": name,
            "pill_name": name,
            "wen": str(wen),
            "held": held,
            "keep": 0,
            "qty": qty,
            "price": price,
            "subtotal": qty * price,
            "kind": "丹药",
        })

    sell_total = sum(x["subtotal"] for x in sell)
    after_stones = (stones or 0) + sell_total

    bag_after = {}
    for section, items in bag.items():
        after = {}
        for item, count in items.items():
            sold = sum(x["qty"] for x in sell
                       if x["section"] == section and x.get("bag_name", x["name"]) == item)
            rem = count - sold
            if rem > 0:
                after[item] = rem
        if after:
            bag_after[section] = after

    target_recipe = None
    if purch_recipes:
        tr = min(purch_recipes, key=lambda x: x["price"])
        missing = [m for m in tr["materials"] if normal_herbs.get(m, 0) == 0]
        target_recipe = dict(tr)
        target_recipe["missing"] = missing
        target_recipe["gap_before"] = max(0, tr["price"] - (stones or 0))
        target_recipe["gap_after"] = max(0, tr["price"] - after_stones)
        target_recipe["affordable_after"] = after_stones >= tr["price"]

    target_furnace = None
    if furnaces:
        tf = min(furnaces, key=lambda x: x["price"])
        target_furnace = dict(tf)
        target_furnace["affordable_after"] = after_stones >= tf["price"]
        if bottleneck <= 0:
            target_furnace["verdict"] = f"暂缓：主丹方缺 {bottleneck_name or '关键药材'}"
        elif bottleneck < 5:
            target_furnace["verdict"] = f"暂缓：主丹方瓶颈 {bottleneck_name} 仅 {bottleneck}"
        elif after_stones >= tf["price"]:
            target_furnace["verdict"] = "可考虑增购，但优先购丹方"
        else:
            target_furnace["verdict"] = "灵石不足"

    notes = []
    if pill_locked:
        notes.append(f"保留突破丹、主方/上一主方与灵兽丹；其余丹药按纹出售（下一地图门槛 {next_map or '未知'}）")
    else:
        notes.append("保留突破丹、主方/上一主方与灵兽丹；其余丹药按纹出售")
    notes.append("灵田种子：主方/上一主方每味保留 10，灵兽每味保留 10")
    if prev_main:
        notes.append(f"上一主方 {prev_main} 作为次优先继续炼制；其每味种子同样保留 10")

    return {
        "at": now_str(),
        "needs_login": False,
        "realm": realm,
        "spirit": realm_info.get("spirit"),
        "next_map": next_map,
        "pill_locked": pill_locked,
        "main_recipe": main,
        "prev_main": prev_main,
        "recipes": {**recipes, **beast_recipes},
        "bottleneck": {"name": bottleneck_name, "count": bottleneck} if mats else None,
        "protected": sorted(protected),
        "seed_kept": sorted(seed_keep),
        "protected_pills": sorted(protected_pills),
        "beast_seed_kept": sorted(beast_seed_keep),
        "reserve": reserve,
        "stones": stones,
        "sell": sell,
        "sell_total": sell_total,
        "after_stones": after_stones,
        "bag_after": bag_after,
        "target_recipe": target_recipe,
        "target_furnace": target_furnace,
        "notes": notes,
    }


def poll_all_advice():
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
            data = build_advice(acct, base)
            if data is not None:
                save_json(STATE_DIR / f"advice-{acct['name']}.json", data)
                n += 1
        except Exception as e:
            log.warning("[%s] 建议生成失败：%s", acct["name"], e)
    return n


def start_advice_poller(interval=300):
    interval = max(60, int(interval))
    log.info("升级建议同步：每 %s 秒", interval)

    def loop():
        time.sleep(8)
        while True:
            try:
                poll_all_advice()
            except Exception as e:
                log.warning("建议线程异常：%s", e)
            time.sleep(interval)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t
