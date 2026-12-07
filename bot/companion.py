import re

from .util import fmt_epoch, log, now_epoch, now_str, parse_cn_minutes

START_PATTERNS = (
    r"开始静修", r"开始修炼", r"继续静修", r"开始闭关", r"^静修$", r"^(?!结束).*静修.*$",
)
END_PATTERNS = (r"结束静修", r"结束修炼", r"领取静修", r"结算静修", r"领取奖励")


def _elapsed_cap(text):
    m = re.search(r"已静修\s*([^/\n]+?)\s*/\s*上限\s*([^\n]+)", text or "")
    if not m:
        return None, None
    return parse_cn_minutes(m.group(1)), parse_cn_minutes(m.group(2))


def _click_button(card, patterns):
    for pattern in patterns:
        btn = card.get_by_role("button", name=re.compile(pattern))
        for i in range(btn.count()):
            el = btn.nth(i)
            try:
                if el.is_visible() and el.is_enabled():
                    el.click()
                    return True
            except Exception:
                continue
    return False


def _start_cultivation(card):
    return _click_button(card, START_PATTERNS)


def _end_cultivation(card):
    return _click_button(card, END_PATTERNS)


def _snapshot(page, cap_cfg):
    cards = page.locator("div.card.p-4")
    out = []
    for i in range(cards.count()):
        card = cards.nth(i)
        try:
            text = card.inner_text()
        except Exception:
            continue
        try:
            name = card.locator("h3").first.inner_text().strip()
        except Exception:
            name = ""
        if not name:
            continue
        maxed = "满级" in text
        active = "静修中" in text
        elapsed, cap = _elapsed_cap(text)
        cap = cap if cap is not None else cap_cfg
        remain = max(0, cap - elapsed) if active and elapsed is not None else None
        out.append({
            "card": card,
            "name": name,
            "text": text,
            "active": active,
            "maxed": maxed,
            "cap": cap,
            "remain": remain,
        })
    return out


def _click_global(page, pattern):
    btns = page.get_by_role("button", name=re.compile(pattern))
    for i in range(btns.count()):
        el = btns.nth(i)
        try:
            if el.is_visible() and el.is_enabled():
                el.click()
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=15000)
                except Exception:
                    pass
                page.wait_for_timeout(1800)
                return True
        except Exception:
            continue
    return False


def do_companion(b, cfg, state):
    """用一键静修/一键结束维护全部道侣；只重开静修，不自动寻找、安置或赠丹。"""
    cap_cfg = int(cfg.get("cap_hours", 6) or 6) * 60
    margin = int(cfg.get("restart_margin_minutes", 2) or 0)
    retry = int(cfg.get("retry_minutes", 10) or 10)

    b.goto("/companion", wait_ms=1500)
    page = b.page
    infos = _snapshot(page, cap_cfg)
    if not infos:
        due = now_epoch() + float(cfg.get("idle_recheck_hours", 6) or 6) * 3600
        state.setdefault("next_due", {})["companion"] = due
        msg = "未发现道侣（自动寻找已关闭）"
        log.info("道侣：%s", msg)
        return msg

    results = []

    def active():
        return [x for x in _snapshot(page, cap_cfg) if x["active"]]

    def idle():
        return [x for x in _snapshot(page, cap_cfg) if not x["active"] and not x["maxed"]]

    # 1) 有已到上限的，先逐卡结束；有闲置的同时只启动闲置
    capped = [x for x in active() if x["remain"] is not None and x["remain"] <= 0]
    pending_idle = idle()
    if capped and pending_idle:
        for x in capped:
            if _end_cultivation(x["card"]):
                page.wait_for_timeout(1600)
        if _click_global(page, r"^一键静修$"):
            results.append("一键静修已启动闲置道侣")
        else:
            for x in idle():
                if _start_cultivation(x["card"]):
                    page.wait_for_timeout(1200)
            results.append("已启动闲置道侣")

    # 2) 有闲置就走一键静修
    idle_now = idle()
    if idle_now:
        if _click_global(page, r"^一键静修$"):
            results.append("一键静修已启动 %s 个道侣" % len(idle_now))
        else:
            for x in idle_now:
                if _start_cultivation(x["card"]):
                    page.wait_for_timeout(1200)
            results.append("已逐卡启动闲置道侣")

    # 3) 全部在修且都到上限：一键结束 + 一键静修
    act = active()
    if act and all(x["remain"] is not None and x["remain"] <= 0 for x in act):
        if _click_global(page, r"^一键结束静修$"):
            results.append("一键结束静修")
            if not _click_global(page, r"^一键静修$"):
                for x in idle():
                    if _start_cultivation(x["card"]):
                        page.wait_for_timeout(1200)
                results.append("已逐卡重新静修")
            else:
                results.append("一键静修已重新开始")
        else:
            for x in act:
                if _end_cultivation(x["card"]):
                    page.wait_for_timeout(1200)
            if idle():
                if _click_global(page, r"^一键静修$"):
                    results.append("一键静修已重新开始")
                else:
                    for x in idle():
                        if _start_cultivation(x["card"]):
                            page.wait_for_timeout(1200)
                    results.append("已逐卡重新静修")

    infos = _snapshot(page, cap_cfg)
    act = [x for x in infos if x["active"]]
    idle_now = [x for x in infos if not x["active"] and not x["maxed"]]
    maxed = [x for x in infos if x["maxed"]]
    if act:
        rems = [x["remain"] if x["remain"] is not None else x["cap"] for x in act]
        remain = max(rems)
        due = now_epoch() + max(60, (remain - margin) * 60)
        results.append("；".join(f"{x['name']} 剩余 {x['remain']} 分钟" for x in act))
    elif idle_now:
        due = now_epoch() + retry * 60
        results.append("仍有闲置道侣，稍后重试")
    elif maxed:
        due = now_epoch() + float(cfg.get("idle_recheck_hours", 6) or 6) * 3600
        results.append("道侣均已满级")
    else:
        due = now_epoch() + retry * 60
        results.append("未读取到道侣状态，稍后重试")

    state.setdefault("next_due", {})["companion"] = due
    state["companion_checked_at"] = now_str()
    msg = "；".join(results) if results else "无可处理道侣"
    log.info("道侣：%s；下次 %s", msg, fmt_epoch(due))
    return msg
