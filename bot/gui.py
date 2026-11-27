import ctypes
import os
import queue
import shutil
import signal
import subprocess
import sys
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk

from .util import (
    BASE_DIR,
    CONFIG_DIR,
    ensure_first_run,
    load_json,
    log,
    save_json,
    setup_logging,
)

ACCOUNTS_FILE = CONFIG_DIR / "accounts.json"
DASHBOARD_URL = "http://127.0.0.1:8765"
UI_FONT = "Microsoft YaHei UI" if os.name == "nt" else "Noto Sans CJK SC"
ACCOUNTS_NOTE = "多账号配置（账号/密码仅保存在本机）。新增账号可在启动器里操作。"


def read_accounts():
    conf = load_json(ACCOUNTS_FILE, None)
    if conf and isinstance(conf.get("accounts"), list):
        out = []
        for a in conf["accounts"]:
            if a.get("account") and a.get("password"):
                a.setdefault("name", a["account"])
                out.append(a)
        return out
    legacy = load_json(CONFIG_DIR / "account.json", None)
    if legacy and legacy.get("account") and legacy.get("password"):
        legacy.setdefault("name", legacy["account"])
        return [legacy]
    return []


def write_accounts(accounts):
    save_json(ACCOUNTS_FILE, {"_note": ACCOUNTS_NOTE, "accounts": accounts})


def _ensure_chrome():
    if os.name != "nt":
        return True
    if shutil.which("chrome"):
        return True
    roots = [
        os.environ.get("PROGRAMFILES"),
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("LOCALAPPDATA"),
    ]
    for root in roots:
        if not root:
            continue
        exe = Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if exe.exists():
            return True
    messagebox.showerror(
        "缺少 Google Chrome",
        "未找到 Google Chrome。\n请先安装 Chrome，机器人使用本机 Chrome 登录游戏。",
    )
    return False


def _spawn(args):
    if getattr(sys, "frozen", False):
        cmd = [sys.executable] + args
    else:
        cmd = [sys.executable, str(BASE_DIR / "bot.py")] + args
    return subprocess.Popen(
        cmd,
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        start_new_session=(os.name != "nt"),
    )


def _kill(proc):
    if not proc or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except OSError:
                proc.terminate()
    except Exception:
        pass


