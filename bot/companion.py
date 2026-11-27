import re

from .util import fmt_epoch, log, now_epoch, now_str, parse_cn_minutes

START_PATTERNS = (
    r"开始静修", r"开始修炼", r"继续静修", r"开始闭关", r"^静修$", r"^(?!结束).*静修.*$",
)


def _elapsed_cap(text):
    m = re.search(r"已静修\s*([^/\n]+?)\s*/\s*上限\s*([^\n]+)", text or "")
    if not m:
        return None, None
    return parse_cn_minutes(m.group(1)), parse_cn_minutes(m.group(2))


def _start_cultivation(card):
    for pattern in START_PATTERNS:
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


def do_companion(b, cfg, state):
    """维护已有道侣的静修：只重开静修，不自动寻找、安置或赠丹。"""
    cap_cfg = int(cfg.get("cap_hours", 6) or 6) * 60
    margin = int(cfg.get("restart_margin_minutes", 2) or 0)
    retry = int(cfg.get("retry_minutes", 10) or 10)

    b.goto("/companion", wait_ms=1500)
    page = b.page
    cards = page.locator("div.card.p-4")
    total = cards.count()
    if total == 0:
        due = now_epoch() + float(cfg.get("idle_recheck_hours", 6) or 6) * 3600
        state.setdefault("next_due", {})["companion"] = due
        msg = "未发现道侣（自动寻找已关闭）"
        log.info("道侣：%s", msg)
        return msg

    results = []
    dues = []
    for i in range(total):
        card = cards.nth(i)
        try:
            text = card.inner_text()
        except Exception:
            continue
        name = ""
        try:
            name = card.locator("h3").first.inner_text().strip()
        except Exception:
            pass
        if not name:
            continue

        if "静修中" in text:
            elapsed, cap = _elapsed_cap(text)
            cap = cap if cap is not None else cap_cfg
            if elapsed is None:
                due = now_epoch() + retry * 60
                results.append(f"{name} 静修中（未解析进度）")
            else:
                remain = max(0, cap - elapsed)
                due = now_epoch() + max(60, (remain - margin) * 60)
                results.append(f"{name} 静修中，剩余 {remain} 分钟")
            dues.append(due)
            continue

        if "已满级" in text or "满级" in text:
            results.append(f"{name} 已满级")
            continue

        if _start_cultivation(card):
            page.wait_for_timeout(1800)
            try:
                text2 = card.inner_text()
            except Exception:
                text2 = ""
            elapsed, cap = _elapsed_cap(text2)
            if elapsed is not None:
                cap = cap if cap is not None else cap_cfg
                remain = max(0, cap - elapsed)
                due = now_epoch() + max(60, (remain - margin) * 60)
                results.append(f"{name} 已重新静修，剩余 {remain} 分钟")
            else:
                due = now_epoch() + retry * 60
                results.append(f"{name} 已点击开始静修，待确认")
        else:
            due = now_epoch() + retry * 60
            results.append(f"{name} 闲置但未找到开始静修按钮（不自动安置）")
        dues.append(due)

    due = min(dues) if dues else now_epoch() + float(cfg.get("idle_recheck_hours", 6) or 6) * 3600
    state.setdefault("next_due", {})["companion"] = due
    state["companion_checked_at"] = now_str()
    msg = "；".join(results) if results else "无可处理道侣"
    log.info("道侣：%s；下次 %s", msg, fmt_epoch(due))
    return msg
