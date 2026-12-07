import re
import time

from .util import (
    CONFIG_DIR,
    fmt_epoch,
    load_json,
    log,
    next_midnight_epoch,
    now_epoch,
    now_str,
    today_str,
)


def _current_city(b):
    b.goto("/", wait_ms=900)
    m = re.search(r"城市\s*\n\s*([^\n]+)", b.body())
    return m.group(1).strip() if m else ""


def _caves(b):
    b.goto("/cave", wait_ms=1000)
    cards = b.page.locator("article.card")
    out = []
    for i in range(cards.count()):
        try:
            lines = [x.strip() for x in cards.nth(i).inner_text().splitlines() if x.strip()]
        except Exception:
            continue
        if len(lines) < 2:
            continue
        name = lines[0]
        city = lines[1]
        m = re.search(r"每天灵气\s*(\d+)", "\n".join(lines))
        qi = int(m.group(1)) if m else 0
        out.append({"index": i, "name": name, "city": city, "qi": qi})
    return out


def _stop_gathering(b):
    b.goto("/wild", wait_ms=900)
    if "采药中" not in b.body():
        return True
    btn = b.page.get_by_role("button", name=re.compile("结束挂机"))
    for i in range(btn.count()):
        el = btn.nth(i)
        try:
            if el.is_visible() and el.is_enabled():
                el.click()
                b.page.wait_for_timeout(2200)
                b.goto("/wild", wait_ms=800)
                return "采药中" not in b.body()
        except Exception:
            continue
    return False


def _stop_meditation(b):
    b.goto("/cave", wait_ms=900)
    if "静修中" not in b.body():
        return True
    btn = b.page.get_by_role("button", name=re.compile("结束挂机"))
    for i in range(btn.count()):
        el = btn.nth(i)
        try:
            if el.is_visible() and el.is_enabled():
                el.click()
                b.page.wait_for_timeout(2200)
                b.goto("/cave", wait_ms=800)
                return "静修中" not in b.body()
        except Exception:
            continue
    return False


def _start_meditation(b, cave_name):
    b.goto("/cave", wait_ms=1000)
    cards = b.page.locator("article.card")
    for i in range(cards.count()):
        card = cards.nth(i)
        try:
            if card.locator("h2").first.inner_text().strip() != cave_name:
                continue
        except Exception:
            continue
        btn = card.get_by_role("button", name=re.compile("进入修炼"))
        for j in range(btn.count()):
            el = btn.nth(j)
            try:
                if el.is_visible() and el.is_enabled():
                    el.click()
                    b.page.wait_for_timeout(2200)
                    return "静修中" in b.body()
            except Exception:
                continue
    return False


def do_meditation(b, cfg, state):
    """每日在当前城市洞府静修 minutes 分钟；与采药互斥，结束后自动恢复采药。"""
    minutes = max(1, int(cfg.get("minutes", 5) or 5))
    today = today_str()
    due_key = "meditation"

    active = state.get("meditation_active") or {}
    if active.get("date") == today:
        end = float(active.get("end") or 0)
        if time.time() < end:
            state.setdefault("next_due", {})[due_key] = end
            msg = f"静修中，{active.get('cave') or '洞府'}，{fmt_epoch(end)} 结束"
            log.info("洞府静修：%s", msg)
            return msg
        if not _stop_meditation(b):
            state.setdefault("next_due", {})[due_key] = now_epoch() + 600
            state.setdefault("next_due", {})["gather"] = now_epoch() + 600
            log.warning("洞府静修：5 分钟已到，但结束静修失败，10 分钟后重试")
            return "结束静修失败，稍后重试"
        res = ""
        try:
            res = _restore_gather(b, state)
        except Exception as e:
            log.warning("洞府静修：恢复采药失败：%s", e)
            state.setdefault("next_due", {})["gather"] = now_epoch() + 600
        state.pop("meditation_active", None)
        state["last_meditation_date"] = today
        state["last_meditation_done_at"] = now_str()
        state.setdefault("next_due", {})[due_key] = next_midnight_epoch() + 300
        msg = f"静修完成，已恢复采药：{res or '等待重试'}"
        log.info("洞府静修：%s", msg)
        return msg

    if state.get("last_meditation_date") == today:
        state.setdefault("next_due", {})[due_key] = next_midnight_epoch() + 300
        return "今日已静修"

    city = _current_city(b)
    caves = _caves(b)
    city_caves = [c for c in caves if city and c["city"] == city]
    if not city_caves:
        state["last_meditation_date"] = today
        state.setdefault("next_due", {})[due_key] = next_midnight_epoch() + 300
        msg = f"当前城市 {city or '未知'} 没有洞府，今日不静修"
        log.info("洞府静修：%s", msg)
        return msg
    cave = max(city_caves, key=lambda c: c["qi"])

    if not _stop_meditation(b):
        state.setdefault("next_due", {})[due_key] = now_epoch() + 600
        log.warning("洞府静修：结束已有静修失败，10 分钟后重试")
        return "结束已有静修失败，稍后重试"
    if not _stop_gathering(b):
        state.setdefault("next_due", {})[due_key] = now_epoch() + 600
        log.warning("洞府静修：结束采药失败，10 分钟后重试")
        return "结束采药失败，稍后重试"
    if not _start_meditation(b, cave["name"]):
        try:
            _restore_gather(b, state)
        except Exception as e:
            log.warning("洞府静修：进入失败后恢复采药失败：%s", e)
            state.setdefault("next_due", {})["gather"] = now_epoch() + 600
        state.setdefault("next_due", {})[due_key] = now_epoch() + 600
        log.warning("洞府静修：进入 %s 失败，10 分钟后重试", cave["name"])
        return "进入静修失败，稍后重试"

    end = now_epoch() + minutes * 60
    state["meditation_active"] = {
        "date": today,
        "start": now_epoch(),
        "end": end,
        "cave": cave["name"],
        "city": city,
    }
    state.setdefault("next_due", {})[due_key] = end
    # 静修期间禁止采药任务在同一轮或其他轮次启动
    state.setdefault("next_due", {})["gather"] = end
    msg = f"已在 {city}·{cave['name']} 开始静修，{minutes} 分钟后结束"
    log.info("洞府静修：%s", msg)
    return msg


def _restore_gather(b, state):
    from .actions import do_gather
    auto = load_json(CONFIG_DIR / "automation.json", {}) or {}
    return do_gather(b, auto.get("gather", {}) or {}, state)
