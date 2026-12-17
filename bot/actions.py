import math
import re
import time

from .util import (
    STATE_DIR,
    fmt_epoch,
    load_json,
    log,
    next_midnight_epoch,
    now_epoch,
    now_str,
    one_line,
    parse_bag_html,
    parse_cn_minutes,
    screenshot,
    today_str,
)


def _btn(page, pattern, scope=None):
    return (scope or page).get_by_role("button", name=re.compile(pattern))


def _first_enabled(locator):
    try:
        n = locator.count()
    except Exception:
        return None
    for i in range(n):
        el = locator.nth(i)
        try:
            if el.is_visible() and el.is_enabled():
                return el
        except Exception:
            continue
    return None


def _click_first(page, pattern, scope=None):
    el = _first_enabled(_btn(page, pattern, scope))
    if not el:
        return False
    try:
        el.click()
        return True
    except Exception as e:
        log.warning("点击 [%s] 失败：%s", pattern, e)
        return False


def _confirm_any(page):
    for pat in (r"确定", r"确认", r"好的"):
        if _click_first(page, pat):
            return True
    return False


def _set_due(state, key, epoch):
    state.setdefault("next_due", {})[key] = float(epoch)


def _get_due(state, key):
    try:
        return float(state.get("next_due", {}).get(key) or 0)
    except Exception:
        return 0.0


# ---------------- 签到 ----------------


def do_signin(b, cfg, state):
    _set_due(state, "signin", next_midnight_epoch())
    if state.get("last_signin_date") == today_str():
        return "今日已签到（记录）"
    b.goto("/signin")
    text = b.body()
    if "今日已签到" in text:
        state["last_signin_date"] = today_str()
        return "今日已签到"
    if _click_first(b.page, r"签到领取"):
        b.page.wait_for_timeout(1800)
        m = re.search(r"签到成功[^\n]*", b.body())
        msg = m.group(0) if m else "已点击签到"
        state["last_signin_date"] = today_str()
        return msg
    log.warning("签到页未找到签到按钮：%s", one_line(text, 150))
    _set_due(state, "signin", now_epoch() + 1800)
    return "未找到签到按钮（30 分钟后重试）"


# ---------------- 采药 ----------------


def _gather_state(b):
    text = b.body()
    m = re.search(r"已挂时长\s*\n?\s*([^\n]+)", text)
    minutes = parse_cn_minutes(m.group(1)) if m else None
    area = None
    m2 = re.search(r"([\u4e00-\u9fa5]+)\s*·\s*([\u4e00-\u9fa5]+)", text)
    if m2:
        area = m2.group(0)
    return text, minutes, area


def _parse_area_herbs(text):
    lines = [x.strip() for x in (text or "").split("\n") if x.strip()]
    try:
        i = lines.index("灵药")
        j = lines.index("灵药种子", i + 1)
    except ValueError:
        return []
    herbs = [x for x in lines[i + 1:j] if x]
    return herbs if len(herbs) <= 8 else []


def _area_recipe(herbs, recipes):
    hs = set(herbs or [])
    if not hs:
        return None
    for name, info in recipes.items():
        mats = info.get("materials") or []
        if mats and all(m in hs for m in mats):
            return name
    return None


def _gather_areas(page):
    data = page.evaluate(
        """() => {
        const out = [];
        for (const b of document.querySelectorAll('button')) {
            if ((b.innerText || '').trim() !== '开始采药') continue;
            let p = b;
            for (let i = 0; i < 6 && p; i++) {
                if (p.querySelector && p.querySelector('h2')) break;
                p = p.parentElement;
            }
            const h = p && p.querySelector ? p.querySelector('h2') : null;
            out.push({
                area: h ? (h.innerText || '').trim() : '',
                enabled: !b.disabled,
                text: p ? (p.innerText || '') : ''
            });
        }
        return out;
        }"""
    )
    buttons = page.get_by_role("button", name="开始采药")
    out = []
    for i, d in enumerate(data):
        out.append({
            "idx": i,
            "area": d.get("area") or f"#{i + 1}",
            "enabled": bool(d.get("enabled")),
            "herbs": _parse_area_herbs(d.get("text") or ""),
        })
    return buttons, out


def _start_gather(b, state, cap, margin, current_area=None, force_recipes=False):
    recipes = None
    if not force_recipes:
        try:
            name = (b.account or {}).get("name") or (b.account or {}).get("account")
            p = STATE_DIR / f"advice-{name}.json"
            if p.exists() and (time.time() - p.stat().st_mtime) < 900:
                cached = load_json(p, {}) or {}
                r = cached.get("recipes")
                if isinstance(r, dict) and r:
                    recipes = r
        except Exception:
            recipes = None
    if not recipes:
        try:
            recipes = _parse_recipes(b)
        except Exception:
            recipes = {}
        b.goto("/wild", wait_ms=1200)
    elif "/wild" not in (b.page.url or ""):
        b.goto("/wild", wait_ms=1200)
    buttons, areas = _gather_areas(b.page)
    enabled = [a for a in areas if a["enabled"]]
    if not enabled:
        screenshot(b.page, "gather-no-area")
        _set_due(state, "gather", now_epoch() + 1800)
        return None
    latest = enabled[-1]
    useful = []
    for a in enabled:
        matched = _area_recipe(a.get("herbs") or [], recipes)
        if matched:
            useful.append((a, matched))
    if useful:
        chosen, matched = useful[-1]
        if chosen["idx"] != latest["idx"]:
            log.info("采药：最新地图「%s」未匹配已学丹方，改挂「%s」（丹方：%s）",
                     latest["area"], chosen["area"], matched)
        else:
            log.info("采药：使用最新地图「%s」（丹方：%s）", chosen["area"], matched)
    elif any(a.get("herbs") for a in enabled):
        pref = next((a for a in enabled if current_area and a["area"] == current_area), None)
        chosen = pref or enabled[0]
        log.info("采药：没有已学丹方对应的地图，回退到「%s」", chosen["area"])
    else:
        chosen = latest
        log.warning("采药：无法解析地图药材，按最新地图「%s」", chosen["area"])
    try:
        buttons.nth(chosen["idx"]).click()
    except Exception as e:
        screenshot(b.page, "gather-click-fail")
        log.warning("点击开始采药失败：%s", e)
        _set_due(state, "gather", now_epoch() + 1800)
        return None
    b.page.wait_for_timeout(2200)
    if "采药中" not in b.body():
        screenshot(b.page, "gather-start-fail")
        _set_due(state, "gather", now_epoch() + 1800)
        return None
    state["last_gather_start"] = {"at": now_str(), "area": chosen["area"]}
    due = now_epoch() + max(60, (cap - margin) * 60)
    _set_due(state, "gather", due)
    return f"已在「{chosen['area']}」开始采药，预计 {fmt_epoch(due)} 结算"


def _parse_gather_drops(text):
    drops = {}
    for m in re.finditer(r"([\u4e00-\u9fa5]+)\s*×\s*(\d+)", text or ""):
        name = m.group(1)
        if "种子" in name:
            continue
        drops[name] = drops.get(name, 0) + int(m.group(2))
    return drops


def _record_gather_stats(state, area, text):
    drops = _parse_gather_drops(text)
    if not area or not drops:
        return
    gs = state.setdefault("gather_stats", {}).setdefault(area, [])
    gs.append({"at": now_str(), "drops": drops})
    state["gather_stats"][area] = gs[-5:]
    log.info("采药统计：%s → %s", area, drops)


def _expected_gather(state, materials):
    """以下一次采药结算为窗口，预测三味材料产出；无数据时用“最后一位较少”的先验。"""
    area = (state.get("last_gather_start") or {}).get("area")
    stats = (state.get("gather_stats") or {}).get(area) or []
    exp = {}
    if stats:
        n = len(stats)
        for s in stats:
            for h, c in (s.get("drops") or {}).items():
                exp[h] = exp.get(h, 0) + c / n
    if stats and any(m in exp for m in materials):
        return {m: exp.get(m, 0) for m in materials}
    out = {}
    for i, m in enumerate(materials):
        out[m] = 4 if i == len(materials) - 1 else 8
    return out


def do_gather(b, cfg, state):
    cap = int(cfg.get("cap_hours", 6)) * 60
    margin = int(cfg.get("restart_margin_minutes", 2))
    b.goto("/wild")
    text, minutes, area = _gather_state(b)
    current_area = area.split("·")[-1].strip() if area else None

    if "采药中" in text:
        remaining = cap - (minutes or 0)
        if remaining > margin:
            due = now_epoch() + (remaining - margin) * 60
            _set_due(state, "gather", due)
            log.info("采药进行中（%s，约 %s 分钟），已排程 %s 结算",
                     area or "未知地点", minutes, fmt_epoch(due))
            return f"挂机中：约 {minutes} 分钟 / 上限 {cap}，{fmt_epoch(due)} 再结算"
        if not _click_first(b.page, r"结束挂机"):
            screenshot(b.page, "gather-end-fail")
            _set_due(state, "gather", now_epoch() + 1800)
            return "到达上限但未找到「结束挂机」"
        b.page.wait_for_timeout(2200)
        m = re.search(r"本次采药[^\n]*", b.body())
        settle = m.group(0) if m else "已结束挂机"
        log.info("采药结算：%s", settle)
        state["last_gather_settle"] = {"at": now_str(), "msg": settle}
        _record_gather_stats(state, current_area, settle)
        ad = _get_due(state, "alchemy")
        _set_due(state, "alchemy", min(ad, now_epoch() + 90) if ad else now_epoch() + 90)

    msg = _start_gather(b, state, cap, margin, current_area)
    return msg or "开始采药失败"