class Launcher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("小小丹师 · 启动器")
        self.geometry("660x520")
        self.minsize(600, 480)
        self.proc_bot = None
        self.proc_web = None
        self._tray_icon = None
        self._tray_queue = queue.Queue()
        self._tray_notified = False
        self._build_ui()
        self.refresh_list()
        self._init_tray()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(400, self.auto_start)
        self.after(2000, self._poll_procs)
        self.after(300, self._drain_tray)

    def _build_ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Treeview", rowheight=26)

        outer = ttk.Frame(self, padding=16)
        outer.pack(fill="both", expand=True)

        title = ttk.Label(outer, text="小小丹师 · 自动挂机", font=(UI_FONT, 15, "bold"))
        title.pack(anchor="w")
        ttk.Label(
            outer,
            text="首次使用请输入账号和密码，之后双击即可自动挂机；需要时可在下方继续添加账号。",
            foreground="#666666",
        ).pack(anchor="w", pady=(2, 12))

        list_frame = ttk.Frame(outer)
        list_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(
            list_frame,
            columns=("name", "account", "enabled"),
            show="headings",
            height=8,
            selectmode="browse",
        )
        self.tree.heading("name", text="名称")
        self.tree.heading("account", text="游戏账号")
        self.tree.heading("enabled", text="状态")
        self.tree.column("name", width=180, anchor="w")
        self.tree.column("account", width=240, anchor="w")
        self.tree.column("enabled", width=100, anchor="center")
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        row = ttk.Frame(outer)
        row.pack(fill="x", pady=10)
        ttk.Button(row, text="添加账号", command=self.add_account).pack(side="left")
        ttk.Button(row, text="登录所选账号", command=self.login_selected).pack(side="left", padx=8)
        ttk.Button(row, text="删除选中", command=self.delete_account).pack(side="left", padx=8)
        ttk.Button(row, text="打开数据目录", command=self.open_data_dir).pack(side="right")

        ttk.Separator(outer).pack(fill="x", pady=(0, 12))

        ctrl = ttk.Frame(outer)
        ctrl.pack(fill="x")
        self.btn_start = ttk.Button(ctrl, text="启动挂机", command=self.start_all)
        self.btn_start.pack(side="left")
        self.btn_stop = ttk.Button(ctrl, text="停止", command=self.stop_all, state="disabled")
        self.btn_stop.pack(side="left", padx=8)
        ttk.Button(ctrl, text="打开面板", command=self.open_dashboard).pack(side="left")

        self.status_var = tk.StringVar(value="准备就绪")
        ttk.Label(outer, textvariable=self.status_var, foreground="#2a6f4e", wraplength=600).pack(
            anchor="w", pady=(14, 4)
        )
        ttk.Label(
            outer,
            text=f"数据保存在：{BASE_DIR}\n关闭窗口会隐藏到托盘，挂机继续运行；双击托盘图标恢复窗口，右键托盘图标可退出。\n"
                 "账号密码仅保存在本机 config/accounts.json，请勿分享该文件夹。",
            foreground="#777777",
            wraplength=600,
            justify="left",
        ).pack(anchor="w", pady=(8, 0))

    def _init_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
        except Exception as e:
            log.warning("系统托盘不可用，关闭窗口仍会停止挂机：%s", e)
            return
        try:
            img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.ellipse((3, 3, 61, 61), fill=(30, 143, 107, 255))
            d.rounded_rectangle((17, 26, 47, 38), radius=6, fill=(255, 255, 255, 255))
            d.ellipse((40, 26, 53, 39), fill=(255, 255, 255, 255))
            menu = pystray.Menu(
                pystray.MenuItem("显示窗口", lambda: self._tray_queue.put("show"), default=True),
                pystray.MenuItem("打开面板", lambda: self._tray_queue.put("dashboard")),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出（停止挂机）", lambda: self._tray_queue.put("exit")),
            )
            self._tray_icon = pystray.Icon("xiaoxiaodanshi", img, "小小丹师 · 已启动", menu)
            self._tray_icon.run_detached()
            log.info("系统托盘已启动")
        except Exception as e:
            self._tray_icon = None
            log.warning("系统托盘初始化失败，关闭窗口仍会停止挂机：%s", e)

    def _stop_tray(self):
        icon, self._tray_icon = self._tray_icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

    def _set_tray_title(self, text):
        if self._tray_icon is not None:
            try:
                self._tray_icon.title = text
            except Exception:
                pass

    def _notify_tray(self, message):
        if self._tray_icon is not None:
            try:
                self._tray_icon.notify(message, "小小丹师")
            except Exception:
                pass

    def _drain_tray(self):
        try:
            while True:
                action = self._tray_queue.get_nowait()
                if action == "show":
                    self.show_window()
                elif action == "dashboard":
                    self.open_dashboard()
                elif action == "exit":
                    self.exit_app()
                    return
        except queue.Empty:
            pass
        self.after(300, self._drain_tray)

    def show_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def set_status(self, text):
        self.status_var.set(text)

    def refresh_list(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for a in read_accounts():
            self.tree.insert(
                "",
                "end",
                values=(a.get("name"), a.get("account"), "已启用" if a.get("enabled", True) else "已停用"),
            )

    def _selected(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return self.tree.item(sel[0], "values")[0]

    def add_account(self):
        dlg = tk.Toplevel(self)
        dlg.title("添加账号")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(False, False)

        body = ttk.Frame(dlg, padding=18)
        body.pack(fill="both", expand=True)

        ttk.Label(body, text="游戏账号").grid(row=0, column=0, sticky="w", pady=6)
        e_account = ttk.Entry(body, width=32)
        e_account.grid(row=0, column=1, sticky="w", pady=6)

        ttk.Label(body, text="密码").grid(row=1, column=0, sticky="w", pady=6)
        e_pass = ttk.Entry(body, width=32, show="*")
        e_pass.grid(row=1, column=1, sticky="w", pady=6)

        ttk.Label(body, text="显示名称（可选）").grid(row=2, column=0, sticky="w", pady=6)
        e_name = ttk.Entry(body, width=32)
        e_name.grid(row=2, column=1, sticky="w", pady=6)

        ttk.Label(
            body,
            text="显示名称用于区分多个账号，留空则同游戏账号。",
            foreground="#777777",
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 12))

        btns = ttk.Frame(body)
        btns.grid(row=4, column=0, columnspan=2, sticky="e")

        def submit():
            account = e_account.get().strip()
            password = e_pass.get().strip()
            display = e_name.get().strip() or account
            if not account or not password:
                messagebox.showwarning("提示", "账号和密码不能为空", parent=dlg)
                return
            accounts = read_accounts()
            if any(a.get("name") == display for a in accounts):
                messagebox.showwarning("提示", f"名称“{display}”已存在，请换一个显示名称", parent=dlg)
                return
            if any(a.get("account") == account for a in accounts):
                messagebox.showwarning("提示", f"游戏账号“{account}”已添加", parent=dlg)
                return
            was_running = self.is_running()
            was_empty = not accounts
            accounts.append(
                {"name": display, "account": account, "password": password, "enabled": True}
            )
            write_accounts(accounts)
            log.info("已添加账号：%s（%s）", display, account)
            dlg.destroy()
            self.refresh_list()
            if was_running:
                self.restart_bot()
            elif was_empty:
                self.start_all()

        ttk.Button(btns, text="取消", command=dlg.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(btns, text="保存", command=submit).pack(side="right")

        e_account.focus_set()
        dlg.bind("<Return>", lambda e: submit())
        self._center(dlg)

    def _center(self, win):
        win.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - win.winfo_width()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - win.winfo_height()) // 2
        win.geometry(f"+{max(0, x)}+{max(0, y)}")

    def login_selected(self):
        name = self._selected()
        if not name:
            messagebox.showinfo("提示", "请先在列表中选择一个账号")
            return
        if self.is_running():
            messagebox.showinfo("提示", "请先点击“停止”，再登录所选账号，避免占用同一 Chrome 配置。")
            return
        if not _ensure_chrome():
            return
        if self.proc_web is None or self.proc_web.poll() is not None:
            self.proc_web = _spawn(["web", "--port", "8765"])
        _spawn(["login", "--account", name])
        self.set_status(f"正在为 {name} 打开登录窗口；验证码可通过面板处理。")

    def delete_account(self):
        name = self._selected()
        if not name:
            messagebox.showinfo("提示", "请先在列表中选择一个账号")
            return
        if not messagebox.askyesno("删除账号", f"确定删除账号“{name}”？\n对应的本地登录状态也会在下次清理时移除。"):
            return
        accounts = [a for a in read_accounts() if a.get("name") != name]
        write_accounts(accounts)
        log.info("已删除账号：%s", name)
        self.refresh_list()
        if not accounts:
            self.stop_all()
            self.set_status("账号已全部删除，请添加账号后再启动。")
        elif self.is_running():
            self.restart_bot()

    def open_data_dir(self):
        try:
            if os.name == "nt":
                os.startfile(str(BASE_DIR))
            else:
                subprocess.Popen(
                    ["xdg-open", str(BASE_DIR)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
        except Exception as e:
            messagebox.showerror("提示", f"无法打开目录：{e}")

    def is_running(self):
        return bool(self.proc_bot and self.proc_bot.poll() is None)

    def auto_start(self):
        if read_accounts():
            self.start_all()
        else:
            self.set_status("首次使用：请添加账号并输入账号密码（只需输入一次）。")
            self.after(300, self.add_account)

    def start_all(self):
        if not read_accounts():
            messagebox.showinfo("提示", "请先添加账号")
            self.set_status("尚未添加账号")
            return
        if not _ensure_chrome():
            return
        if self.proc_web is None or self.proc_web.poll() is not None:
            self.proc_web = _spawn(["web", "--port", "8765", "--open"])
            log.info("启动状态面板")
        if self.proc_bot is None or self.proc_bot.poll() is not None:
            self.proc_bot = _spawn(["run"])
            log.info("启动挂机进程")
        self.set_status("挂机运行中；面板已自动打开（http://127.0.0.1:8765）。")
        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")
        self._set_tray_title("小小丹师 · 挂机中")

    def stop_all(self):
        _kill(self.proc_bot)
        _kill(self.proc_web)
        self.proc_bot = None
        self.proc_web = None
        self.set_status("已停止挂机。再次点击“启动挂机”可继续。")
        self.btn_start.config(state="normal")
        self.btn_stop.config(state="disabled")
        self._set_tray_title("小小丹师 · 已停止")

    def restart_bot(self):
        _kill(self.proc_bot)
        self.proc_bot = _spawn(["run"])
        self.set_status("账号已更新，挂机进程已重启。")
        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")
        self._set_tray_title("小小丹师 · 挂机中")

    def open_dashboard(self):
        if self.proc_web is None or self.proc_web.poll() is not None:
            self.proc_web = _spawn(["web", "--port", "8765"])
            self.after(1200, lambda: webbrowser.open(DASHBOARD_URL))
        else:
            webbrowser.open(DASHBOARD_URL)

    def _poll_procs(self):
        if self.proc_bot is not None and self.proc_bot.poll() is not None:
            self.proc_bot = None
            self.set_status("挂机进程已退出，请查看 logs/bot.log，或点击“启动挂机”重试。")
            self.btn_start.config(state="normal")
            self.btn_stop.config(state="disabled")
            self._set_tray_title("小小丹师 · 已停止")
            if not self.winfo_viewable():
                self._notify_tray("挂机进程已退出，请双击托盘图标查看。")
        self.after(2000, self._poll_procs)

    def on_close(self):
        if self._tray_icon is not None:
            self.withdraw()
            running = self.is_running()
            log.info("窗口已隐藏到托盘（挂机%s）", "继续运行" if running else "未启动")
            if not self._tray_notified:
                if running:
                    self._notify_tray("窗口已隐藏，挂机继续运行。双击托盘图标恢复窗口，右键可退出。")
                else:
                    self._notify_tray("窗口已隐藏。当前未启动挂机，双击托盘图标恢复窗口。")
                self._tray_notified = True
            return
        if self.is_running() and not messagebox.askyesno("退出", "退出将停止挂机，确定退出？"):
            return
        _kill(self.proc_bot)
        _kill(self.proc_web)
        self.destroy()

    def exit_app(self):
        if self.is_running():
            self.show_window()
            if not messagebox.askyesno("退出", "退出将停止挂机，确定退出？", parent=self):
                return
        _kill(self.proc_bot)
        _kill(self.proc_web)
        self._stop_tray()
        self.destroy()


def _single_instance():
    if os.name != "nt":
        import fcntl

        handle = open(BASE_DIR / ".launcher.lock", "a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return ("exists", handle)
        return ("first", handle)
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, "XiaoXiaoDanShi_Launcher")
    if not handle:
        return None
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return ("exists", handle)
    return ("first", handle)


def main():
    ensure_first_run()
    setup_logging("gui.log")

    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    instance = _single_instance()
    if instance and instance[0] == "exists":
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            "小小丹师",
            "程序已在运行（可能已隐藏到托盘）。\n已为你打开状态面板；托盘图标双击可恢复启动器窗口。",
        )
        webbrowser.open(DASHBOARD_URL)
        root.destroy()
        return 0

    app = Launcher()
    app.mainloop()
    app._stop_tray()
    return 0
