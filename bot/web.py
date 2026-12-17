import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .advice import poll_all_advice, start_advice_poller
from .live import poll_all, start_poller
from .runner import TASKS, _cfg_for, _due_at, _enabled
from .sell import sell_advice_for
from .trade import load_trade_cfg, run_transfer
from .util import (
    BASE_DIR,
    STATE_DIR,
    load_accounts,
    load_json,
    load_state,
    log,
    now_str,
    pid_alive,
    setup_logging,
)

TRADE_LOCK = threading.Lock()


DESKTOP_PROCS = ("gnome-shell", "gnome-session", "xfce4-session", "plasmashell",
                 "mate-session", "Xorg")
DISPLAY_KEYS = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY")


def _display_env():
    """面板常驻在无图形会话的服务里，打开可视窗口前补上桌面会话的显示环境。"""
    env = {k: os.environ[k] for k in DISPLAY_KEYS if os.environ.get(k)}
    if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
        return env
    uid = os.getuid()
    best = None
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
            with open(f"/proc/{pid}/environ", "rb") as f:
                raw = f.read()
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().decode("utf-8", "replace")
        except Exception:
            continue
        items = dict(x.split("=", 1) for x in raw.decode("utf-8", "replace").split("\0")
                     if "=" in x)
        if not items.get("DISPLAY") and not items.get("WAYLAND_DISPLAY"):
            continue
        score = sum(2 for k in DESKTOP_PROCS if k in cmd) + (1 if items.get("XAUTHORITY") else 0)
        if best is None or score > best[0]:
            best = (score, items)
    if best:
        items = best[1]
        return {k: items[k] for k in DISPLAY_KEYS if items.get(k)}
    return env


def _log_tail(n=25):
    out = []
    try:
        with open(BASE_DIR / "logs" / "bot.log", "r", encoding="utf-8", errors="replace") as f:
            out = [x.rstrip() for x in f.readlines()[-n:]]
    except Exception:
        pass
    return out


def build_status():
    auto, accounts = load_accounts()
    hb = load_json(STATE_DIR / "heartbeat.json", {}) or {}
    hb_age = None
    if hb.get("epoch"):
        hb_age = round(time.time() - float(hb["epoch"]), 1)
    pending = load_json(STATE_DIR / "captcha_pending.json", None)
    cap_mtime = None
    try:
        cap_mtime = int((STATE_DIR / "captcha.png").stat().st_mtime)
    except Exception:
        pass

    accs = []
    for acct in accounts:
        name = acct["name"]
        enabled = bool(acct.get("enabled", True))
        cfg = _cfg_for(auto, acct)
        st = load_state(name)
        dues = [_due_at(st, k) for k, _, ck, _ in TASKS if _enabled(cfg, ck)]
        dues = [d for d in dues if d > 0]
        next_epoch = min(dues) if dues else None
        results = st.get("last_cycle_results") or {}
        errors = [
            f"{k}：{v}" for k, v in results.items()
            if isinstance(v, str) and v.startswith("error")
        ]
        status = dict(st.get("status") or {})
        live = load_json(STATE_DIR / f"live-{name}.json", None)
        live_at = None
        live_error = None
        if live:
            live_at = live.get("at")
            if live.get("needs_login"):
                live_error = "登录已失效，等待机器人重登"
                errors.append(live_error)
            elif live.get("error"):
                live_error = live["error"]
            else:
                for k in ("realm", "spirit", "stones"):
                    if live.get(k) is not None:
                        status[k] = live[k]
                if live.get("has_pill_section") is False:
                    status["pill"] = None
                elif live.get("pill") is not None:
                    status["pill"] = live["pill"]
                if live.get("advice") is not None:
                    status["advice"] = live["advice"]
        manual = False
        try:
            lock = STATE_DIR / f"manual-{name}.lock"
            if lock.exists():
                info = load_json(lock, {}) or {}
                pid = info.get("pid")
                if pid:
                    manual = pid_alive(pid)
                else:
                    manual = time.time() - lock.stat().st_mtime < 6 * 3600
        except Exception:
            manual = True
        if not enabled:
            kind, kind_label = "disabled", "已禁用"
        elif pending and pending.get("account") == name:
            kind, kind_label = "captcha", "待验证码"
        elif manual:
            kind, kind_label = "manual", "手动操作中"
        elif errors:
            kind, kind_label = "error", "异常"
        elif hb_age is not None and hb_age > 600:
            kind, kind_label = "offline", "离线"
        else:
            kind, kind_label = "ok", "正常"
        advice_data = load_json(STATE_DIR / f"advice-{name}.json", None)
        accs.append({
            "name": name,
            "enabled": enabled,
            "manual": manual,
            "advice_data": advice_data,
            "kind": kind,
            "kind_label": kind_label,
            "errors": errors,
            "main_recipe": st.get("main_recipe"),
            "realm": status.get("realm"),
            "spirit": status.get("spirit"),
            "pill": status.get("pill"),
            "stones": status.get("stones"),
            "advice": status.get("advice"),
            "status_at": live_at or status.get("at"),
            "live_at": live_at,
            "live_error": live_error,
            "last_cycle_at": st.get("last_cycle_at"),
            "next_epoch": next_epoch,
            "next_wake_at": st.get("next_wake_at"),
            "tasks": [
                {"name": label, "result": results.get(label, "—")}
                for _, label, ck, _ in TASKS
                if _enabled(cfg, ck)
            ],
        })

    overall = "ok"
    if pending:
        overall = "captcha"
    elif any(a["kind"] in ("error", "offline") for a in accs):
        overall = "error"
    try:
        tcfg = load_trade_cfg()
        trade = {
            "budget": int(tcfg.get("daily_budget_stones", 10000)),
            "main": tcfg.get("main"),
            "sellers": tcfg.get("sellers") or [],
        }
    except Exception:
        trade = {"budget": 10000, "main": None, "sellers": []}
    return {
        "now": now_str(),
        "now_epoch": time.time(),
        "heartbeat": hb,
        "heartbeat_age": hb_age,
        "captcha_pending": pending,
        "captcha_mtime": cap_mtime,
        "overall": overall,
        "accounts": accs,
        "trade": trade,
        "log_tail": _log_tail(),
    }


INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>小小丹师 · 挂机面板</title>
<style>
:root{--bg:#080d16;--card:#101a2b;--card2:#0d1625;--line:rgba(255,255,255,.08);--text:#e8eef8;--muted:#8ea0b8;--green:#2fbf8f;--green2:#1e8f6b;--amber:#f2b45c;--red:#ef6b6b;--blue:#6aa9ff}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;background:radial-gradient(1200px 600px at 15% -10%,#13233c 0,transparent 60%),radial-gradient(900px 500px at 100% 0,#122035 0,transparent 55%),var(--bg);color:var(--text);font:14px/1.55 "Segoe UI",system-ui,-apple-system,"Microsoft YaHei",sans-serif}
header{position:sticky;top:0;z-index:5;display:flex;align-items:center;justify-content:space-between;gap:16px;padding:16px 26px;background:rgba(8,13,22,.78);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
h1{font-size:17px;margin:0;letter-spacing:.5px;font-weight:650}
h1 small{color:var(--muted);font-weight:400;margin-left:10px;font-size:12px}
.head-right{display:flex;align-items:center;gap:12px;color:var(--muted);font-size:12px}
.badge{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:600;border:1px solid transparent}
.badge::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.badge.ok{color:var(--green);background:rgba(47,191,143,.12);border-color:rgba(47,191,143,.3)}
.badge.error{color:var(--red);background:rgba(239,107,107,.12);border-color:rgba(239,107,107,.35)}
.badge.captcha{color:var(--amber);background:rgba(242,180,92,.12);border-color:rgba(242,180,92,.35)}
.badge.offline{color:var(--muted);background:rgba(255,255,255,.06);border-color:var(--line)}
.badge.disabled{color:var(--muted);background:rgba(255,255,255,.05);border-color:var(--line)}
.badge.manual{color:var(--blue);background:rgba(106,169,255,.12);border-color:rgba(106,169,255,.35)}
.open-row{display:flex;align-items:center;gap:10px;margin-top:12px;padding-top:10px;border-top:1px solid var(--line)}
.advice-box{margin-top:10px;border:1px solid rgba(242,180,92,.22);border-radius:10px;padding:8px 10px;background:rgba(242,180,92,.045)}
.advice-box summary{cursor:pointer;color:#f4d7a4;font-size:12.5px;font-weight:650;list-style:none}
.advice-box summary::-webkit-details-marker{display:none}
.advice-box summary::before{content:"▸ ";color:var(--amber)}
.advice-box[open] summary::before{content:"▾ "}
.adv-row{font-size:12px;color:#cbd7e6;margin-top:5px}
.adv-row b{color:#fff}
.adv-row.muted{color:var(--muted);font-size:11.5px}
.adv-sell{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.adv-chip{background:rgba(255,255,255,.06);border:1px solid var(--line);border-radius:8px;padding:3px 7px;font-size:11.5px;color:#cbd7e6}
.sell-btn{margin-top:9px;background:linear-gradient(180deg,#b07a2e,#8a5a1c);border:1px solid rgba(242,180,92,.5);color:#fff;border-radius:10px;padding:7px 12px;font-weight:650;cursor:pointer;font-size:12px}
.sell-btn:hover{filter:brightness(1.08)}
.sell-modal{width:min(680px,94vw);max-height:84vh;display:flex;flex-direction:column}
.sell-scroll{overflow:auto;margin-top:8px;border-top:1px solid var(--line);padding-top:8px}
.sell-item{display:flex;justify-content:space-between;gap:12px;font-size:12.5px;padding:3px 0;color:#dbe6f4}
.sell-sub{margin-top:12px;font-size:12px;color:var(--amber);font-weight:650}
.sell-sec{margin-top:8px;font-size:11.5px;color:var(--muted)}
.sell-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px}
.open-btn{background:linear-gradient(180deg,var(--green2),#177a5b);border:1px solid rgba(47,191,143,.42);color:#fff;border-radius:10px;padding:7px 14px;font-weight:650;cursor:pointer;font-size:12.5px}
.open-btn:hover{filter:brightness(1.08)}
.open-btn:disabled{opacity:.55;cursor:default}
.small{font-size:11.5px}
main{padding:22px 26px 60px;max-width:1500px;margin:0 auto}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(370px,1fr));gap:16px}
.card{background:linear-gradient(180deg,rgba(255,255,255,.02),transparent),var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 16px 14px;box-shadow:0 10px 30px rgba(0,0,0,.25)}
.card.err{border-color:rgba(239,107,107,.35)}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:10px}
.name{font-size:16px;font-weight:700;letter-spacing:.3px}
.sub{color:var(--muted);font-size:12px;margin-top:2px}
.row{display:flex;justify-content:space-between;gap:10px;font-size:12.5px;margin:8px 0}
.row b{font-weight:600}
.muted{color:var(--muted)}
.advice{margin:10px 0 6px;padding:9px 12px;border-radius:10px;background:rgba(106,169,255,.08);border:1px solid rgba(106,169,255,.22);color:#cfe0ff;font-size:12.5px}
.advice.good{background:rgba(47,191,143,.1);border-color:rgba(47,191,143,.3);color:#c7f4e3}
.bar{height:7px;border-radius:999px;background:rgba(255,255,255,.07);overflow:hidden;margin:4px 0 2px}
.bar>i{display:block;height:100%;background:linear-gradient(90deg,var(--green2),var(--green));border-radius:999px}
.tasks{margin-top:10px;border-top:1px solid var(--line);padding-top:8px}
.task{display:flex;gap:8px;font-size:12.5px;padding:3px 0;align-items:flex-start}
.task .k{color:var(--muted);min-width:38px;flex:none}
.task .v{color:var(--text);word-break:break-all}
.task .v.bad{color:var(--red)}
.foot{margin-top:10px;padding-top:8px;border-top:1px solid var(--line);display:flex;justify-content:space-between;color:var(--muted);font-size:11.5px}
.countdown{font-variant-numeric:tabular-nums;color:var(--blue)}
.logs{margin-top:22px}
.logs h2{font-size:13px;color:var(--muted);font-weight:600;margin:0 0 8px}
pre{background:var(--card2);border:1px solid var(--line);border-radius:12px;padding:12px 14px;max-height:260px;overflow:auto;font:12px/1.5 Consolas,"Courier New",monospace;color:#a9bfd8;white-space:pre-wrap;word-break:break-all}
.overlay{position:fixed;inset:0;background:rgba(3,7,12,.72);backdrop-filter:blur(4px);display:none;align-items:center;justify-content:center;z-index:20}
.overlay.show{display:flex}
.modal{width:min(420px,92vw);background:var(--card);border:1px solid rgba(242,180,92,.35);border-radius:16px;padding:18px;box-shadow:0 30px 80px rgba(0,0,0,.5)}
.modal h3{margin:0 0 4px;font-size:15px}
.modal p{margin:0 0 12px;color:var(--muted);font-size:12.5px}
.modal img{width:100%;border-radius:10px;background:#fff;display:block;margin-bottom:10px}
.modal .line{display:flex;gap:8px}
.modal input{flex:1;background:#0a1320;border:1px solid var(--line);border-radius:10px;padding:10px 12px;color:var(--text);font-size:16px;letter-spacing:6px;text-align:center;outline:none}
.modal input.trade-input{font-size:14px;letter-spacing:0;text-align:left;padding:8px 12px}
.modal button{background:var(--green2);border:0;color:#fff;border-radius:10px;padding:0 16px;font-size:14px;font-weight:600;cursor:pointer}
.modal button:disabled{opacity:.5;cursor:default}
.msg{margin-top:8px;font-size:12px;color:var(--amber);min-height:18px}
button.ghost{background:transparent;border:1px solid var(--line);color:var(--muted);border-radius:8px;padding:4px 10px;cursor:pointer;font-size:12px}
button.ghost:hover{color:var(--text);border-color:rgba(255,255,255,.2)}
</style>
</head>
<body>
<header>
  <div>
    <h1>小小丹师 · 挂机面板 <small id="subtitle">状态与建议每 10 分钟同步 · 立即刷新可即时更新</small></h1>
  </div>
  <div class="head-right">
    <button class="ghost" onclick="openTrade()" id="tradeBtn">丹盟输送</button>
    <button class="ghost" onclick="refreshNow()" id="refreshBtn">立即刷新</button>
    <span id="heartbeat" class="muted">心跳 —</span>
    <span id="updated" class="muted">—</span>
    <span id="overall" class="badge ok">正常</span>
  </div>
</header>
<main>
  <div id="cards" class="grid"></div>
  <section class="logs">
    <h2>最近日志 <button class="ghost" onclick="toggleLogs()" id="logBtn">收起</button></h2>
    <pre id="logs"></pre>
  </section>
</main>

<div id="captchaOverlay" class="overlay">
  <div class="modal">
    <h3>需要人工验证码</h3>
    <p id="captchaTip">请查看图片并输入 4 位数字，提交后机器人会自动继续登录。</p>
    <img id="captchaImg" alt="验证码">
    <div class="line">
      <input id="captchaInput" inputmode="numeric" maxlength="4" placeholder="输入验证码">
      <button id="captchaBtn" onclick="submitCaptcha()">提交</button>
    </div>
    <div class="msg" id="captchaMsg"></div>
  </div>
</div>

<div id="sellOverlay" class="overlay">
  <div class="modal sell-modal">
    <h3>按建议出售 · 二次确认</h3>
    <p id="sellTip">该操作会真实出售物品，不可撤销。</p>
    <div class="sell-scroll">
      <div id="sellItems"></div>
      <div class="sell-sub">出售后储物袋</div>
      <div id="sellBag"></div>
    </div>
    <div class="msg" id="sellMsg"></div>
    <div class="line" style="margin-top:12px;justify-content:flex-end">
      <button class="ghost" onclick="closeSell()">取消</button>
      <button id="sellConfirm" onclick="confirmSell()">确认出售</button>
    </div>
  </div>
</div>

<div id="tradeOverlay" class="overlay">
  <div class="modal sell-modal">
    <h3>丹盟输送 · 手动触发</h3>
    <p id="tradeTip">小号先上架种子，主号再买入；真实交易，不可撤销。</p>
    <div class="line">
      <input id="tradeBudget" class="trade-input" type="number" min="1" step="1000">
      <button id="tradePreview" onclick="previewTrade()">预览计划</button>
    </div>
    <div class="sell-scroll"><div id="tradeItems"></div></div>
    <div class="msg" id="tradeMsg"></div>
    <div class="line" style="margin-top:12px;justify-content:flex-end">
      <button class="ghost" onclick="closeTrade()">取消</button>
      <button id="tradeConfirm" onclick="confirmTrade()" disabled>确认输送</button>
    </div>
  </div>
</div>

<script>
let DATA = null;
let COUNTDOWN = {};
let logsOpen = true;
let SELL_ACCOUNT = null;
let TRADE_PLAN = null;
const REFRESH_MS = 10000;
const ADVICE_OPEN = new Set();

function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function fmtCountdown(epoch){
  if(!epoch) return '—';
  const d = epoch - Date.now()/1000;
  if(d <= 0) return '已到期，即将处理';
  const h = Math.floor(d/3600), m = Math.floor((d%3600)/60), s = Math.floor(d%60);
  if(h>0) return h+' 小时 '+m+' 分后';
  if(m>0) return m+' 分 '+s+' 秒后';
  return Math.max(0,s)+' 秒后';
}
function setOverall(kind,label){
  const el=document.getElementById('overall');
  el.className='badge '+kind; el.textContent=label;
}
function toggleLogs(){
  logsOpen=!logsOpen;
  document.getElementById('logs').style.display=logsOpen?'block':'none';
  document.getElementById('logBtn').textContent=logsOpen?'收起':'展开';
}
function render(){
  if(!DATA) return;
  const keepY = window.scrollY;
  document.getElementById('updated').textContent='更新 '+DATA.now;
  const hb=DATA.heartbeat_age;
  document.getElementById('heartbeat').textContent = (hb==null?'心跳 —':('心跳 '+(hb<60?Math.round(hb)+' 秒前':Math.round(hb/60)+' 分钟前')));
  const o=DATA.overall;
  if(o==='captcha') setOverall('captcha','待验证码');
  else if(o==='error') setOverall('error','异常');
  else setOverall('ok','正常');

  const wrap=document.getElementById('cards');
  wrap.innerHTML='';
  DATA.accounts.forEach(a=>{
    const card=document.createElement('div');
    card.className='card'+(a.kind==='error'?' err':'');
    const head=document.createElement('div'); head.className='card-head';
    const left=document.createElement('div');
    const nm=document.createElement('div'); nm.className='name'; nm.textContent=a.name;
    const sub=document.createElement('div'); sub.className='sub';
    sub.textContent=[a.realm||'', a.main_recipe?('主丹方 '+a.main_recipe):'未学会丹方'].filter(Boolean).join(' · ');
    left.append(nm,sub);
    const b=document.createElement('span'); b.className='badge '+a.kind; b.textContent=a.kind_label;
    head.append(left,b); card.append(head);

    if(a.advice){
      const adv=document.createElement('div');
      adv.className='advice'+(a.advice.startsWith('可突破')?' good':'');
      adv.textContent=a.advice; card.append(adv);
    }
    if(a.live_error){
      const le=document.createElement('div');
      le.className='advice';
      le.style.background='rgba(239,107,107,.08)';
      le.style.borderColor='rgba(239,107,107,.3)';
      le.style.color='#ffd0d0';
      le.textContent='状态同步：'+a.live_error;
      card.append(le);
    }

    if(a.spirit){
      const p=Math.max(0,Math.min(100, Math.round(100*a.spirit.cur/Math.max(1,a.spirit.max))));
      const bar=document.createElement('div'); bar.className='bar';
      const fill=document.createElement('i'); fill.style.width=p+'%'; bar.append(fill);
      const row=document.createElement('div'); row.className='row';
      row.innerHTML='<span class="muted">灵气</span><b>'+a.spirit.cur+' / '+a.spirit.max+'（'+p+'%）</b>';
      card.append(row,bar);
    }
    const info=document.createElement('div'); info.className='row';
    const parts=[];
    if(a.pill) parts.push('突破丹药 '+a.pill.name+' '+a.pill.have+'/'+a.pill.need);
    if(a.stones!=null) parts.push('灵石 '+a.stones);
    info.innerHTML='<span class="muted">'+parts.join(' · ')+'</span>';
    card.append(info);

    const cd=document.createElement('div'); cd.className='row';
    cd.innerHTML='<span class="muted">下次唤醒</span><b class="countdown" data-count="'+a.name+'"></b>';
    COUNTDOWN[a.name]=a.next_epoch; card.append(cd);

    const tasks=document.createElement('div'); tasks.className='tasks';
    a.tasks.forEach(t=>{
      const r=document.createElement('div'); r.className='task';
      const k=document.createElement('span'); k.className='k'; k.textContent=t.name;
      const v=document.createElement('span'); v.className='v'+(String(t.result).startsWith('error')?' bad':'');
      v.textContent=t.result; v.title=t.result;
      r.append(k,v); tasks.append(r);
    });
    card.append(tasks);

    const foot=document.createElement('div'); foot.className='foot';
    foot.innerHTML='<span>状态 '+(a.live_at||'—')+' · 巡检 '+(a.last_cycle_at||'—')+'</span><span>'+(a.kind_label)+'</span>';
    card.append(foot);

    const ad=a.advice_data;
    if(ad && !ad.needs_login && !ad.error){
      const det=document.createElement('details'); det.className='advice-box';
      det.open = ADVICE_OPEN.has(a.name);
      det.addEventListener('toggle', ()=>{
        if(det.open) ADVICE_OPEN.add(a.name); else ADVICE_OPEN.delete(a.name);
      });
      const sum=document.createElement('summary');
      sum.textContent = ad.sell_total ? ('升级建议 · 预计可回笼 '+ad.sell_total+' 灵石') : '升级建议';
      det.append(sum);
      const content=document.createElement('div');
      const rows=[];
      if(ad.next_map) rows.push('<div class="adv-row">下一地图门槛 <b>'+esc(ad.next_map)+'</b>'+(ad.pill_locked?'；丹药暂不出售':'')+'</div>');
      if(ad.prev_main) rows.push('<div class="adv-row">上一主方：<b>'+esc(ad.prev_main)+'</b>（继续炼制，次优先；灵田种子回退保留10）</div>');
      if(ad.bottleneck) rows.push('<div class="adv-row">主方瓶颈：<b>'+esc(ad.bottleneck.name)+'</b> 仅 '+ad.bottleneck.count+' 个（全部保留）；其余主方药材各留 '+ad.reserve+'</div>');
      if(ad.protected && ad.protected.length) rows.push('<div class="adv-row">短板药材全部保留，不参与出售：<b>'+ad.protected.map(m=>esc(m)).join('、')+'</b></div>');
      if(ad.seed_kept && ad.seed_kept.length) rows.push('<div class="adv-row">保留普通种子（各10）：'+ad.seed_kept.map(m=>esc(m)).join('、')+'</div>');
      if(ad.beast_seed_kept && ad.beast_seed_kept.length) rows.push('<div class="adv-row">保留灵兽种子（各10）：'+ad.beast_seed_kept.map(m=>esc(m)).join('、')+'</div>');
      if(ad.sell && ad.sell.length){
        rows.push('<div class="adv-row">建议出售合计 <b>'+ad.sell_total+'</b> 灵石，卖后约 '+ad.after_stones+'：</div>');
        const chips=ad.sell.map(x=>'<span class="adv-chip">'+esc(x.name)+' 卖'+x.qty+'×'+x.price+'='+x.subtotal+'</span>').join('');
        rows.push('<div class="adv-sell">'+chips+'</div>');
      }else{
        rows.push('<div class="adv-row muted">暂无可出售富余</div>');
      }
      if(ad.target_recipe){
        const tr=ad.target_recipe;
        let s='目标丹方 <b>'+esc(tr.name)+'</b> '+tr.price+' 灵石，卖后'+(tr.affordable_after?'可购买':'还差 '+tr.gap_after);
        if(tr.missing && tr.missing.length) s+='；材料未获取：'+tr.missing.map(m=>esc(m)).join('、')+'（建议先到 '+esc(ad.next_map||'新地图')+'）';
        rows.push('<div class="adv-row">'+s+'</div>');
      }
      if(ad.target_furnace){
        const tf=ad.target_furnace;
        rows.push('<div class="adv-row">丹炉 '+esc(tf.name)+' '+tf.price+' 灵石：'+esc(tf.verdict)+'</div>');
      }
      (ad.notes||[]).forEach(n=>rows.push('<div class="adv-row muted">'+esc(n)+'</div>'));
      rows.push('<div class="adv-row muted">建议更新：'+esc(ad.at||'—')+'（只读建议，出售需二次确认）</div>');
      content.innerHTML=rows.join('');
      if(ad.sell && ad.sell.length){
        const sbtn=document.createElement('button');
        sbtn.className='sell-btn';
        sbtn.textContent='按建议出售（约 +'+ad.sell_total+' 灵石）';
        sbtn.onclick=()=>openSell(a.name);
        content.append(sbtn);
      }
      det.append(content); card.append(det);
    }else if(ad && (ad.needs_login || ad.error)){
      const le=document.createElement('div'); le.className='advice';
      le.style.background='rgba(239,107,107,.08)'; le.style.borderColor='rgba(239,107,107,.3)';
      le.textContent='升级建议暂不可用：'+(ad.needs_login?'登录失效':ad.error);
      card.append(le);
    }

    const openRow=document.createElement('div'); openRow.className='open-row';
    const btn=document.createElement('button'); btn.className='open-btn';
    btn.textContent = a.manual ? '手动操作中' : '进入游戏';
    btn.disabled = !!a.manual;
    btn.onclick = ()=>openGame(a.name, btn);
    const hint=document.createElement('span'); hint.className='muted small';
    hint.textContent = a.manual ? '关闭浏览器后自动恢复挂机' : '用该账号会话打开可视窗口手动操作';
    openRow.append(btn,hint);
    card.append(openRow);
    wrap.append(card);
  });
  document.getElementById('logs').textContent=(DATA.log_tail||[]).join('\n');
  updateCountdowns();
  updateCaptcha();
  window.scrollTo(0, keepY);
}
function updateCountdowns(){
  document.querySelectorAll('[data-count]').forEach(el=>{
    el.textContent=fmtCountdown(COUNTDOWN[el.dataset.count]);
  });
}
function updateCaptcha(){
  const ov=document.getElementById('captchaOverlay');
  const p=DATA && DATA.captcha_pending;
  if(p){
    ov.classList.add('show');
    const img=document.getElementById('captchaImg');
    const url='/api/captcha?v='+(DATA.captcha_mtime||Date.now());
    if(img.dataset.url!==url){ img.src=url; img.dataset.url=url; }
    document.getElementById('captchaTip').textContent='账号 '+(p.account||'')+' 登录需要验证码：请输入图片中的 4 位数字。';
  }else{
    ov.classList.remove('show');
    document.getElementById('captchaMsg').textContent='';
  }
}
async function submitCaptcha(){
  const inp=document.getElementById('captchaInput');
  const btn=document.getElementById('captchaBtn');
  const msg=document.getElementById('captchaMsg');
  const code=(inp.value||'').replace(/\D/g,'').slice(0,4);
  if(code.length!==4){msg.textContent='请输入 4 位数字';return;}
  btn.disabled=true; msg.textContent='提交中…';
  try{
    const r=await fetch('/api/captcha',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code})});
    const j=await r.json();
    if(j.ok){ msg.textContent='已提交，机器人将继续登录…'; inp.value=''; }
    else { msg.textContent=j.error||'提交失败'; }
  }catch(e){ msg.textContent='提交失败：'+e; }
  btn.disabled=false;
}
async function refreshNow(){
  const b=document.getElementById('refreshBtn');
  b.disabled=true; b.textContent='刷新中…';
  try{ await fetch('/api/refresh',{method:'POST'}); }catch(e){}
  b.disabled=false; b.textContent='立即刷新';
  await poll();
}
function renderSellBag(bag){
  const wrap=document.getElementById('sellBag');
  wrap.innerHTML='';
  Object.keys(bag||{}).forEach(sec=>{
    const h=document.createElement('div'); h.className='sell-sec'; h.textContent=sec; wrap.append(h);
    const chips=document.createElement('div'); chips.className='sell-chips';
    Object.entries(bag[sec]||{}).forEach(([n,c])=>{
      const s=document.createElement('span'); s.className='adv-chip'; s.textContent=n+' ×'+c; chips.append(s);
    });
    wrap.append(chips);
  });
}
function openSell(name){
  const a=(DATA.accounts||[]).find(x=>x.name===name);
  const ad=a&&a.advice_data;
  if(!ad || !ad.sell || !ad.sell.length){ alert('暂无可出售项'); return; }
  SELL_ACCOUNT=name;
  document.getElementById('sellTip').textContent='账号 '+name+'：将按建议出售 '+ad.sell.length+' 项，预计 +'+ad.sell_total+' 灵石。此操作会真实出售，不可撤销。';
  const items=document.getElementById('sellItems'); items.innerHTML='';
  ad.sell.forEach(x=>{
    const d=document.createElement('div'); d.className='sell-item';
    d.innerHTML='<span>'+esc(x.name)+' <span class="muted">×'+x.qty+'</span></span><span>'+x.price+' × '+x.qty+' = <b>'+x.subtotal+'</b></span>';
    items.append(d);
  });
  renderSellBag(ad.bag_after);
  document.getElementById('sellMsg').textContent='';
  const btn=document.getElementById('sellConfirm'); btn.disabled=false; btn.textContent='确认出售';
  document.getElementById('sellOverlay').classList.add('show');
}
function closeSell(){
  document.getElementById('sellOverlay').classList.remove('show');
  SELL_ACCOUNT=null;
}
async function confirmSell(){
  if(!SELL_ACCOUNT) return;
  const btn=document.getElementById('sellConfirm');
  const msg=document.getElementById('sellMsg');
  btn.disabled=true; btn.textContent='出售中…';
  msg.textContent='正在按建议出售，请稍候（逐项提交）…';
  try{
    const r=await fetch('/api/sell',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({account:SELL_ACCOUNT})});
    const j=await r.json();
    if(j.ok){
      const okCount=(j.sold||[]).filter(x=>x.ok).length;
      const failCount=(j.sold||[]).filter(x=>!x.ok).length;
      msg.textContent='出售完成：成功 '+okCount+' 项'+(failCount?('，失败 '+failCount+' 项'):'')+'，+'+j.total+' 灵石；当前灵石 '+j.stones+'。';
      if(j.bag) renderSellBag(j.bag);
      btn.textContent='已完成';
      await poll();
    }else{
      msg.textContent='出售失败：'+(j.error||'未知错误');
      btn.disabled=false; btn.textContent='重试';
    }
  }catch(e){
    msg.textContent='出售请求失败：'+e;
    btn.disabled=false; btn.textContent='重试';
  }
}
function tradeBudget(){
  const v=parseInt(document.getElementById('tradeBudget').value||'0',10);
  return v>0?v:0;
}
function openTrade(){
  TRADE_PLAN=null;
  const d=(DATA&&DATA.trade)||{};
  document.getElementById('tradeBudget').value=d.budget||20000;
  document.getElementById('tradeItems').innerHTML='';
  document.getElementById('tradeMsg').textContent='';
  const c=document.getElementById('tradeConfirm'); c.disabled=true; c.textContent='确认输送';
  const p=document.getElementById('tradePreview'); p.disabled=false; p.textContent='预览计划';
  document.getElementById('tradeOverlay').classList.add('show');
}
function closeTrade(){
  document.getElementById('tradeOverlay').classList.remove('show');
  TRADE_PLAN=null;
}
function renderTrade(res, executed){
  const wrap=document.getElementById('tradeItems'); wrap.innerHTML='';
  const add=(html)=>{const d=document.createElement('div'); d.innerHTML=html; wrap.append(d);};
  const mark=(x)=> executed ? (x.ok? ' <b style="color:var(--green)">成功</b>' : ' <b style="color:var(--red)">失败'+(x.error?('：'+esc(x.error)):'')+'</b>') : '';
  add('<div class="sell-sec">主号 '+esc(res.main)+'（'+esc(res.main_name||'—')+'） · 小号 '+esc((res.sellers||[]).join('、'))+'</div>');
  (res.recipe_targets||[]).forEach(t=>{
    add('<div class="sell-item"><span>'+esc(t.recipe)+' Lv'+t.level+'</span><span>可炼 '+t.before+' → '+t.after+'（'+t.cost+' 灵石）</span></div>');
  });
  const listed=res.listed||[];
  add('<div class="sell-sub">'+(executed?'上架':'上架计划')+' '+listed.length+' 单，'+(res.plan_cost||0)+' 灵石</div>');
  listed.forEach(x=>{
    add('<div class="sell-item"><span>'+esc(x.seller)+' · '+esc(x.seed)+' ×'+x.qty+'</span><span>'+x.price+' × '+x.qty+' = <b>'+(x.qty*x.price)+'</b>'+mark(x)+'</span></div>');
  });
  const buy=res.buy||{};
  const bought=buy.bought||[];
  if(!executed && !bought.length){
    add('<div class="sell-sub">预计买入：按上架计划买入，约 '+(res.plan_cost||0)+' 灵石（确认后执行）</div>');
  }else{
    add('<div class="sell-sub">'+(executed?'买入':'预计买入')+' '+bought.length+' 笔，'+(buy.spent||0)+' 灵石</div>');
    bought.forEach(x=>{
      add('<div class="sell-item"><span>'+esc(x.seller)+' · '+esc(x.name)+' ×'+x.qty+'</span><span>'+x.price+' × '+x.qty+' = <b>'+x.cost+'</b>'+mark(x)+'</span></div>');
    });
  }
  if((res.truncated||[]).length){
    add('<div class="sell-sec">槽位或小号库存不足，未列完：'+esc(res.truncated.map(t=>t.join(' ×')).join('、'))+'</div>');
  }
}
async function previewTrade(){
  const budget=tradeBudget();
  const msg=document.getElementById('tradeMsg');
  if(!budget){ msg.textContent='请输入大于 0 的灵石预算'; return; }
  const p=document.getElementById('tradePreview');
  const c=document.getElementById('tradeConfirm');
  p.disabled=true; p.textContent='预览中…'; c.disabled=true;
  msg.textContent='正在读取丹盟与库存，请稍候…';
  try{
    const r=await fetch('/api/trade/preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({budget})});
    const j=await r.json();
    if(j.ok){
      TRADE_PLAN={budget};
      renderTrade(j.result,false);
      c.disabled=false;
      msg.textContent='预览完成，确认后才会真正上架与买入。';
    }else{
      msg.textContent='预览失败：'+(j.error||'未知错误');
    }
  }catch(e){ msg.textContent='预览请求失败：'+e; }
  p.disabled=false; p.textContent='重新预览';
}
async function confirmTrade(){
  if(!TRADE_PLAN) return;
  const budget=TRADE_PLAN.budget;
  const c=document.getElementById('tradeConfirm');
  const msg=document.getElementById('tradeMsg');
  c.disabled=true; c.textContent='输送中…';
  msg.textContent='正在上架并买入，可能需要几分钟…';
  try{
    const r=await fetch('/api/trade/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({budget})});
    const j=await r.json();
    if(j.ok){
      renderTrade(j.result,true);
      msg.textContent='输送完成：花费 '+((j.result.buy||{}).spent||0)+' 灵石。';
      c.textContent='已完成';
      TRADE_PLAN=null;
      await poll();
    }else{
      msg.textContent='输送失败：'+(j.error||'未知错误');
      c.disabled=false; c.textContent='重试';
    }
  }catch(e){
    msg.textContent='输送请求失败：'+e;
    c.disabled=false; c.textContent='重试';
  }
}
async function openGame(name, btn){
  const old=btn.textContent;
  btn.disabled=true; btn.textContent='正在打开…';
  try{
    const r=await fetch('/api/open',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({account:name})});
    const j=await r.json();
    if(j.ok){ btn.textContent='已打开（手动模式）'; }
    else { btn.disabled=false; btn.textContent=old; alert(j.error||'打开失败'); }
  }catch(e){ btn.disabled=false; btn.textContent=old; alert('打开失败：'+e); }
  poll();
}
async function poll(){
  try{
    const r=await fetch('/api/status',{cache:'no-store'});
    DATA=await r.json(); render();
  }catch(e){
    setOverall('error','面板断开');
  }
}
document.getElementById('captchaInput').addEventListener('keydown',e=>{if(e.key==='Enter') submitCaptcha();});
poll();
setInterval(poll,REFRESH_MS);
setInterval(updateCountdowns,1000);
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, content_type="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, INDEX_HTML, "text/html; charset=utf-8")
        elif self.path.startswith("/api/status"):
            try:
                self._json(build_status())
            except Exception as e:
                self._json({"error": str(e)}, 500)
        elif self.path.startswith("/api/captcha"):
            path = STATE_DIR / "captcha.png"
            if not path.exists():
                self._send(404, b"no captcha", "text/plain")
                return
            self._send(200, path.read_bytes(), "image/png")
        elif self.path.startswith("/api/logs"):
            self._json({"lines": _log_tail(80)})
        else:
            self._send(404, "not found", "text/plain")

    def do_POST(self):
        if self.path.startswith("/api/sell"):
            obj = {}
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                obj = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                obj = {}
            name = str(obj.get("account", ""))
            _, accounts = load_accounts()
            if name not in {a["name"] for a in accounts}:
                self._json({"ok": False, "error": "账号不存在"}, 404)
                return
            try:
                result = sell_advice_for(name)
                try:
                    lp = STATE_DIR / f"live-{name}.json"
                    live = load_json(lp, {}) or {}
                    if result.get("stones") is not None:
                        live["stones"] = result["stones"]
                        live["at"] = now_str()
                        save_json(lp, live)
                except Exception:
                    pass
                self._json(result)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 500)
        elif self.path.startswith("/api/refresh"):
            try:
                n = poll_all()
                a = poll_all_advice()
                self._json({"ok": True, "polled": n, "advice": a})
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 500)
        elif self.path.startswith("/api/open"):
            obj = {}
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                obj = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                obj = {}
            name = str(obj.get("account", ""))
            _, accounts = load_accounts()
            if name not in {a["name"] for a in accounts}:
                self._json({"ok": False, "error": "账号不存在"}, 404)
                return
            lock = STATE_DIR / f"manual-{name}.lock"
            if lock.exists():
                self._json({"ok": False, "error": "该账号已在手动模式"}, 409)
                return
            if getattr(sys, "frozen", False):
                cmd = [sys.executable, "open", "--account", name]
            else:
                cmd = [sys.executable, str(BASE_DIR / "bot.py"), "open", "--account", name]
            minutes = obj.get("minutes")
            if minutes:
                cmd += ["--minutes", str(minutes)]
            env = os.environ.copy()
            env.update(_display_env())
            err_path = BASE_DIR / "logs" / "open-stderr.log"
            try:
                errlog = open(err_path, "ab")
            except Exception:
                errlog = subprocess.DEVNULL
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(BASE_DIR),
                    env=env,
                    stdout=errlog,
                    stderr=errlog,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    start_new_session=(os.name != "nt"),
                )
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 500)
                return
            finally:
                if errlog is not subprocess.DEVNULL:
                    errlog.close()
            time.sleep(2)
            if proc.poll() is not None:
                tail = ""
                try:
                    with open(err_path, "r", encoding="utf-8", errors="replace") as f:
                        tail = f.read()[-400:].strip()
                except Exception:
                    pass
                if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
                    tail = "未检测到图形会话（DISPLAY），请先登录桌面后再试" + (
                        f"；{tail}" if tail else "")
                log.error("手动窗口启动失败：%s（%s）", name, tail)
                self._json({"ok": False, "error": f"手动窗口启动失败：{tail}"}, 500)
                return
            log.info("面板请求打开手动窗口：%s（DISPLAY=%s）", name, env.get("DISPLAY") or "-")
            self._json({"ok": True})
        elif self.path.startswith("/api/trade/preview") or self.path.startswith("/api/trade/run"):
            dry = self.path.startswith("/api/trade/preview")
            obj = {}
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                obj = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                obj = {}
            try:
                budget = int(obj.get("budget"))
            except Exception:
                budget = 0
            if budget <= 0:
                self._json({"ok": False, "error": "请输入大于 0 的灵石预算"}, 400)
                return
            if not TRADE_LOCK.acquire(blocking=False):
                self._json({"ok": False, "error": "已有输送任务在执行"}, 409)
                return
            try:
                result = run_transfer(budget=budget, dry_run=dry)
                self._json({"ok": True, "result": result})
            except Exception as e:
                log.error("丹盟输送%s失败：%s", "预览" if dry else "执行", e)
                self._json({"ok": False, "error": str(e)}, 500)
            finally:
                TRADE_LOCK.release()
        elif self.path.startswith("/api/captcha"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                obj = json.loads(raw.decode("utf-8") or "{}")
                code = re.sub(r"\D", "", str(obj.get("code", "")))[:4]
            except Exception:
                code = ""
            if len(code) != 4:
                self._json({"ok": False, "error": "请输入 4 位数字"}, 400)
                return
            try:
                (STATE_DIR / "captcha_override.txt").write_text(code, encoding="utf-8")
                log.info("面板收到人工验证码：%s", code)
                self._json({"ok": True})
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 500)
        else:
            self._send(404, "not found", "text/plain")

    def log_message(self, fmt, *args):
        pass


def serve(host="127.0.0.1", port=8766, open_browser=False):
    setup_logging("web.log")
    start_poller()
    try:
        auto, _ = load_accounts()
        ai = int((auto.get("status_poll") or {}).get("advice_interval_seconds", 300))
    except Exception:
        ai = 300
    start_advice_poller(ai)
    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}"
    log.info("状态面板已启动：%s", url)
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