def force_switch_gather(b, cfg, state):
    """立即结算当前采药，并切到已学丹方对应的最新地图（用于境界提升/换新丹方后手动 sync）。"""
    cap = int(cfg.get("cap_hours", 6)) * 60
    margin = int(cfg.get("restart_margin_minutes", 2))
    b.goto("/wild")
    text = b.body()
    current_area = None
    m2 = re.search(r"([\u4e00-\u9fa5]+)\s*·\s*([\u4e00-\u9fa5]+)", text)
    if m2:
        current_area = m2.group(2)
    if "采药中" in text:
        if not _click_first(b.page, r"结束挂机"):
            return "未找到「结束挂机」，无法切换地图"
        b.page.wait_for_timeout(2200)
        m = re.search(r"本次采药[^\n]*", b.body())
        settle = m.group(0) if m else ""
        log.info("采药结算（切换地图）：%s", settle or "已结束")
        _record_gather_stats(state, current_area, settle)
        ad = _get_due(state, "alchemy")
        _set_due(state, "alchemy", min(ad, now_epoch() + 90) if ad else now_epoch() + 90)
    return _start_gather(b, state, cap, margin, current_area, force_recipes=True) or "切换地图失败"


# ---------------- 炼丹 ----------------


def _batch_dialog(page):
    if _click_first(page, r"全选|全部选择"):
        page.wait_for_timeout(400)
    boxes = page.get_by_role("checkbox")
    for i in range(boxes.count()):
        cb = boxes.nth(i)
        try:
            if cb.is_visible() and cb.is_enabled() and not cb.is_checked():
                cb.check()
        except Exception:
            pass
    for pat in (r"开始炼制", r"批量炼制", r"开炉", r"确定", r"确认"):
        if _click_first(page, pat):
            page.wait_for_timeout(2200)
            return True
    return False


FURNACE_MARKERS = (
    "空闲丹炉", "可收丹", "批量收丹", "批量炼丹", "正在炼制", "已可收取", "开炉", "收丹",
)


def _furnace_view(b, fpage=None):
    """打开丹炉页并等炼炉区域真正渲染，避免 Alpine 未初始化时读到丹方页。"""
    suffix = f"&fpage={fpage}" if fpage else ""
    b.goto("/pill?tab=furnace" + suffix)
    page = b.page
    try:
        visible = page.evaluate(
            """() => {
                const s = document.querySelector('#pill-furnace-section');
                if (!s) return false;
                return getComputedStyle(s).display !== 'none'
                    && s.getBoundingClientRect().height > 0;
            }"""
        )
        if not visible:
            tab = page.get_by_text("我的丹炉", exact=True)
            if tab.count():
                tab.first.click()
                page.wait_for_timeout(800)
    except Exception:
        pass
    try:
        page.wait_for_function(
            """() => {
                const s = document.querySelector('#pill-furnace-section');
                if (!s || !s.getBoundingClientRect().height) return false;
                return /空闲丹炉|可收丹|批量收丹|批量炼丹|正在炼制|已可收取|开炉|收丹/.test(s.innerText || '');
            }""",
            timeout=8000,
        )
    except Exception:
        log.warning("丹炉页渲染等待超时，按当前内容继续")
    return page


def _furnace_page_count(page):
    try:
        hrefs = page.eval_on_selector_all(
            "a[href*='fpage=']",
            "els => els.map(e => e.getAttribute('href') || '')",
        )
    except Exception:
        return 1
    n = 1
    for h in hrefs:
        if "tab=furnace" in h:
            m = re.search(r"fpage=(\d+)", h)
            if m:
                n = max(n, int(m.group(1)))
    return n


def _handle_furnace(b, href, cfg):
    """返回 (collected, started, note)。"""
    b.goto(href)
    page = b.page
    collected = started = False
    notes = []

    if _click_first(page, r"收丹|收取|领取"):
        page.wait_for_timeout(2000)
        m = re.search(r"(收取|收丹)[^\n]*", b.body())
        collected = True
        notes.append(m.group(0) if m else "收丹")
        log.info("炼丹：%s", notes[-1])

    if cfg.get("use_batch", True):
        if _click_first(page, r"批量炼丹|批量开炉"):
            page.wait_for_timeout(1200)
            if _batch_dialog(page):
                started = True
                notes.append("批量炼丹")
                log.info("炼丹：已批量开炉")
        else:
            if _click_first(page, r"^开炉$"):
                page.wait_for_timeout(2000)
                t = b.body()
                if "灵药不足" in t:
                    m = re.search(r"灵药不足[^\n]*", t)
                    notes.append(m.group(0) if m else "灵药不足")
                    log.info("炼丹：%s", notes[-1])
                else:
                    started = True
                    notes.append("开炉")
                    log.info("炼丹：已开炉")
            else:
                notes.append("无可操作按钮")
    return collected, started, "、".join(notes)


def _parse_recipes(b):
    """解析普通丹方与灵兽丹方的等级/材料。返回 {名称: {level, materials}}。"""
    recipes = {}

    def parse_page(t):
        pat = re.compile(
            r"([\u4e00-\u9fa5]+)\[丹方\]([\s\S]*?)(?=(?:[\u4e00-\u9fa5]+\[丹方\])|$)"
        )
        for m in pat.finditer(t or ""):
            name = m.group(1)
            chunk = m.group(0)
            lv = re.search(r"需丹炉 Lv\.(\d)", chunk)
            mats = re.search(r"材料：([^\n]+)", chunk)
            if not mats:
                continue
            herbs = [_norm_text(x) for x in re.findall(r"([\u4e00-\u9fa5]+)\s*×\s*\d+", mats.group(1))]
            recipes[name] = {
                "level": int(lv.group(1)) if lv else 0,
                "materials": herbs,
            }

    def load_all(base_url):
        b.goto(base_url)
        body = b.body()
        parse_page(body)
        m = re.search(r"第\s*\d+\s*/\s*(\d+)\s*页", body)
        pages = int(m.group(1)) if m else 1
        sep = "&" if "?" in base_url else "?"
        for p in range(2, pages + 1):
            b.goto(f"{base_url}{sep}rpage={p}")
            parse_page(b.body())

    load_all("/pill?tab=recipe")
    load_all("/pet?tab=recipe")
    return recipes


def _bag_sections(b):
    """解析储物各类别：丹药/灵药/种子/灵兽丹药/灵兽灵药/灵兽种子。"""
    b.goto("/bag")
    return parse_bag_html(b.page.content())


def _herb_counts(b):
    """从储物解析灵药/灵兽灵药持有量。"""
    s = _bag_sections(b)
    counts = {}
    counts.update(s.get("灵药", {}))
    counts.update(s.get("灵兽灵药", {}))
    return counts


def _pick_recipe(option_texts, recipes, counts, priority):
    """按优先级挑选当前材料可炼的丹方；返回 (index, name, materials) 或 None。"""
    best = None
    for idx, text in enumerate(option_texts):
        if text.strip() == "不炼":
            continue
        m = re.search(r"([\u4e00-\u9fa5]+)\[丹方\]", text)
        if not m:
            continue
        name = m.group(1)
        info = recipes.get(name)
        if not info or not info["materials"]:
            continue
        if all(counts.get(h, 0) >= 1 for h in info["materials"]):
            rank = priority.index(name) if name in priority else 999
            if best is None or rank < best[0]:
                best = (rank, idx, name, info["materials"])
    return None if best is None else (best[1], best[2], best[3])


def _uniform_craft_once(b, recipe_name, count):
    """统一设置开炉。返回 ok / no_recipe / no_furnace / no_material / error。"""
    try:
        b.goto("/pill/batch")
        page = b.page
        page.wait_for_selector("#uniform-pill-recipe", state="visible", timeout=8000)
    except Exception:
        return "error"
    try:
        tab = page.get_by_role("button", name=re.compile("^统一设置$"))
        if tab.count() and tab.first.is_visible():
            tab.first.click()
            page.wait_for_timeout(300)
    except Exception:
        pass
    sel = page.locator("#uniform-pill-recipe")
    opts = sel.locator("option")
    value = None
    for j in range(opts.count()):
        try:
            txt = opts.nth(j).inner_text()
        except Exception:
            continue
        if recipe_name in txt and "请选择" not in txt:
            value = opts.nth(j).get_attribute("value")
            break
    if value is None:
        _click_first(page, r"关闭")
        return "no_recipe"
    try:
        sel.select_option(value=value)
        page.wait_for_timeout(400)
        inp = page.locator("#uniform-pill-count")
        if inp.count():
            inp.fill(str(count))
            page.wait_for_timeout(300)
        btn = page.locator('button[type="submit"][form="pill-all-form"]').first

        def ready():
            return btn.count() and btn.is_visible() and btn.is_enabled()

        for _ in range(20):
            if ready():
                break
            page.wait_for_timeout(200)
        if not ready() and count > 1:
            # VIP 多炼一颗但材料只够 1 颗时，回退到每炉 1 颗
            try:
                inp.fill("1")
                page.wait_for_timeout(400)
            except Exception:
                pass
            for _ in range(20):
                if ready():
                    break
                page.wait_for_timeout(200)
        if not ready():
            text = ""
            try:
                text = btn.inner_text()
            except Exception:
                pass
            _click_first(page, r"关闭")
            if "没有可用丹炉" in text:
                return "no_furnace"
            if "灵药不足" in text:
                return "no_material"
            return "error"
        btn.click()
        page.wait_for_timeout(2500)
        return "ok"
    except Exception as e:
        log.warning("统一炼丹提交失败（%s）：%s", recipe_name, e)
        _click_first(page, r"关闭")
        return "error"


