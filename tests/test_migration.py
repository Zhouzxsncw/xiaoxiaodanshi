import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.browser import GameBrowser
from bot.util import DEFAULT_AUTOMATION, parse_bag_html

ROOT = Path(__file__).resolve().parent.parent
class FakeContext:
    def __init__(self):
        self.calls = []

    def add_cookies(self, cookies):
        self.calls.append(cookies)


class MigrationTests(unittest.TestCase):
    def test_configured_accounts_have_credentials_and_runtime_files(self):
        conf_path = ROOT / "config" / "accounts.json"
        if not conf_path.exists():
            self.skipTest("本机没有 config/accounts.json")
        conf = json.loads(conf_path.read_text(encoding="utf-8"))
        accounts = conf.get("accounts") or []
        self.assertTrue(accounts)
        for account in accounts:
            name = account.get("name")
            self.assertTrue(name and account.get("account") and account.get("password"))
            for prefix in ("state", "cookies", "live", "advice"):
                path = ROOT / "state" / f"{prefix}-{name}.json"
                if path.exists():
                    self.assertIsInstance(json.loads(path.read_text(encoding="utf-8")), dict)

    def test_automation_strategy_is_preserved(self):
        auto = json.loads((ROOT / "config" / "automation.json").read_text(encoding="utf-8"))
        self.assertEqual(auto["browser"]["channel"], "chrome")
        self.assertEqual(DEFAULT_AUTOMATION["browser"]["channel"], "chrome")
        self.assertEqual(auto["status_poll"]["interval_seconds"], 600)
        self.assertEqual(auto["status_poll"]["advice_interval_seconds"], 600)
        self.assertEqual(auto["captcha"]["max_ocr_attempts"], 2)
        self.assertTrue(auto["farm"]["plant_all_empty"])
        self.assertEqual(auto["farm"]["max_plots"], 30)
        self.assertEqual(auto["alchemy"]["idle_recheck_hours"], 6)
        self.assertEqual(auto["beast"]["feed_before_hours"], 8)
        self.assertTrue(auto["companion"]["enabled"])
        self.assertEqual(auto["alchemy"]["count"], 1)

    def test_http_cookies_are_imported_once_into_a_fresh_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            state = base / "state"
            profile = base / "profile"
            state.mkdir()
            profile.mkdir()
            (state / "cookies-migration-test.json").write_text(json.dumps({
                "cookies": [{
                    "name": "session",
                    "value": "test-value",
                    "domain": "example.test",
                    "path": "/",
                    "expires": -1,
                    "httpOnly": True,
                    "secure": True,
                    "sameSite": "Lax",
                }]
            }), encoding="utf-8")
            browser = GameBrowser({"name": "migration-test"}, {})
            browser.context = FakeContext()
            with patch("bot.browser.STATE_DIR", state):
                browser._import_saved_cookies_once(profile)
                browser._import_saved_cookies_once(profile)
            self.assertEqual(len(browser.context.calls), 1)
            self.assertNotIn("expires", browser.context.calls[0][0])
            self.assertTrue((profile / ".http-cookies-imported").exists())

    def test_new_bag_tabs_are_parsed_from_full_dom(self):
        html = (
            "<section x-show=\"tab==='100'\"><p>丹方暂无物品</p></section>"
            "<section x-show=\"tab==='200'\">"
            "<a href=\"/bag/200/31\"><span class=\"truncate text-sm font-medium \">紫霞花</span>"
            "<span>×5</span></a></section>"
            "<section x-show=\"tab==='201'\">"
            "<a href=\"/bag/201/34\"><span class=\"truncate text-sm font-medium \">寒韵根[种子]</span>"
            "<span>×5</span></a></section>"
        )
        sections = parse_bag_html(html)
        self.assertEqual(sections["灵药"], {"紫霞花": 5})
        self.assertEqual(sections["灵药种子"], {"寒韵根[种子]": 5})
        self.assertEqual(sections["丹方"], {})

    def test_active_sources_have_no_edge_or_windows_path_dependency(self):
        files = list((ROOT / "bot").glob("*.py")) + list((ROOT / "agent").glob("*.py"))
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("msedge", text, path)
            self.assertNotIn("D:/youxi_test", text, path)
            self.assertNotIn("D:\\youxi_test", text, path)


if __name__ == "__main__":
    unittest.main()
