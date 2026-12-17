import json
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from bot.actions import BEAST_RECIPES, _farm_plan, _plan_feed, _priority_slots
from bot.browser import GameBrowser
from bot.sell import plain_beast_pill_plan
from bot.trade import _daily_usage, _market, _seed_options, plan_balanced_listings
from bot.util import DEFAULT_AUTOMATION, parse_bag_html

ROOT = Path(__file__).resolve().parent.parent
PILL_RECIPES = (
    "固魂丹[丹方]\n需丹炉 Lv.9\n材料：紫霄魂芝 ×1、太虚灵果 ×1、神游叶 ×1\n"
)
PET_RECIPES = (
    "青苌滋元丹[丹方]\n需丹炉 Lv.1\n材料：翠穗灵禾 ×1、凝露茵芝 ×1、涧根玉须 ×1\n"
    "清霄凝露丹[丹方]\n需丹炉 Lv.2\n材料：月露芝 ×1、云絮草 ×1、青岚蕊 ×1\n"
    "聚财纳宝丹[丹方]\n需丹炉 Lv.3\n材料：金纹草 ×1、月华珠草 ×1、流泉地芝 ×1\n"
    "寻玑宝丹[丹方]\n需丹炉 Lv.4\n材料：金纹灵参 ×1、碎玉藤 ×1、星露芝 ×1\n"
)


def _bag_html(sections):
    out = []
    for code, items in sections.items():
        links = "".join(
            f'<a href="/bag/{code}/{i}"><span class="truncate">{k}</span>×{v}</a>'
            for i, (k, v) in enumerate(items.items())
        )
        out.append(f'<section x-show="tab===\'{code}\'">{links}</section>')
    return "".join(out)


class FakePage:
    def __init__(self, html):
        self._html = html

    def content(self):
        return self._html


class FakeFarmBrowser:
    def __init__(self, bag):
        self._bag = bag
        self._url = ""

    def goto(self, url, wait_ms=0):
        self._url = url

    def body(self):
        if "pill" in self._url:
            return PILL_RECIPES
        if "pet" in self._url:
            return PET_RECIPES
        return ""

    @property
    def page(self):
        return FakePage(self._bag)


class FakeContext:
    def __init__(self):
        self.calls = []

    def add_cookies(self, cookies):
        self.calls.append(cookies)