def _batch_craft(b, cfg, state):
    """统一设置炼丹：按优先级逐种丹方开满所有空闲丹炉，材料不足由服务端截断。"""
    recipes = _parse_recipes(b)

    main = next(iter(recipes), None)
    if main:
        prev = state.get("main_recipe")
        if main != prev:
            log.info("主丹方检测：%s → %s（Lv.%s）", prev or "-", main,
                     recipes[main].get("level"))
            if prev:
                state["main_recipe_prev"] = prev
            state["main_recipe"] = main

    priority = []
    if main:
        priority.append(main)
    prev_main = state.get("main_recipe_prev")
    if prev_main and prev_main not in priority:
        priority.append(prev_main)
    for p in (cfg.get("recipe_priority") or []):
        name = p.replace("[丹方]", "")
        if name not in priority:
            priority.append(name)
    for name in recipes:
        if name not in priority:
            priority.append(name)

    try:
        per_furnace = max(1, int(cfg.get("count", 1) or 1))
    except Exception:
        per_furnace = 1

    picked_all = []
    tried = set()
    attempts = {}
    transient = False
    for _ in range(30):
        _furnace_view(b)
        m = re.search(r"空闲丹炉\s*(\d+)", b.body())
        idle = int(m.group(1)) if m else 0
        if idle <= 0:
            break

        counts = _herb_counts(b)
        recipe = None
        for name in priority:
            if name in tried:
                continue
            info = recipes.get(name)
            if not info or not info.get("materials"):
                continue
            if all(counts.get(h, 0) >= 1 for h in info["materials"]):
                recipe = name
                break
        if not recipe:
            break

        status = _uniform_craft_once(b, recipe, per_furnace)
        if status in ("no_recipe", "no_furnace", "no_material"):
            tried.add(recipe)
            if status == "no_furnace":
                log.info("统一炼丹：%s 材料可用，但没有等级满足的空闲丹炉", recipe)
            continue
        if status == "error":
            attempts[recipe] = attempts.get(recipe, 0) + 1
            transient = True
            log.info("统一炼丹：%s 开炉界面异常，重试（%s/2）", recipe, attempts[recipe])
            if attempts[recipe] >= 2:
                tried.add(recipe)
            continue

        _furnace_view(b)
        m2 = re.search(r"空闲丹炉\s*(\d+)", b.body())
        idle2 = int(m2.group(1)) if m2 else 0
        started = max(0, idle - idle2)
        if started <= 0:
            attempts[recipe] = attempts.get(recipe, 0) + 1
            transient = True
            log.info("统一炼丹：%s 点击开炉后空闲炉未减少，重试（%s/2）", recipe, attempts[recipe])
            if attempts[recipe] >= 2:
                tried.add(recipe)
            continue
        log.info("统一炼丹：%s 开炉 %s 个（每炉 %s 颗）", recipe, started, per_furnace)
        picked_all.append(f"{recipe}×{started}" if started > 1 else recipe)
    return picked_all, transient


def do_alchemy(b, cfg, state):
    now = now_epoch()
    cycle = int(cfg.get("cycle_minutes", 30))
    page = _furnace_view(b)
    notes = []

    # 1) 批量收丹
    if re.search(r"批量收丹", b.body()):
        if _click_first(page, r"批量收丹"):
            page.wait_for_timeout(2200)
            m = re.search(r"(收取|收丹)[^\n]*", b.body())
            notes.append(m.group(0) if m else "批量收丹")
            log.info("炼丹：%s", notes[-1])

    # 2) 批量炼丹（仅当批量按钮存在时执行，避免盲目开炉浪费材料）
    started = False
    has_batch = "批量炼丹" in b.body()
    if cfg.get("use_batch", True) and has_batch:
        picked, transient = _batch_craft(b, cfg, state)
        if picked:
            started = True
            notes.append("批量开炉：" + "、".join(picked))
        elif transient:
            notes.append("炼丹开炉界面异常，稍后重试")
        else:
            notes.append("材料不足或无等级匹配的空闲丹炉，未开炉")
    elif not has_batch:
        links = page.locator("a[href*='/pill/furnace/']")
        hrefs = []
        for i in range(links.count()):
            h = links.nth(i).get_attribute("href")
            if h and h not in hrefs:
                hrefs.append(h)
        for href in hrefs[:4]:
            try:
                collected, st, note = _handle_furnace(b, href, cfg)
                started = started or st
                if note:
                    notes.append(f"{href.split('/')[-1]}: {note}")
            except Exception as e:
                log.warning("丹炉 %s 处理异常：%s", href, e)
                screenshot(page, "alchemy-error")

    # 按最早一炉的剩余时间排程（遍历所有丹炉分页，避免第 2 页被漏算）
    now2 = now_epoch()
    idle_h = float(cfg.get("idle_recheck_hours", 6) or 6)
    try:
        _furnace_view(b)
        pages = _furnace_page_count(b.page)
        rem = []
        ready = False
        brewing = False
        seen = False
        for p in range(1, pages + 1):
            if p > 1:
                _furnace_view(b, p)
            t = b.body()
            rem += [int(x) for x in re.findall(r"(\d+)\s*分钟后完成", t)]
            ready = ready or "已可收取" in t or "批量收丹" in t
            brewing = brewing or "正在炼制" in t
            seen = seen or any(m in t for m in FURNACE_MARKERS)
        if rem:
            due = now2 + min(rem) * 60 + 45
        elif ready:
            due = now2 + 60
        elif brewing:
            due = now2 + 120
        elif started:
            due = now2 + cycle * 60 + 60
        elif transient:
            due = now2 + 300
            notes.append("炼丹操作失败，5 分钟后重试")
        elif not seen:
            due = now2 + 300
            notes.append("丹炉页未识别，5 分钟后重试")
            log.warning("炼丹：丹炉页状态未识别，5 分钟后重试（页数 %s）", pages)
        else:
            due = now2 + idle_h * 3600
            notes.append("无材料可炼或无等级匹配的空闲丹炉：等待灵田收获/采药结算/灵兽结算后再试")
    except Exception:
        due = now2 + cycle * 60
    _set_due(state, "alchemy", due)
    state["last_alchemy_at"] = now_str()
    if not notes:
        notes.append("丹炉均处于忙碌/无材料状态")
    msg = "；".join(notes)
    log.info("炼丹：%s；下次 %s", msg, fmt_epoch(due))
    return msg


# ---------------- 灵田 ----------------

BEAST_RECIPES = ("青苌滋元丹", "清霄凝露丹", "聚财纳宝丹", "寻玑宝丹")


def _plot_pages(b):
    try:
        b.goto("/plot", wait_ms=800)
        m = re.search(r"第\s*\d+\s*/\s*(\d+)\s*页", b.body())
        return max(1, int(m.group(1))) if m else 1
    except Exception:
        return 1


def _plot_state(b):
    """逐页统计灵田：空田、在田作物、最早/最晚成熟分钟、成熟未收、生长中。"""
    pages = _plot_pages(b)
    empty_total = 0
    in_flight = {}
    min_mins = None
    max_mins = None
    mature_total = 0
    growing_total = 0
    for p in range(1, pages + 1):
        b.goto(f"/plot?page={p}", wait_ms=1000)
        page = b.page
        try:
            buttons = page.get_by_role("button", name="选择种子")
            for i in range(buttons.count()):
                try:
                    if buttons.nth(i).is_visible() and buttons.nth(i).is_enabled():
                        empty_total += 1
                except Exception:
                    pass
        except Exception:
            pass
        text = b.body()
        for block in re.split(r"灵田\s*#\d+", text)[1:]:
            m = re.search(r"([\u4e00-\u9fa5]+)\s*×\s*(\d+)", block)
            if m and "种子" not in m.group(1):
                name = _norm_text(m.group(1))
                in_flight[name] = in_flight.get(name, 0) + int(m.group(2))
            mm = re.search(r"([^\n]{1,20}?)后\s*成熟", block)
            if mm:
                mins = parse_cn_minutes(mm.group(1))
                if mins > 0:
                    growing_total += 1
                    if min_mins is None or mins < min_mins:
                        min_mins = mins
                    if max_mins is None or mins > max_mins:
                        max_mins = mins
            elif m and re.search(r"成熟|可收获", block):
                mature_total += 1
    return {
        "empty": empty_total,
        "in_flight": in_flight,
        "min_mins": min_mins,
        "max_mins": max_mins,
        "mature": mature_total,
        "growing": growing_total,
    }


def _visible_text_click(page, text):
    try:
        loc = page.get_by_text(text, exact=True)
        for i in range(loc.count()):
            el = loc.nth(i)
            if el.is_visible():
                el.click()
                return True
    except Exception:
        pass
    return False


def _harvest_page(page):
    n = 0
    for _ in range(12):
        btn = _first_enabled(_btn(page, r"收获|采收|采摘"))
        if not btn:
            page.wait_for_timeout(1200)
            btn = _first_enabled(_btn(page, r"收获|采收|采摘"))
            if not btn:
                break
        try:
            btn.click()
        except Exception as e:
            log.warning("灵田：点击收获失败：%s", e)
            page.wait_for_timeout(1200)
            continue
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        page.wait_for_timeout(1800)
        n += 1
    return n


def _harvest_all(b):
    """批量收获优先（一次可收全部成熟），未清空时逐块兜底。"""
    pages = _plot_pages(b)
    batch_clicks = 0
    per_plot = 0
    for p in range(1, pages + 1):
        b.goto(f"/plot?page={p}", wait_ms=1000)
        page = b.page
        if "可收获" not in b.body():
            continue
        batch = _first_enabled(_btn(page, r"批量收获|一键收获|全部收获|批量收取|收取全部"))
        if batch:
            try:
                batch.click()
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=10000)
                except Exception:
                    pass
                page.wait_for_timeout(1800)
                batch_clicks += 1
                log.info("灵田：第 %s 页已点击批量收获", p)
            except Exception as e:
                log.warning("灵田：第 %s 页批量收获失败：%s", p, e)
        elif _visible_text_click(page, "批量收获"):
            page.wait_for_timeout(1800)
            batch_clicks += 1
        if "可收获" in b.body():
            n = _harvest_page(page)
            if n:
                per_plot += n
                log.info("灵田：第 %s 页逐块收获 %s 次", p, n)
    return batch_clicks, per_plot


