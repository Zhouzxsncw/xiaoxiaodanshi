import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright

from .util import BASE_DIR, CONFIG_DIR, STATE_DIR, load_json, log, one_line, save_json, screenshot

CAPTCHA_PNG = STATE_DIR / "captcha.png"
CAPTCHA_OVERRIDE = STATE_DIR / "captcha_override.txt"
CAPTCHA_PENDING = STATE_DIR / "captcha_pending.json"

NET_ERRORS = ("ERR_NAME_NOT_RESOLVED", "ERR_INTERNET_DISCONNECTED", "ERR_CONNECTION_RESET",
              "ERR_CONNECTION_REFUSED", "ERR_CONNECTION_CLOSED", "ERR_NETWORK_CHANGED",
              "ERR_TIMED_OUT", "ERR_ADDRESS_UNREACHABLE")
NET_RETRIES = 3
NET_BACKOFF = 4


class GameBrowser:
    def __init__(self, account, auto):
        self.account = account
        self.auto = auto
        self.base = auto.get("base_url", "https://og2.ycorb.com").rstrip("/")
        self.captcha_cfg = auto.get("captcha", {})
        self._pw = None
        self.context = None
        self.page = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def start(self):
        bcfg = self.auto.get("browser", {})
        profile = (BASE_DIR / bcfg.get("profile_dir", "state/pw-profile")).resolve()
        profile.mkdir(parents=True, exist_ok=True)
        viewport = bcfg.get("viewport") or {"width": 1280, "height": 900}
        self._pw = sync_playwright().start()
        self.context = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            channel=bcfg.get("channel", "chrome"),
            headless=bool(bcfg.get("headless", True)),
            viewport=viewport,
            locale="zh-CN",
            args=["--disable-blink-features=AutomationControlled"],
        )
        self._import_saved_cookies_once(profile)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.page.set_default_timeout(15000)
        self.page.set_default_navigation_timeout(60000)

    def _import_saved_cookies_once(self, profile):
        name = self.account.get("name") or self.account.get("account")
        source = STATE_DIR / f"cookies-{name}.json"
        marker = profile / ".http-cookies-imported"
        if marker.exists() or not source.exists():
            return
        data = load_json(source, {}) or {}
        cookies = []
        for item in data.get("cookies", []):
            cookie = {
                key: item[key]
                for key in ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite")
                if key in item
            }
            if cookie.get("expires", 1) <= 0:
                cookie.pop("expires", None)
            cookies.append(cookie)
        if not cookies:
            return
        try:
            self.context.add_cookies(cookies)
            marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
            log.info("已导入迁移前的 HTTP Cookie：%s（%s 条）", name, len(cookies))
        except Exception as e:
            log.warning("迁移 Cookie 导入失败，将按原流程登录（%s）：%s", name, e)

    def close(self):
        try:
            if self.context:
                self.context.close()
        finally:
            if self._pw:
                self._pw.stop()
            self.context = None
            self.page = None

    def goto(self, path, wait_ms=1200):
        if path.startswith("http"):
            url = path
        else:
            if not path.startswith("/"):
                path = "/" + path
            url = self.base + path
        for attempt in range(NET_RETRIES + 1):
            try:
                self.page.goto(url, wait_until="domcontentloaded")
                break
            except Exception as e:
                if attempt >= NET_RETRIES or not any(k in str(e) for k in NET_ERRORS):
                    raise
                wait = NET_BACKOFF * (attempt + 1)
                log.warning("网络异常，%s 秒后重试（%s/%s）：%s",
                            wait, attempt + 1, NET_RETRIES, one_line(str(e), 120))
                time.sleep(wait)
        self.page.wait_for_timeout(wait_ms)
        return self.page

    def body(self):
        try:
            return self.page.inner_text("body", timeout=10000)
        except Exception:
            return ""

    def is_logged_in(self):
        return "/login" not in (self.page.url or "")

    def save_cookies(self):
        name = self.account.get("name") or self.account.get("account")
        try:
            cookies = self.context.cookies()
            save_json(STATE_DIR / f"cookies-{name}.json", {
                "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "cookies": cookies,
            })
            log.info("已保存登录 Cookie：%s（%s 条）", name, len(cookies))
            return True
        except Exception as e:
            log.warning("保存 Cookie 失败（%s）：%s", name, e)
            return False

    def ensure_login(self):
        self.goto("/", wait_ms=1500)
        if self.is_logged_in():
            self._clear_pending()
            return True

        max_ocr = int(self.captcha_cfg.get("max_ocr_attempts", 2))
        manual_timeout = int(self.captcha_cfg.get("manual_timeout_seconds", 600))
        ocr_fails = 0
        manual_round = 0
        last_err = ""
        log.info("检测到未登录，开始登录：先自动识别 %s 次，失败后转人工", max_ocr)

        for attempt in range(1, 15):
            self.page.fill("#name", self.account["account"])
            self.page.fill("#passwd", self.account["password"])

            if ocr_fails < max_ocr:
                code = self._ocr_captcha(attempt)
                if len(code) != 4:
                    ocr_fails += 1
                    log.warning("验证码自动识别失败 %s/%s（结果=%r）", ocr_fails, max_ocr, code)
                    self._refresh_captcha()
                    continue
            else:
                code = self._manual_captcha(manual_timeout)
                if not code:
                    self._clear_pending()
                    raise RuntimeError("等待人工验证码超时，请重试")

            self.page.fill("#captcha", code)
            self.page.get_by_role("button", name=re.compile("进入洞府")).click()
            self.page.wait_for_timeout(2500)
            if self.is_logged_in():
                self._clear_pending()
                log.info("登录成功：%s", self.account["account"])
                return True

            text = self.body()
            last_err = one_line(text, 200)
            if re.search(r"验证码错误|验证码已过期|验证码不正确", text):
                if ocr_fails < max_ocr:
                    ocr_fails += 1
                    log.warning("验证码被拒绝，自动识别失败 %s/%s", ocr_fails, max_ocr)
                    self._refresh_captcha()
                    continue
                manual_round += 1
                if manual_round >= 3:
                    self._clear_pending()
                    raise RuntimeError("人工验证码连续错误，请稍后重试")
                log.warning("人工验证码错误，换一张再输入（第 %s 轮）", manual_round + 1)
                self._refresh_captcha()
                continue
            if re.search(r"账号或密码错误|密码错误|账号不存在|用户名或密码错误", text):
                self._clear_pending()
                raise RuntimeError(f"账号或密码错误：{self.account.get('name')}")
            log.warning("第 %s 次登录失败：%s", attempt, last_err)
            self._refresh_captcha()

        self._clear_pending()
        raise RuntimeError(f"登录失败（验证码未通过）：{last_err}")

    def _refresh_captcha(self):
        try:
            self.page.locator("img[alt='验证码']").click()
            self.page.wait_for_timeout(1300)
            return
        except Exception:
            pass
        try:
            self.page.goto(self.base + "/login", wait_until="domcontentloaded")
            self.page.wait_for_timeout(1000)
        except Exception:
            pass

    def _save_captcha(self):
        img = self.page.locator("img[alt='验证码']")
        img.wait_for(state="visible", timeout=10000)
        try:
            self.page.wait_for_function(
                "() => { const i = document.querySelector(\"img[alt='验证码']\");"
                " return i && i.complete && i.naturalWidth > 0; }",
                timeout=6000,
            )
        except Exception:
            pass
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            src = img.get_attribute("src")
            if src:
                url = urljoin(self.base + "/", src)
                resp = self.page.request.get(url, timeout=15000)
                if resp.ok and resp.body():
                    CAPTCHA_PNG.write_bytes(resp.body())
                    return True
        except Exception as e:
            log.warning("验证码原图下载失败：%s", e)
        try:
            img.screenshot(path=str(CAPTCHA_PNG))
            return True
        except Exception:
            return False

    def _ocr_captcha(self, attempt):
        if not self._save_captcha():
            return ""
        if not self.captcha_cfg.get("ocr_enabled", True):
            return ""
        return self._ocr(CAPTCHA_PNG)

    def _manual_captcha(self, timeout):
        if not self._save_captcha():
            return ""
        try:
            if CAPTCHA_OVERRIDE.exists():
                CAPTCHA_OVERRIDE.unlink()
        except Exception:
            pass
        pending = {
            "account": self.account.get("name") or self.account.get("account"),
            "image": str(CAPTCHA_PNG),
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "message": "请在面板中输入验证码，或把验证码写入 state/captcha_override.txt",
        }
        try:
            CAPTCHA_PENDING.write_text(
                __import__("json").dumps(pending, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass
        log.warning("需要人工验证码：账号 %s。可打开 http://127.0.0.1:8766 输入，"
                    "或将 4 位数字写入 state/captcha_override.txt（图片：%s）",
                    pending["account"], CAPTCHA_PNG)
        deadline = time.time() + int(timeout)
        while time.time() < deadline:
            if CAPTCHA_OVERRIDE.exists():
                try:
                    code = CAPTCHA_OVERRIDE.read_text(encoding="utf-8").strip()
                    CAPTCHA_OVERRIDE.unlink()
                except Exception:
                    code = ""
                code = re.sub(r"\D", "", code)
                if len(code) == 4:
                    log.info("收到人工验证码：%s", code)
                    self._clear_pending()
                    return code
            time.sleep(2)
        return ""

    def _clear_pending(self):
        try:
            if CAPTCHA_PENDING.exists():
                CAPTCHA_PENDING.unlink()
        except Exception:
            pass

    def _ocr(self, image_path):
        """在子进程里跑 OCR，避免 onnxruntime 崩溃拖垮主进程。"""
        out_file = STATE_DIR / "ocr_result.txt"
        try:
            if out_file.exists():
                out_file.unlink()
        except Exception:
            pass

        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--ocr-worker", str(image_path), str(out_file)]
        else:
            cmd = [sys.executable, "-m", "bot.ocr", str(image_path), str(out_file)]

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                cwd=str(BASE_DIR),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            result = ""
            try:
                if out_file.exists():
                    result = out_file.read_text(encoding="utf-8").strip()
            except Exception:
                result = ""
            if not result:
                lines = (proc.stdout or "").strip().splitlines()
                if lines:
                    result = lines[-1].strip()
            if proc.returncode == 0 and result:
                log.info("OCR 验证码：%s", result)
                return result
            log.warning("OCR 子进程失败 rc=%s stderr=%s", proc.returncode,
                        one_line(proc.stderr or "", 300))
        except Exception as e:
            log.warning("OCR 调用异常：%s", e)
        finally:
            try:
                if out_file.exists():
                    out_file.unlink()
            except Exception:
                pass
        return ""