class FlakyPage:
    def __init__(self, errors):
        self.errors = list(errors)
        self.urls = []

    def goto(self, url, wait_until=None):
        self.urls.append(url)
        if self.errors:
            err = self.errors.pop(0)
            if err:
                raise RuntimeError(err)

    def wait_for_timeout(self, ms):
        pass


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
        self.assertEqual(auto["beast"]["cap_hours"], 6)
        self.assertNotIn("feed_before_hours", auto["beast"])
        self.assertNotIn("unified_feed", auto["beast"])
        self.assertTrue(auto["companion"]["enabled"])
        self.assertFalse(auto["companion"]["secret_realm"])
        self.assertFalse(DEFAULT_AUTOMATION["companion"]["secret_realm"])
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

    def test_new_beast_recipe_is_registered(self):
        self.assertIn("寻玑宝丹", BEAST_RECIPES)

    def test_beast_priority_slots_are_2_1_1_for_four_plots(self):
        self.assertEqual(
            _priority_slots(4, ["qing", "jucai", "xiao"]),
            ["qing", "jucai", "xiao", "qing"],
        )

    def test_beast_priority_slots_empty_keys_returns_empty(self):
        self.assertEqual(_priority_slots(4, []), [])
        self.assertEqual(_priority_slots(0, ["qing"]), [])

    def test_farm_plan_plants_the_scarcest_beast_material(self):
        bag = _bag_html({
            "200": {"紫霄魂芝": 132, "太虚灵果": 90, "神游叶": 22},
            "201": {"太虚灵果[种子]": 1, "神游叶[种子]": 1},
            "400": {"金纹灵参": 345, "碎玉藤": 47},
            "401": {"金纹灵参[种子]": 13, "碎玉藤[种子]": 413, "星露芝[种子]": 410},
        })
        cfg = {"plant_count": 2, "recipe_name": "auto", "seed_name": None,
               "beast_min_plots": 4, "beast_skip_recipes": ["青苌滋元丹"]}
        state = {"main_recipe": "固魂丹", "main_recipe_prev": "九霄神游丹"}
        plan, _ = _farm_plan(FakeFarmBrowser(bag), cfg, state, 33, {})
        self.assertEqual(len(plan), 33)
        self.assertNotIn("金纹灵参[种子]", plan)
        self.assertIn("星露芝[种子]", plan)
        self.assertIn("碎玉藤[种子]", plan)

    def test_farm_fallback_balances_instead_of_first_seed(self):
        bag = _bag_html({
            "200": {"凝灵草": 0, "青纹叶": 5},
            "201": {"凝灵草[种子]": 40, "青纹叶[种子]": 40},
            "400": {"金纹灵参": 345, "碎玉藤": 47},
            "401": {"金纹灵参[种子]": 20},
        })
        cfg = {"plant_count": 2, "recipe_name": "auto", "seed_name": None,
               "beast_min_plots": 4, "beast_skip_recipes": ["青苌滋元丹"]}
        state = {"main_recipe": "固魂丹", "main_recipe_prev": "九霄神游丹"}
        plan, _ = _farm_plan(FakeFarmBrowser(bag), cfg, state, 20, {})
        self.assertEqual(len(plan), 20)
        self.assertEqual(plan.count("金纹灵参[种子]"), 10)
        self.assertIn("凝灵草[种子]", plan)
        self.assertIn("青纹叶[种子]", plan)

    def test_trade_page_parsers(self):
        html = """
        <p>今日买入 3/20 笔 · 55/50000 灵石</p>
        <p>今日卖出 0/20 笔 · 0/50000 灵石</p>
        <select name="seed"><option value="401-10010">金纹灵参[种子] ×375 · 单价 15</option></select>
        <div class="card p-4">
          <p class="text-sm font-medium">金纹灵参[种子] ×80</p>
          <p class="mt-1 text-xs">卖家：A3 · 单价 15 灵石 · 全部买入 1200 灵石</p>
          <form method="post" action="/alliance/trade/312/buy">
            <input id="trade-buy-312" name="amount" type="number" min="1" max="80" value="1">
          </form>
        </div>
        """
        self.assertEqual(_seed_options(html)["金纹灵参"],
                         {"id": "401-10010", "held": 375, "price": 15})
        self.assertEqual(_daily_usage(html)["buy"],
                         {"count": 3, "count_max": 20, "stones": 55, "stones_max": 50000})
        self.assertEqual(_market(html), [{
            "id": "312", "name": "金纹灵参", "qty": 80,
            "seller": "A3", "price": 15, "max": 80,
        }])

    def test_balanced_plan_fills_only_bottleneck_seeds(self):
        cfg = {"daily_budget_stones": 100, "keep_per_seed": 0, "lot_cap": 150, "max_listings": 3}
        stock = {"s1": {"slots": (0, 3), "opts": {
            "A": {"id": "401-1", "held": 100, "price": 10},
            "B": {"id": "401-2", "held": 100, "price": 20},
            "C": {"id": "401-3", "held": 100, "price": 30},
        }}}
        recipes = [{"name": "四级丹", "level": 4, "materials": ["A", "B", "C"]}]
        plan, targets, truncated = plan_balanced_listings(
            cfg, stock, recipes, {"A": 0, "B": 5, "C": 0})
        self.assertEqual(targets[0]["after"], 2)
        self.assertEqual(targets[0]["needs"], {"A": 2, "B": 0, "C": 2})
        self.assertEqual([(p["seed"], p["qty"]) for p in plan],
                         [("A", 2), ("C", 2)])
        self.assertEqual(truncated, [])

    def test_balanced_plan_prioritizes_higher_level_recipe(self):
        cfg = {"daily_budget_stones": 30, "keep_per_seed": 0, "lot_cap": 150, "max_listings": 3}
        stock = {"s1": {"slots": (0, 3), "opts": {
            "A": {"id": "401-1", "held": 100, "price": 10},
            "B": {"id": "401-2", "held": 100, "price": 10},
            "C": {"id": "401-3", "held": 100, "price": 10},
            "D": {"id": "401-4", "held": 100, "price": 10},
        }}}
        recipes = [
            {"name": "四级丹", "level": 4, "materials": ["A", "B"]},
            {"name": "三级丹", "level": 3, "materials": ["C", "D"]},
        ]
        _, targets, _ = plan_balanced_listings(cfg, stock, recipes, {})
        self.assertEqual([(t["recipe"], t["after"]) for t in targets],
                         [("四级丹", 1), ("三级丹", 0)])

    def test_beast_feed_plan_counts_plain_1_and_2_wen(self):
        opts = [
            {"wen": "0", "qi": 100, "held": 2},
            {"wen": "1", "qi": 120, "held": 1},
            {"wen": "2", "qi": 150, "held": 1},
            {"wen": "3", "qi": 500, "held": 9},
        ]
        plan, total = _plan_feed(opts, 400)
        self.assertEqual(total, 470)
        self.assertEqual(plan, [("0", 2), ("1", 1), ("2", 1)])
        plan2, total2 = _plan_feed(opts + opts, 400)
        self.assertEqual(total2, 470)
        self.assertEqual(plan2, [("0", 2), ("1", 1), ("2", 1)])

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

    def test_plain_beast_pill_plan_keeps_one_per_pill_and_ignores_wen(self):
        forms = {
            ("寻玑宝丹", "0"): {"section": "灵兽丹药", "held": 54, "max": 54, "price": 200},
            ("寻玑宝丹", "1"): {"section": "灵兽丹药", "held": 2, "max": 2, "price": 220},
            ("清霄凝露丹", "0"): {"section": "灵兽丹药", "held": 1, "max": 1, "price": 100},
            ("固魂丹", "0"): {"section": "丹药", "held": 9, "max": 9, "price": 50},
        }
        plan = plain_beast_pill_plan(forms, keep=1)
        self.assertEqual([(p["name"], p["qty"], p["subtotal"]) for p in plan],
                         [("寻玑宝丹", 53, 10600)])

    def test_goto_retries_transient_network_errors(self):
        browser = GameBrowser({"name": "t"}, {"base_url": "https://example.test"})
        page = FlakyPage(["net::ERR_NAME_NOT_RESOLVED", None])
        browser.page = page
        with patch("bot.browser.time.sleep"):
            browser.goto("/plot")
        self.assertEqual(page.urls, ["https://example.test/plot"] * 2)

    def test_goto_does_not_retry_other_errors(self):
        browser = GameBrowser({"name": "t"}, {"base_url": "https://example.test"})
        page = FlakyPage(["Timeout 30000ms exceeded"])
        browser.page = page
        with patch("bot.browser.time.sleep"):
            with self.assertRaises(RuntimeError):
                browser.goto("/plot")
        self.assertEqual(len(page.urls), 1)

    def test_daily_jobs_claim_rewards_without_transfer(self):
        from bot import runner

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with patch.object(runner, "STATE_DIR", base), \
                    patch("bot.daily.claim_all_rewards", return_value={}) as claim, \
                    patch("bot.trade.run_transfer") as transfer:
                runner._run_daily_jobs()
                runner._run_daily_jobs()
            self.assertEqual(claim.call_count, 1)
            self.assertFalse(transfer.called)
            markers = json.loads((base / "daily-jobs.json").read_text(encoding="utf-8"))
            self.assertEqual(markers["rewards_last"], datetime.now().strftime("%Y-%m-%d"))
            self.assertNotIn("trade_last", markers)

    def test_daily_feed_pending_only_after_hour_and_once_per_day(self):
        from bot import runner

        self.assertEqual(runner.DAILY_JOB_HOUR, 23)
        before = datetime(2026, 12, 17, 22, 59)
        self.assertFalse(runner._daily_feed_pending("acct_a", {}, before))
        after = datetime(2026, 12, 17, 23, 0)
        self.assertTrue(runner._daily_feed_pending("acct_a", {}, after))
        done = {"feed_last": {"acct_a": "2026-12-17"}}
        self.assertFalse(runner._daily_feed_pending("acct_a", done, after))
        self.assertTrue(runner._daily_feed_pending("acct_b", done, after))

    def test_beast_dispatch_due_rechecks_at_cap_not_an_hour_later(self):
        from bot.actions import _dispatch_due

        now = time.time()
        self.assertAlmostEqual(_dispatch_due(360, 357), now + 180, delta=5)
        self.assertAlmostEqual(_dispatch_due(360, 300), now + 3600, delta=5)
        self.assertAlmostEqual(_dispatch_due(360, 400), now + 60, delta=5)

    def test_companion_cap_follows_page_limit(self):
        from bot.companion import _card_remain

        text = "已静修 7 小时 1 分钟 / 上限 11 小时"
        self.assertEqual(_card_remain(text, True, 360), (660, 239))
        self.assertEqual(_card_remain(text, False, 360), (660, None))
        self.assertEqual(_card_remain("已静修 11 小时 / 上限 11 小时", True, 360), (660, 0))
        self.assertEqual(_card_remain("已挂机 2 小时 16 分钟 / 上限 11 小时", True, 360), (660, 524))

    def test_companion_secret_realm_cycle_order(self):
        from bot import companion

        def run(secret, active, enter_ok=True, with_realm=False):
            infos = [{"name": "猫猫", "active": active, "maxed": False,
                      "remain": 0 if active else None, "cap": 360, "card": None}]
            if with_realm:
                infos.append({"name": "疏月", "active": active, "maxed": False,
                              "realm": True, "remain": 0 if active else None, "cap": 360, "card": None})
            store = {"infos": infos}
            calls = []

            def snap(page, cap_cfg):
                return store["infos"]

            def click(page, pattern):
                calls.append(pattern)
                if pattern == companion.REALM_ENTER and not enter_ok:
                    return False
                if pattern == companion.QUICK_END:
                    store["infos"] = [dict(x, active=False, remain=None) for x in store["infos"]]
                elif pattern == companion.REALM_EXIT:
                    store["infos"] = [dict(x, active=False, remain=None)
                                      for x in store["infos"] if not x.get("realm")] or [
                        dict(x, active=False, remain=None) for x in store["infos"]]
                elif pattern == companion.QUICK_START:
                    store["infos"] = [dict(x, active=True, remain=360) for x in store["infos"]]
                return True

            state = {}
            with patch.object(companion, "_snapshot", snap), \
                    patch.object(companion, "_click_global", click):
                msg = companion.do_companion(
                    FakeFarmBrowser({}), {"cap_hours": 6, "secret_realm": secret}, state)
            return calls, state, msg

        calls, state, _ = run(True, True)
        self.assertEqual(calls, [companion.QUICK_END,
                                 companion.REALM_ENTER, companion.QUICK_START])
        self.assertAlmostEqual(state["next_due"]["companion"], time.time() + 358 * 60, delta=10)

        calls, _, _ = run(True, True, with_realm=True)
        self.assertEqual(calls, [companion.QUICK_END, companion.REALM_EXIT,
                                 companion.REALM_ENTER, companion.QUICK_START])

        calls, _, _ = run(True, False)
        self.assertEqual(calls, [companion.REALM_ENTER, companion.QUICK_START])

        calls, _, msg = run(True, False, enter_ok=False)
        self.assertEqual(calls, [companion.REALM_ENTER, companion.QUICK_START])
        self.assertIn("一键进入秘境不可用", msg)

        calls, _, _ = run(False, False)
        self.assertEqual(calls, [companion.QUICK_START])
        calls, _, _ = run(False, True)
        self.assertEqual(calls, [companion.QUICK_END, companion.QUICK_START])

    def test_active_sources_have_no_edge_or_windows_path_dependency(self):
        files = list((ROOT / "bot").glob("*.py")) + list((ROOT / "agent").glob("*.py"))
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("msedge", text, path)
            self.assertNotIn("D:/youxi_test", text, path)
            self.assertNotIn("D:\\youxi_test", text, path)


if __name__ == "__main__":
    unittest.main()