def _norm_text(s):
    return re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", s or "")


def _uniform_plant_round(b, page, modal, seed, before_empty, plot_count=1):
    """统一设置：一种种子一次种满全部空田。返回本轮统计，None 表示不可用。"""
    try:
        tab = modal.get_by_role("button", name=re.compile("^统一设置$"))
        if tab.count() and tab.first.is_visible():
            tab.first.click()
            page.wait_for_timeout(300)
    except Exception:
        pass
    sel = modal.locator("select#uniform-seed")
    if sel.count() == 0:
        return None
    opts = sel.locator("option")
    oi = None
    for j in range(opts.count()):
        try:
            if _norm_text(seed) in _norm_text(opts.nth(j).inner_text()):
                oi = j
                break
        except Exception:
            continue
    if oi is None:
        return None
    try:
        sel.select_option(index=oi)
        page.wait_for_timeout(400)
        inp = modal.locator("#uniform-count")
        if inp.count():
            inp.fill(str(plot_count))
            page.wait_for_timeout(300)
        form = page.locator("form#plot-all-form")
        if form.count() == 0:
            form = page.locator('form[action="/plot/plant-all"]')
        if form.count() == 0:
            return None
        form.evaluate("f => f.requestSubmit()")
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        page.wait_for_timeout(1500)
    except Exception as e:
        log.warning("灵田：统一设置提交失败：%s", e)
        return None
    st = _plot_state(b)
    planted = max(0, before_empty - st["empty"])
    log.info("灵田：统一设置 %s ×%s 块（空田 %s→%s）", seed, planted, before_empty, st["empty"])
    return {seed: planted} if planted > 0 else {}


def _custom_plant_round(b, page, modal, total_empty, plan, fallbacks, mtxt="", plot_count=1):
    """逐块设置：单次最多 10 块，给每块地分别选种。"""
    if not _click_first(page, r"展开逐块设置|逐块设置"):
        _visible_text_click(page, "逐块设置")
    page.wait_for_timeout(600)
    form = modal.locator('form[action="/plot/plant-batch"]')
    selects = form.locator("select")
    if selects.count() == 0:
        selects = modal.locator("select")
    n_sel = min(selects.count(), total_empty, 10)
    try:
        tag = "farm_batch_page"
        screenshot(page, tag)
        (STATE_DIR / (tag + ".html")).write_text(page.content(), encoding="utf-8")
    except Exception as e:
        log.warning("灵田：保存批量页失败：%s", e)
    queue = list(plan)
    counts = {}
    assigned = 0
    for i in range(n_sel):
        tries = []
        if queue:
            tries.append(queue[0])
        for f in fallbacks:
            if f not in tries:
                tries.append(f)
        sel = selects.nth(i)
        chosen = None
        for cand in tries:
            opts = sel.locator("option")
            oi = None
            for j in range(opts.count()):
                try:
                    if _norm_text(cand) in _norm_text(opts.nth(j).inner_text()):
                        oi = j
                        break
                except Exception:
                    continue
            if oi is not None:
                try:
                    sel.select_option(index=oi)
                    chosen = cand
                    break
                except Exception as e:
                    log.warning("灵田：批量选种失败：%s", e)
        if not chosen:
            continue
        count_input = form.locator('input[name="count"]').nth(i)
        if count_input.count():
            try:
                count_input.fill(str(plot_count))
            except Exception:
                pass
        if queue and chosen == queue[0]:
            queue.pop(0)
        counts[chosen] = counts.get(chosen, 0) + 1
        assigned += 1
    log.info("灵田：批量选种 %s/%s 行（空田 %s）", assigned, n_sel, total_empty)
    if assigned == 0:
        log.warning("灵田：批量选种 0 行（计划 %s）", plan[:10])
        _click_first(page, r"关闭")
        return None
    page.wait_for_timeout(500)
    try:
        form.evaluate("f => f.requestSubmit()")
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        page.wait_for_timeout(1500)
        log.info("灵田：批量种植提交 %s 块（本轮空田 %s）", assigned, total_empty)
    except Exception as e:
        log.warning("灵田：批量种植提交失败：%s", e)
        return None
    return counts


def _batch_plant_round(b, plan, fallbacks, plot_count=1):
    """一次批量种植：单一计划种子走统一设置，多种子走逐块设置。"""
    try:
        b.goto("/plot/batch", wait_ms=1200)
        page = b.page
        page.wait_for_selector(
            "form#plot-all-form, form[action='/plot/plant-all'], form[action='/plot/plant-batch']",
            state="attached",
            timeout=8000,
        )
    except Exception:
        log.warning("灵田：批量种植页未加载出表单")
    page = b.page
    try:
        mtxt = page.inner_text("body")
    except Exception:
        mtxt = ""
    m = re.search(r"空闲灵田共\s*(\d+)\s*块", mtxt)
    total_empty = int(m.group(1)) if m else _plot_state(b)["empty"]
    if total_empty <= 0:
        return {}
    try:
        tag = "farm_batch_page"
        screenshot(page, tag)
        (STATE_DIR / (tag + ".html")).write_text(page.content(), encoding="utf-8")
        log.info("灵田：批量种植页：%s", one_line(mtxt)[:220])
    except Exception as e:
        log.warning("灵田：保存批量页失败：%s", e)

    if plan and len(set(plan)) == 1 and len(plan) >= total_empty:
        got = _uniform_plant_round(b, page, page, plan[0], total_empty, plot_count)
        if got is not None:
            return got
        try:
            b.goto("/plot/batch", wait_ms=1200)
            page = b.page
            page.wait_for_selector("form#plot-all-form, form[action='/plot/plant-batch']", state="attached", timeout=5000)
        except Exception:
            return None
    return _custom_plant_round(b, page, page, total_empty, plan, fallbacks, mtxt, plot_count)


def _farm_plant_rounds(b, cfg, state, limit):
    """循环「批量种植」直到空田种完（每次最多 10 块），最后逐块兜底。"""
    counts = {}
    prev_empty = None
    for _ in range(6):
        st = _plot_state(b)
        empty = st["empty"]
        if empty <= 0:
            break
        if prev_empty is not None and empty >= prev_empty:
            # 页面可能尚未刷新，等一次再读；仍不减少才转逐块兜底
            b.page.wait_for_timeout(1500)
            st = _plot_state(b)
            empty = st["empty"]
            if empty >= prev_empty:
                log.warning("灵田：批量种植后空田未减少（%s），转逐块兜底", empty)
                break
        prev_empty = empty
        plan, fallbacks = _farm_plan(b, cfg, state, empty, st["in_flight"])
        if not plan and not fallbacks:
            log.info("灵田：没有可用种子，剩余 %s 块空田", empty)
            break
        got = _batch_plant_round(b, plan, fallbacks, int(cfg.get("plant_count", 1) or 1))
        if got is None:
            log.warning("灵田：批量种植失败，转逐块兜底")
            break
        for k, v in got.items():
            counts[k] = counts.get(k, 0) + v
    st = _plot_state(b)
    if st["empty"] > 0:
        plan, fb = _farm_plan(b, cfg, state, st["empty"], st["in_flight"])
        if plan or fb:
            more = _plant_pages(b, plan, fb, st["empty"], limit)
            for k, v in more.items():
                counts[k] = counts.get(k, 0) + v
    return counts


def _plant_pages(b, plan, fallbacks, empty, limit):
    """逐块播种（兜底方案）。"""
    pages = _plot_pages(b)
    queue = list(plan)
    planted = {}
    for p in range(1, pages + 1):
        b.goto(f"/plot?page={p}", wait_ms=1000)
        page = b.page
        for _ in range(min(limit, empty)):
            sel = _first_enabled(_btn(page, r"选择种子"))
            if not sel:
                break
            try:
                sel.click()
            except Exception:
                break
            page.wait_for_timeout(900)
            chosen = None
            tries = []
            if queue:
                tries.append(queue[0])
            for f in fallbacks:
                if f not in tries:
                    tries.append(f)
            for cand in tries:
                opt = _first_enabled(page.get_by_role("button", name=re.compile(re.escape(cand) + r".*")))
                if opt:
                    opt.click()
                    page.wait_for_timeout(600)
                    chosen = cand
                    break
            if not chosen:
                log.info("灵田：第 %s 页种子库无可用种子（计划 %s）", p, plan)
                _click_first(page, r"关闭")
                break
            if queue and chosen == queue[0]:
                queue.pop(0)
            if not _click_first(page, r"^种植$"):
                log.warning("灵田：种植按钮不可用")
                break
            page.wait_for_timeout(1600)
            planted[chosen] = planted.get(chosen, 0) + 1
    return planted


BEAST_PRIORITY = (
    ("qing", "青苌滋元丹"),
    ("jucai", "聚财纳宝丹"),
    ("xiao", "清霄凝露丹"),
    ("xunji", "寻玑宝丹"),
)


def _gather_herb_names(state):
    area = (state.get("last_gather_start") or {}).get("area")
    stats = (state.get("gather_stats") or {}).get(area) or []
    names = set()
    for s in stats:
        names.update((s.get("drops") or {}).keys())
    return names


def _priority_slots(n, keys):
    if n <= 0 or not keys:
        return []
    return [keys[i % len(keys)] for i in range(n)]


def _farm_plan(b, cfg, state, empty, in_flight):
    """主方按可炼丹数最大化，灵兽保留保底；主方优先选择可获得的高阶丹方。"""
    forced = (cfg.get("seed_name") or "").strip()
    if forced:
        seed = forced if forced.endswith("[种子]") else forced + "[种子]"
        return [seed] * empty, [seed]

    per_plot = max(1, int(cfg.get("plant_count", 1) or 1))

    sections = _bag_sections(b)
    normal = sections.get("灵药", {})
    normal_seeds = dict(sections.get("灵药种子", {}))
    beast_herbs = sections.get("灵兽灵药", {})
    beast_seeds = dict(sections.get("灵兽灵药种子", {}))
    recipes = _parse_recipes(b)
    if not recipes:
        return [], []

    gather_names = _gather_herb_names(state)
    rec_override = (cfg.get("recipe_name") or "").strip()
    main = None
    if rec_override and rec_override.lower() != "auto":
        cand = rec_override.replace("[丹方]", "")
        if cand in recipes:
            main = cand
    if not main:
        first = None
        for name, info in recipes.items():
            if name in BEAST_RECIPES:
                continue
            if first is None:
                first = name
            mats = info.get("materials") or []
            if mats and all(
                normal_seeds.get(f"{m}[种子]", 0) > 0 or m in gather_names
                for m in mats
            ):
                main = name
                break
        if not main:
            main = first
            if main:
                log.warning("灵田：没有完全可获得的丹方，回退使用 %s", main)
    if not main:
        return [], []
    prev = state.get("main_recipe_prev")
    old = state.get("main_recipe")
    if main != old:
        log.info("主丹方检测：%s → %s", old or "-", main)
        if old:
            state["main_recipe_prev"] = old
        state["main_recipe"] = main
        prev = state.get("main_recipe_prev")

    main_mats = (recipes.get(main) or {}).get("materials") or []
    total = empty + sum(int(v or 0) for v in (in_flight or {}).values())
    if total <= 0:
        return [], []

    cat_of = {}
    for m in main_mats:
        cat_of.setdefault(m, "main")
    beast_mats = {}
    for key, rname in BEAST_PRIORITY:
        mats = (recipes.get(rname) or {}).get("materials") or []
        beast_mats[key] = mats
        for m in mats:
            cat_of.setdefault(m, key)
    current = {"main": 0, "qing": 0, "jucai": 0, "xiao": 0, "xunji": 0}
    for crop, n in (in_flight or {}).items():
        cat = cat_of.get(crop)
        if cat:
            current[cat] += int(n or 0)

    skip_recipes = set(cfg.get("beast_skip_recipes") or [])
    max_mode = "青苌滋元丹" in skip_recipes
    skip_seeds = set()
    for rname in skip_recipes:
        for m in (recipes.get(rname) or {}).get("materials") or []:
            skip_seeds.add(f"{m}[种子]")

    def beast_group(lv):
        return 0 if lv in (1, 3, 4) else 1

    beast_order = []
    for key, rname in BEAST_PRIORITY:
        if rname in skip_recipes:
            log.info("灵田：灵兽丹方 %s 已满级不再种植，跳过", rname)
            continue
        lv = int((recipes.get(rname) or {}).get("level") or 0)
        beast_order.append((key, rname, lv))
    if max_mode:
        # felix：严格 Lv4 → Lv3 → Lv2 递减
        beast_order.sort(key=lambda x: -x[2])
    else:
        # 未满级：Lv4/Lv3/Lv1 同组优先，Lv2 最低
        beast_order.sort(key=lambda x: (beast_group(x[2]), -x[2]))

    available = []
    for key, rname, lv in beast_order:
        mats = beast_mats.get(key) or []
        if not mats:
            continue
        if not any(beast_seeds.get(f"{m}[种子]", 0) > 0 for m in mats):
            log.info("灵田：灵兽 %s 无种子，跳过", rname)
            continue
        available.append((key, rname, mats, lv))

    beast_min = max(0, min(total, int(cfg.get("beast_min_plots", 4) or 0)))
    seq = _priority_slots(beast_min, [k for k, _, _, _ in available])
    beast_target = {"qing": 0, "jucai": 0, "xiao": 0, "xunji": 0}
    for key in seq:
        beast_target[key] += 1
    new_beast = {k: max(0, beast_target[k] - current[k]) for k in beast_target}
    if sum(new_beast.values()) > empty:
        # 空田不足时按优先级削减灵兽新增
        left = empty
        for key, _, _, _ in available:
            want = new_beast[key]
            new_beast[key] = min(want, left)
            left -= new_beast[key]
        for key in beast_target:
            if key not in [k for k, _, _, _ in available]:
                new_beast[key] = 0
    main_slots = max(0, empty - sum(new_beast.values()))

    exp_main = _expected_gather(state, main_mats) if main_mats else {}
    projected_main = {
        m: int(normal.get(m, 0) or 0)
        + int((in_flight or {}).get(m, 0) or 0)
        + int(exp_main.get(m, 0) or 0)
        for m in main_mats
    }
    seed_main = {m: int(normal_seeds.get(f"{m}[种子]", 0) or 0) for m in main_mats}
    seed_plots = {m: seed_main[m] // per_plot for m in main_mats}
    missing_seed = [m for m in main_mats if seed_plots[m] == 0]

    def main_need(target):
        total_need = 0
        for m in main_mats:
            units = max(0, int(target) - projected_main[m])
            plots = (units + per_plot - 1) // per_plot
            if plots > seed_plots[m]:
                return 10 ** 9
            total_need += plots
        return total_need

    main_target = 0
    if main_mats:
        lo = min(projected_main.values())
        hi = max(projected_main[m] + seed_plots[m] * per_plot for m in main_mats)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if main_need(mid) <= main_slots:
                lo = mid
            else:
                hi = mid - 1
        main_target = lo

    plan = []
    counts = {}
    if main_mats:
        order = sorted(main_mats, key=lambda m: (projected_main[m], m != main_mats[-1]))
        for m in order:
            units = max(0, main_target - projected_main[m])
            plots = min(seed_plots[m], (units + per_plot - 1) // per_plot)
            if plots <= 0:
                continue
            seed = f"{m}[种子]"
            for _ in range(plots):
                plan.append(seed)
            counts[seed] = counts.get(seed, 0) + plots
            normal_seeds[seed] = normal_seeds.get(seed, 0) - plots * per_plot
            projected_main[m] += plots * per_plot

    # 灵兽保底种植
    exp_jucai = _expected_gather(state, beast_mats.get("jucai") or []) if beast_mats.get("jucai") else {}
    beast_projected = {}
    for key, mats in beast_mats.items():
        for m in mats:
            beast_projected[(key, m)] = (
                int(beast_herbs.get(m, 0) or 0)
                + int((in_flight or {}).get(m, 0) or 0)
                + int((exp_jucai if key == "jucai" else {}).get(m, 0) or 0)
            )
    for key, rname, mats, _lv in available:
        slots = int(new_beast.get(key, 0) or 0)
        while slots > 0:
            cands = [m for m in mats if int(beast_seeds.get(f"{m}[种子]", 0) or 0) >= per_plot]
            if not cands:
                break
            m = min(cands, key=lambda x: (beast_projected[(key, x)], x != mats[-1]))
            seed = f"{m}[种子]"
            plan.append(seed)
            counts[seed] = counts.get(seed, 0) + 1
            beast_seeds[seed] = beast_seeds.get(seed, 0) - per_plot
            beast_projected[(key, m)] += per_plot
            slots -= 1

    # 主方种子不足时，剩余空田只补灵兽药材，并在三门药材之间平衡
    remaining = max(0, empty - len(plan))
    extra_beasts = []
    for key, rname, mats, lv in available:
        if any(beast_seeds.get(f"{m}[种子]", 0) >= per_plot for m in mats):
            extra_beasts.append((key, rname, mats, lv))
    extra_added = 0
    if max_mode:
        levels = sorted({x[3] for x in extra_beasts}, reverse=True)
        beast_groups = [[x for x in extra_beasts if x[3] == lv] for lv in levels]
    else:
        beast_groups = [[x for x in extra_beasts if beast_group(x[3]) == g] for g in (0, 1)]
    for group in beast_groups:
        if not group:
            continue
        if remaining <= 0:
            break
        idx = 0
        while remaining > 0:
            progressed = False
            for _ in range(len(group)):
                key, rname, mats, _lv = group[idx % len(group)]
                idx += 1
                cands = [m for m in mats if int(beast_seeds.get(f"{m}[种子]", 0) or 0) >= per_plot]
                if not cands:
                    continue
                m = min(cands, key=lambda x: (beast_projected[(key, x)], x != mats[-1]))
                seed = f"{m}[种子]"
                plan.append(seed)
                counts[seed] = counts.get(seed, 0) + 1
                beast_seeds[seed] = beast_seeds.get(seed, 0) - per_plot
                beast_projected[(key, m)] += per_plot
                remaining -= 1
                extra_added += 1
                progressed = True
                break
            if not progressed:
                break
    if extra_added:
        log.info("灵田：剩余空田按灵兽优先级补种 %s 格", extra_added)

    fallbacks = []

    def add_fb(s):
        if s and s not in fallbacks:
            fallbacks.append(s)

    if main_mats:
        for m in reversed(main_mats):
            add_fb(f"{m}[种子]")
    if prev and prev in recipes:
        pm = recipes[prev].get("materials") or []
        for m in reversed(pm):
            add_fb(f"{m}[种子]")
    for s, c in normal_seeds.items():
        if c > 0 and s not in skip_seeds:
            add_fb(s)
    for s, c in beast_seeds.items():
        if c > 0 and s not in skip_seeds:
            add_fb(s)
    # 满级灵兽方种子优先度最低，但保底时仍可用于填空，避免空田闲置
    for s, c in list(normal_seeds.items()) + list(beast_seeds.items()):
        if c > 0 and s in skip_seeds:
            add_fb(s)

    # 最终保底：剩余空田按「哪味最缺种哪味」轮转补满，满级丹方种子只在别无选择时使用
    remaining = max(0, empty - len(plan))
    if remaining > 0:
        inventory = dict(normal_seeds)
        inventory.update(beast_seeds)

        def herb_of(seed_name):
            return seed_name[:-4] if seed_name.endswith("[种子]") else seed_name

        stock_now = {}
        for src in (normal, beast_herbs):
            for k, v in src.items():
                stock_now[k] = int(stock_now.get(k, 0) or 0) + int(v or 0)
        for crop, n in (in_flight or {}).items():
            stock_now[crop] = int(stock_now.get(crop, 0) or 0) + int(n or 0)
        for s, n in counts.items():
            herb = herb_of(s)
            stock_now[herb] = int(stock_now.get(herb, 0) or 0) + int(n or 0) * per_plot

        fallback_added = 0
        while remaining > 0:
            cands = [s for s in fallbacks if int(inventory.get(s, 0) or 0) >= per_plot]
            if not cands:
                break
            seed_name = min(
                cands,
                key=lambda s: (
                    s in skip_seeds,
                    int(stock_now.get(herb_of(s), 0) or 0),
                    fallbacks.index(s),
                ),
            )
            plan.append(seed_name)
            counts[seed_name] = counts.get(seed_name, 0) + 1
            inventory[seed_name] = int(inventory.get(seed_name, 0) or 0) - per_plot
            herb = herb_of(seed_name)
            stock_now[herb] = int(stock_now.get(herb, 0) or 0) + per_plot
            remaining -= 1
            fallback_added += 1
        if fallback_added:
            log.info("灵田：剩余空田按缺口平衡保底补种 %s 格", fallback_added)

    log.info("灵田计划：主方=%s 容量=%s 在田=%s 空田=%s；主方目标=%s 播种=%s；"
             "每格 %s 颗；灵兽保底 青苌%s/聚财%s/清霄%s/寻玑%s；缺种子主方药材=%s",
             main, total, current, empty, main_target, counts, per_plot,
             beast_target.get("qing", 0), beast_target.get("jucai", 0),
             beast_target.get("xiao", 0), beast_target.get("xunji", 0), missing_seed or "-")
    if len(plan) < empty:
        log.info("灵田：计划 %s/%s 格；种子不足，剩余空田将稍后重试", len(plan), empty)
    return plan, fallbacks


def _maturity_minutes(text):
    best = None
    for m in re.finditer(r"([^\n]{0,20}?)后(成熟|收获)", text):
        mins = parse_cn_minutes(m.group(1))
        if mins > 0 and (best is None or mins < best):
            best = mins
    return best


def do_farm(b, cfg, state):
    batch_mode = bool(cfg.get("batch_mode", True))
    now = now_epoch()
    st = _plot_state(b)

    empty_before = st["empty"]
    batch_clicks = per_plot = 0
    if st["mature"]:
        if batch_mode:
            batch_clicks, per_plot = _harvest_all(b)
        else:
            for p in range(1, _plot_pages(b) + 1):
                b.goto(f"/plot?page={p}", wait_ms=1000)
                if "可收获" in b.body():
                    per_plot += _harvest_page(b.page)
        if batch_clicks or per_plot:
            log.info("灵田：收获完成（批量 %s 次、逐块 %s 次）", batch_clicks, per_plot)

    st2 = _plot_state(b)
    harvested = max(0, st2["empty"] - empty_before)
    empty = st2["empty"]
    limit = int(cfg.get("max_plots", 30)) if cfg.get("plant_all_empty", True) else 1
    planted_counts = {}
    if empty > 0:
        if batch_mode:
            planted_counts = _farm_plant_rounds(b, cfg, state, limit)
        else:
            plan, fallbacks = _farm_plan(b, cfg, state, empty, st2["in_flight"])
            planted_counts = _plant_pages(b, plan, fallbacks, empty, limit)

    st4 = _plot_state(b)
    planted = max(0, empty - st4["empty"])
    now = now_epoch()
    starved = False
    if st4["empty"] > 0:
        log.warning("灵田：仍有 %s 块空田未种下", st4["empty"])
    if harvested:
        ad = _get_due(state, "alchemy")
        _set_due(state, "alchemy", min(ad, now + 60) if ad else now + 60)
    if st4["mature"]:
        due = now + 120
        log.warning("灵田：仍有 %s 块成熟未收，2 分钟后重试", st4["mature"])
    elif st4["empty"] > 0:
        # 空田优先补种：有可用种子就短间隔重试，避免等到下一次成熟
        plan, fallbacks = _farm_plan(b, cfg, state, st4["empty"], st4["in_flight"])
        if plan or fallbacks:
            due = now + 300
            log.warning("灵田：仍有 %s 块空田，5 分钟后重试补种", st4["empty"])
        else:
            starved = True
            if st4["growing"] and st4["min_mins"]:
                due = now + (st4["min_mins"] + 1) * 60
            else:
                due = now + 3600
            g = _get_due(state, "gather")
            if g:
                due = min(due, g + 300)
            log.warning("灵田：仍有 %s 块空田但没有可用种子，等待收获/采药补充", st4["empty"])
    elif batch_mode and st4["growing"] and st4["min_mins"]:
        due = now + (st4["min_mins"] + 1) * 60
        log.info("灵田：下次在最早一块成熟时 %s", fmt_epoch(due))
    elif st4["min_mins"]:
        due = now + (st4["min_mins"] + 1) * 60
    else:
        due = now + 6 * 3600
        g = _get_due(state, "gather")
        if g:
            due = min(due, g + 300)
    _set_due(state, "farm", due)
    state["farm_seed_starved"] = starved
    per_plot = max(1, int(cfg.get("plant_count", 1) or 1))
    used = "、".join(f"{k}×{v * per_plot}" for k, v in planted_counts.items()) or "-"
    msg = (f"收获 {harvested} 块，播种 {planted} 格×{per_plot} 颗（{used}），"
           f"下次 {fmt_epoch(due)}")
    log.info("灵田：%s", msg)
    return msg


def refill_for_seed_shortage(b, auto, state):
    """灵田完全没有种子可种时：采药/灵兽已挂超过阈值就提前结算并重新挂机。"""
    farm_cfg = auto.get("farm", {}) or {}
    if not farm_cfg.get("seed_shortage_refill"):
        return None
    min_elapsed = max(1, int(farm_cfg.get("seed_shortage_min_elapsed_minutes", 180) or 180))
    msgs = []

    gcfg = auto.get("gather", {}) or {}
    if gcfg.get("enabled", True):
        b.goto("/wild", wait_ms=1200)
        text, minutes, area = _gather_state(b)
        if "采药中" in text and minutes is not None and minutes >= min_elapsed:
            current_area = area.split("·")[-1].strip() if area else None
            if _click_first(b.page, r"结束挂机"):
                b.page.wait_for_timeout(2200)
                m = re.search(r"本次采药[^\n]*", b.body())
                settle = m.group(0) if m else "已结束挂机"
                log.info("灵田缺种：采药提前结算（已挂 %s 分钟）：%s", minutes, settle)
                state["last_gather_settle"] = {"at": now_str(), "msg": settle}
                _record_gather_stats(state, current_area, settle)
                cap = int(gcfg.get("cap_hours", 6)) * 60
                margin = int(gcfg.get("restart_margin_minutes", 2))
                restarted = _start_gather(b, state, cap, margin, current_area)
                msgs.append(f"采药提前结算并重挂（{restarted or '重挂失败'}）")
            else:
                msgs.append("采药未找到「结束挂机」")
        else:
            msgs.append(f"采药未达提前结算条件（已挂 {minutes} 分钟）")

    bcfg = auto.get("beast", {}) or {}
    if bcfg.get("enabled", True):
        b.goto("/pet", wait_ms=1500)
        page = b.page
        tab = page.get_by_role("link", name=re.compile("我的灵兽"))
        if tab.count():
            try:
                tab.first.click()
                page.wait_for_timeout(1000)
            except Exception:
                pass
        out = [i for i in _cards_info(page)
               if i.get("out") and int(i.get("minutes") or 0) >= min_elapsed]
        if out:
            stopped = _click_first(page, r"^一键结束寻药$")
            if not stopped:
                for i in out:
                    card = _beast_card(page, i["title"])
                    btn = _first_enabled(_btn(page, r"结束寻药", card)) if card else None
                    if btn:
                        btn.click()
                        page.wait_for_timeout(2000)
                        b.goto("/pet", wait_ms=1500)
                        page = b.page
                        stopped = True
            if stopped:
                if not _click_first(page, r"^一键派出寻药$"):
                    for i in _cards_info(page):
                        if i.get("out"):
                            continue
                        card = _beast_card(page, i["title"])
                        dep = _first_enabled(_btn(page, r"派遣|寻药|外出", card)) if card else None
                        if dep:
                            dep.click()
                            page.wait_for_timeout(1800)
                            _confirm_any(page)
                            b.goto("/pet", wait_ms=1200)
                            page = b.page
                n = sum(1 for i in _cards_info(page) if i.get("out"))
                log.info("灵田缺种：灵兽提前结束寻药并重派（%s 只已挂超 %s 分钟，现 %s 只在寻药）",
                         len(out), min_elapsed, n)
                msgs.append(f"灵兽提前结束并重派（{len(out)} 只已挂超 {min_elapsed} 分钟）")
            else:
                msgs.append("灵兽未找到结束寻药按钮")
        else:
            msgs.append("灵兽未达提前结算条件")

    state["farm_seed_starved"] = False
    if msgs:
        _set_due(state, "farm", now_epoch())
    return "；".join(msgs) if msgs else None


# ---------------- 状态探测（面板用） ----------------


def compute_advice(info):
    sp = info.get("spirit")
    pill = info.get("pill")
    adv = ""
    if sp:
        cur, mx = sp["cur"], sp["max"]
        if pill:
            name, have, need = pill["name"], pill["have"], pill["need"]
            if have >= need and cur >= mx:
                adv = f"可突破：灵气已满，{name} 足够（{have}/{need}）"
            elif have >= need:
                adv = f"丹药已够（{name} {have}/{need}），灵气 {cur}/{mx}，继续修炼"
            elif cur >= mx:
                adv = f"灵气已满，还差 {need - have} 颗{name}即可突破"
            else:
                adv = f"灵气 {cur}/{mx}，突破需 {name} {have}/{need}"
        else:
            adv = f"灵气 {cur}/{mx}" + ("，可突破" if mx and cur >= mx else "")
    return adv


def probe_status(b, cfg, state):
    info = {"at": now_str()}
    try:
        b.goto("/realm")
        t = b.body()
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
        if m:
            info["pill"] = {
                "name": m.group(1),
                "have": int(m.group(2)),
                "need": int(m.group(3)),
            }
    except Exception as e:
        info["realm_error"] = str(e)

    try:
        b.goto("/bag")
        m = re.search(r"我的灵石\s*\n\s*(\d+)", b.body())
        if m:
            info["stones"] = int(m.group(1))
    except Exception:
        pass

    info["advice"] = compute_advice(info)
    state["status"] = info
    return info


# ---------------- 灵兽（实验性） ----------------


def _beast_card(page, name):
    loc = page.get_by_text(name, exact=False)
    if loc.count() == 0:
        return None
    for i in range(min(loc.count(), 6)):
        el = loc.nth(i)
        for xp in (
            "xpath=ancestor::div[contains(@class,'card')][1]",
            "xpath=ancestor::div[contains(@class,'rounded')][1]",
            "xpath=ancestor::li[1]",
            "xpath=ancestor::section[1]",
        ):
            try:
                c = el.locator(xp)
                if c.count():
                    return c.first
            except Exception:
                pass
    return None


def _buff_remaining_minutes(text):
    """解析「加成效力剩余 X 小时 Y 分钟」；已失效返回 0；无该信息返回 None。"""
    if not text:
        return None
    if "已失效" in text:
        return 0
    m = re.search(r"加成效力剩余\s*([^\n]+)", text)
    if not m:
        return None
    return parse_cn_minutes(m.group(1))


def _feed_via_form(page, beast_name, pill, wen):
    """直接提交页面中隐藏的喂食表单（与点击喂食按钮等价）。"""
    forms = page.locator("form[action$='/feed']")
    for i in range(forms.count()):
        f = forms.nth(i)
        try:
            txt = f.text_content() or ""
        except Exception:
            continue
        if pill not in txt:
            continue
        w = None
        try:
            w = f.locator("input[name=wen]").get_attribute("value")
        except Exception:
            pass
        if wen is not None and str(wen) != str(w):
            continue
        try:
            modal_text = f.evaluate(
                "el => { let p = el; for (let i=0;i<8 && p;i++){ const t=p.innerText||'';"
                " if (t.includes('喂食 ')) return t; p=p.parentElement; } return ''; }"
            )
        except Exception:
            modal_text = ""
        if beast_name not in (modal_text or ""):
            continue
        amt = f.locator("input[name=amount]")
        try:
            amt.fill("1")
        except Exception:
            pass
        f.evaluate("el => el.requestSubmit()")
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(1800)
        return True
    return False


def _cards_info(page):
    info = []
    cards = page.locator(".card[x-data]")
    for i in range(cards.count()):
        card = cards.nth(i)
        try:
            title = card.locator("h3").first.inner_text().strip()
            ct = card.inner_text()
        except Exception:
            continue
        out = "寻药中" in ct
        m = re.search(r"已寻药\s*([^\n]*?)\s*/\s*上限", ct)
        minutes = parse_cn_minutes(m.group(1)) if m else 0
        info.append({
            "title": title,
            "out": out,
            "minutes": minutes,
            "text": ct,
        })
    return info


def _dispatch_due(cap, minutes):
    """下次检查寻药上限的时间；已超时也至少 1 分钟后再查，避免立刻空转。"""
    return now_epoch() + max(1, int(cap) - int(minutes or 0)) * 60


def _beast_actions(b, cfg, infos):
    """对需要续派的灵兽执行结束/重派；返回 (results, dispatch_dues)。"""
    page = b.page
    cap = int(cfg.get("cap_hours", 6)) * 60
    results = []
    dues = []
    for info in infos:
        title = info["title"]
        if info["out"] and info["minutes"] < max(0, cap - 2):
            dues.append(_dispatch_due(cap, info["minutes"]))
            continue
        if not info["out"]:
            # 重新定位并派遣
            card = _beast_card(page, title)
            if card:
                dep = _first_enabled(_btn(page, r"派遣|寻药|外出", card))
                if dep:
                    dep.click()
                    page.wait_for_timeout(1800)
                    _confirm_any(page)
                    results.append(f"{title} 已派遣")
                    dues.append(now_epoch() + cap * 60)
                    info["out"] = True
            continue
        # 到上限：结束并重派
        card = _beast_card(page, title)
        if not card:
            continue
        end = _first_enabled(_btn(page, r"结束寻药|结束", card))
        if not end:
            continue
        end.click()
        page.wait_for_timeout(2200)
        b.goto("/pet", wait_ms=1500)
        card = _beast_card(page, title)
        if card:
            dep = _first_enabled(_btn(page, r"派遣|寻药|外出", card))
            if dep:
                dep.click()
                page.wait_for_timeout(1800)
                _confirm_any(page)
                results.append(f"{title} 已结束并重新派遣")
                dues.append(now_epoch() + cap * 60)
    return results, dues


def _beast_all_actions(b, cfg, infos):
    """一键结束/派出寻药；按钮不可用时回退到逐只处理。"""
    page = b.page
    cap = int(cfg.get("cap_hours", 6)) * 60
    results = []
    dues = []
    stop_btn = page.get_by_role("button", name=re.compile("^一键结束寻药$"))
    dispatch_btn = page.get_by_role("button", name=re.compile("^一键派出寻药$"))
    if stop_btn.count() == 0 and dispatch_btn.count() == 0:
        return _beast_actions(b, cfg, infos)

    at_cap = any(i.get("out") and int(i.get("minutes") or 0) >= max(0, cap - 2) for i in infos)
    idle = [i for i in infos if not i.get("out")]
    if at_cap:
        if _click_first(page, r"^一键结束寻药$"):
            page.wait_for_timeout(2200)
            results.append("一键结束寻药")
            b.goto("/pet", wait_ms=1500)
            infos = _cards_info(page)
        if _click_first(page, r"^一键派出寻药$"):
            page.wait_for_timeout(2200)
            b.goto("/pet", wait_ms=1200)
            infos = _cards_info(page)
            n = sum(1 for i in infos if i.get("out"))
            results.append(f"一键派出寻药（{n} 只）")
            for i in infos:
                if i.get("out"):
                    dues.append(_dispatch_due(cap, i.get("minutes")))
        else:
            results.append("一键派出寻药不可用")
            dues.append(now_epoch() + 600)
    elif idle:
        if _click_first(page, r"^一键派出寻药$"):
            page.wait_for_timeout(2200)
            b.goto("/pet", wait_ms=1200)
            infos = _cards_info(page)
            n = sum(1 for i in infos if i.get("out"))
            results.append(f"一键派出寻药（{n} 只）")
            for i in infos:
                if i.get("out"):
                    dues.append(_dispatch_due(cap, i.get("minutes")))
        else:
            results.append("一键派出寻药不可用")
            dues.append(now_epoch() + 600)
    else:
        for i in infos:
            if i.get("out"):
                dues.append(_dispatch_due(cap, i.get("minutes")))
    if any(not i.get("out") for i in infos):
        dues.append(now_epoch() + 600)
    return results, dues


def _beast_exp(text):
    m = re.search(r"Lv\.(\d+)\s*/\s*Lv\.\d+[\s\S]*?灵气\s*(\d+)\s*/\s*(\d+)", text or "")
    if not m:
        return None, None, None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _feed_options(page, beast_name, pill):
    return page.evaluate(
        """(args) => {
        const [name, pill] = args;
        const out = [];
        for (const f of document.querySelectorAll("form[action$='/feed']")) {
            let p = f, modal = '';
            for (let i = 0; i < 10 && p; i++) {
                const t = p.textContent || '';
                if (t.includes('喂食 ')) { modal = t; break; }
                p = p.parentElement;
            }
            if (!modal.includes('喂食 ' + name)) continue;
            const text = f.textContent || '';
            if (!text.includes(pill)) continue;
            const wenEl = f.querySelector("input[name=wen]");
            const amtEl = f.querySelector("input[name=amount]");
            const wen = wenEl ? wenEl.value : '';
            const max = amtEl ? parseInt(amtEl.getAttribute('max') || '0', 10) : 0;
            let qi = 0, held = 0;
            let m = text.match(/(\\d+)\\s*纹\\s*·\\s*持有\\s*(\\d+)\\s*·\\s*每颗\\s*\\+(\\d+)\\s*灵气/);
            let m2 = text.match(/无纹\\s*·\\s*持有\\s*(\\d+)\\s*·\\s*每颗\\s*\\+(\\d+)\\s*灵气/);
            if (m) { held = parseInt(m[2], 10); qi = parseInt(m[3], 10); }
            else if (m2) { held = parseInt(m2[1], 10); qi = parseInt(m2[2], 10); }
            out.push({wen: String(wen), qi: qi, held: held || max, max: max});
        }
        return out;
        }""",
        [beast_name, pill],
    )


def _submit_feed(page, beast_name, pill, wen, amount):
    return page.evaluate(
        """(args) => {
        const [name, pill, wen, amount] = args;
        for (const f of document.querySelectorAll("form[action$='/feed']")) {
            let p = f, modal = '';
            for (let i = 0; i < 10 && p; i++) {
                const t = p.textContent || '';
                if (t.includes('喂食 ')) { modal = t; break; }
                p = p.parentElement;
            }
            if (!modal.includes('喂食 ' + name)) continue;
            if (!(f.textContent || '').includes(pill)) continue;
            const wenEl = f.querySelector("input[name=wen]");
            if (String(wenEl ? wenEl.value : '') !== String(wen)) continue;
            const amtEl = f.querySelector("input[name=amount]");
            if (amtEl) amtEl.value = String(amount);
            f.requestSubmit();
            return true;
        }
        return false;
        }""",
        [beast_name, pill, wen, amount],
    )


FEED_WENS = ("0", "1", "2")


def _wen_label(wen):
    return {"0": "普通", "1": "1纹", "2": "2纹"}.get(str(wen), f"{wen}纹")


def _usable_feed_opts(opts):
    # 点击“我的灵兽”标签后 DOM 可能出现重复弹窗，按丹纹去重，避免重复计算与重复喂食
    by_wen = {}
    for o in opts or []:
        wen = str(o.get("wen"))
        qi = int(o.get("qi") or 0)
        held = int(o.get("held") or 0)
        if wen not in FEED_WENS or qi <= 0 or held <= 0:
            continue
        prev = by_wen.get(wen)
        if prev is None or held > int(prev.get("held") or 0):
            by_wen[wen] = {"wen": wen, "qi": qi, "held": held}
    return sorted(by_wen.values(), key=lambda o: (int(o["qi"]), int(o["wen"])))


def _plan_feed(opts, need):
    """按普通→1纹→2纹、灵气从低到高排出升级所需喂食数量。"""
    usable = _usable_feed_opts(opts)
    total = sum(int(o.get("qi") or 0) * int(o.get("held") or 0) for o in usable)
    plan = []
    remaining = max(0, int(need or 0))
    for o in usable:
        if remaining <= 0:
            break
        qi = int(o.get("qi") or 0)
        held = int(o.get("held") or 0)
        if qi <= 0 or held <= 0:
            continue
        n = min(held, math.ceil(remaining / qi))
        if n > 0:
            plan.append((str(o.get("wen")), n))
            remaining -= n * qi
    return plan, total


def _feed_for_upgrade_or_buff(page, beast_name, pill):
    """普通/1纹/2纹计入灵气；够升级则按低阶优先喂到升级，否则喂 1 颗续加持。"""
    card = _beast_card(page, beast_name)
    if not card:
        return False
    try:
        text = card.inner_text()
    except Exception:
        text = ""
    level, cur, mx = _beast_exp(text)
    opts = _feed_options(page, beast_name, pill)
    need = max(0, (mx or 0) - (cur or 0))
    plan, total = _plan_feed(opts, need)
    log.info("灵兽：%s Lv%s 灵气 %s/%s；普通/1纹/2纹总灵气 %s；升级需 %s",
             beast_name, level, cur, mx, total, need)

    if need > 0 and plan and total >= need:
        fed = False
        for feed_wen, n in plan:
            if not _submit_feed(page, beast_name, pill, feed_wen, n):
                continue
            fed = True
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                pass
            page.wait_for_timeout(1500)
            card = _beast_card(page, beast_name)
            t = card.inner_text() if card else ""
            nl, nc, nm = _beast_exp(t)
            log.info("灵兽：喂食 %s%s×%s → Lv%s %s/%s", pill, _wen_label(feed_wen), n, nl, nc, nm)
            if nl and level and nl > level:
                log.info("灵兽：升级成功 Lv%s → Lv%s", level, nl)
                return True
            level = nl or level
            cur = nc if nc is not None else cur
            mx = nm if nm is not None else mx
        if fed:
            return True

    if need > 0:
        log.info("灵兽：普通/1纹/2纹灵气不足（需 %s，现有 %s），仅喂 1 颗续加持", need, total)
    for o in _usable_feed_opts(opts):
        feed_wen = str(o.get("wen"))
        if _feed_via_form(page, beast_name, pill, feed_wen):
            log.info("灵兽：仅喂 1 颗 %s%s续加持", pill, _wen_label(feed_wen))
            return True
    log.warning("灵兽：%s 缺少可用的普通/1纹/2纹 %s", beast_name, pill)
    return False


def _card_pill(page, beast_name):
    """从喂食弹窗里读出该灵兽能吃的丹药名；没有对应丹药返回 None。"""
    try:
        return page.evaluate(
            """(args) => {
            const [name, known] = args;
            for (const f of document.querySelectorAll("form[action$='/feed']")) {
                let p = f, modal = '';
                for (let i = 0; i < 10 && p; i++) {
                    const t = p.textContent || '';
                    if (t.includes('喂食 ')) { modal = t; break; }
                    p = p.parentElement;
                }
                if (!modal.includes('喂食 ' + name)) continue;
                const text = f.textContent || '';
                for (const pill of known) {
                    if (text.includes(pill)) return pill;
                }
            }
            return null;
            }""",
            [beast_name, list(BEAST_RECIPES)],
        )
    except Exception:
        return None


def _sell_plain_pills_note(b, cfg, msg):
    if not cfg.get("sell_plain_pills"):
        return msg
    from .sell import sell_plain_beast_pills

    name = b.account.get("name") or b.account.get("account")
    keep = int(cfg.get("sell_plain_pills_keep", 1) or 1)
    try:
        res = sell_plain_beast_pills(name, keep=keep)
    except Exception as e:
        log.error("[%s] 无纹灵兽丹药出售异常：%s", name, e)
        return f"{msg}；出售异常 {e}"
    ok = [x for x in res["sold"] if x["ok"]]
    if not ok:
        return f"{msg}；无纹灵兽丹药无可售"
    detail = "、".join(f"{x['name']}×{x['qty']}" for x in ok)
    return f"{msg}；已售无纹 {detail}（+{res['total']} 灵石）"


def _beast_rows(page):
    rows = []
    for info in _cards_info(page):
        name = info["title"]
        pill = _card_pill(page, name)
        usable = False
        if pill:
            try:
                usable = bool(_usable_feed_opts(_feed_options(page, name, pill)))
            except Exception:
                usable = False
        rows.append({
            "name": name,
            "pill": pill if usable else None,
            "remain": _buff_remaining_minutes(info["text"]),
            "out": bool(info.get("out")),
            "minutes": int(info.get("minutes") or 0),
        })
    return rows


def feed_all_beasts(b, cfg, state):
    """每日统一喂食：一键结束寻药 → 逐只喂食（有丹药的）→ 一键派出寻药。"""
    b.goto("/pet", wait_ms=1800)
    page = b.page
    tab = page.get_by_role("link", name=re.compile("我的灵兽"))
    if tab.count():
        try:
            tab.first.click()
            page.wait_for_timeout(1000)
        except Exception:
            pass

    rows = _beast_rows(page)
    if not rows:
        return "未找到灵兽卡片"

    parts = []
    if any(r["out"] for r in rows):
        if _click_first(page, r"^一键结束寻药$"):
            page.wait_for_timeout(2200)
            b.goto("/pet", wait_ms=1500)
            page = b.page
            rows = _beast_rows(page)
            parts.append("一键结束寻药")
        else:
            parts.append("未找到「一键结束寻药」")

    targets = [(r["name"], r["pill"]) for r in rows if r["pill"] and not r["out"]]
    fed = []
    for name, pill in targets:
        if _feed_for_upgrade_or_buff(page, name, pill):
            fed.append(name)
            b.goto("/pet", wait_ms=1500)
            page = b.page

    rows = _beast_rows(page)
    if any(not r["out"] for r in rows):
        if _click_first(page, r"^一键派出寻药$"):
            page.wait_for_timeout(2200)
            b.goto("/pet", wait_ms=1200)
            rows = _beast_rows(b.page)
            parts.append("一键派出寻药")
        else:
            parts.append("一键派出寻药不可用")

    parts.append("已喂食 " + "、".join(fed) if fed else "本次未喂食成功")
    for r in rows:
        if not r["pill"]:
            parts.append(f"{r['name']} 无可用丹药")
        elif r["remain"] is not None:
            parts.append(f"{r['name']} 加持 {r['remain'] / 60:.1f} 小时")

    state["last_feed_at"] = now_str()
    _set_due(state, "beast", now_epoch())
    msg = "；".join(parts)
    log.info("灵兽统一喂食：%s", msg)
    if targets and not fed:
        raise RuntimeError("本次未喂食成功：" + "、".join(n for n, _ in targets))
    return msg


def do_beast(b, cfg, state):
    now = now_epoch()

    b.goto("/pet", wait_ms=1800)
    page = b.page
    tab = page.get_by_role("link", name=re.compile("我的灵兽"))
    if tab.count():
        try:
            tab.first.click()
            page.wait_for_timeout(1000)
        except Exception:
            pass

    infos = _cards_info(page)
    if not infos:
        screenshot(page, "beast-none")
        _set_due(state, "beast", now + 3600)
        return "未找到灵兽卡片"

    results, dues = _beast_all_actions(b, cfg, infos)
    if results:
        ad = _get_due(state, "alchemy")
        _set_due(state, "alchemy", min(ad, now_epoch() + 90) if ad else now_epoch() + 90)
    due = min(dues) if dues else now + 6 * 3600
    _set_due(state, "beast", due)

    head = "；".join(results) if results else "灵兽均在正常寻药"
    msg = f"{head}；喂食由每日定时任务统一执行；下次 {fmt_epoch(due)}"
    log.info("灵兽：%s", msg)
    return _sell_plain_pills_note(b, cfg, msg)
