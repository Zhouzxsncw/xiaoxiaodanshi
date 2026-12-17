import argparse
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)

    if argv[:1] == ["--ocr-worker"]:
        from .ocr import worker_main
        return worker_main(argv[1:])

    p = argparse.ArgumentParser(description="小小丹师自动挂机机器人")
    sub = p.add_subparsers(dest="cmd")

    r = sub.add_parser("run", help="运行一轮或常驻")
    r.add_argument("--once", action="store_true", help="只运行一轮后退出")
    r.add_argument("--account", help="只运行指定账号（配合 --once）")

    s = sub.add_parser("sync", help="识别最新主丹方并立即切到最新地图采药（升境界/学新丹方后用）")
    s.add_argument("--account", help="只同步指定账号，默认全部启用账号")

    l = sub.add_parser("login", help="有头浏览器登录并保存会话（首次初始化）")
    l.add_argument("--account", help="指定账号，默认第一个启用账号")

    d = sub.add_parser("discover", help="导出页面结构（适配真实账号用）")
    d.add_argument("path", nargs="?", default="/", help="页面路径，如 /pet")
    d.add_argument("--account", help="指定账号，默认第一个启用账号")

    sub.add_parser("state", help="打印各账号运行状态")

    o = sub.add_parser("open", help="打开指定账号的可视浏览器（手动操作，期间自动挂机暂停该账号）")
    o.add_argument("--account", required=True)
    o.add_argument("--minutes", type=float, default=0, help="N 分钟后自动关闭，0=不自动关闭")

    ck = sub.add_parser("cookies", help="保存账号登录 Cookie（供面板轻量实时同步）")
    ck.add_argument("--account", help="只采集指定账号")

    cl = sub.add_parser("cleanup", help="清理旧日志/截图/转储；--profiles 清理浏览器缓存(需机器人停止)")
    cl.add_argument("--profiles", action="store_true", help="同时清理 Chrome profile 缓存（保留 Cookie/登录态）")

    w = sub.add_parser("web", help="启动本地实时状态面板")
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--port", type=int, default=8766)
    w.add_argument("--open", action="store_true", help="自动打开浏览器")

    tr = sub.add_parser("trade", help="丹盟交易：小号上架 3/4 级灵兽种子，大号购买")
    tr.add_argument("action", choices=["status", "list", "buy", "run"])
    tr.add_argument("--main", help="主号（默认取 config/trade.json）")
    tr.add_argument("--sellers", help="小号列表，逗号分隔（默认取 config/trade.json）")
    tr.add_argument("--budget", type=int, help="本轮购买预算（灵石）")
    tr.add_argument("--keep", type=int, help="小号每种种子保留量")
    tr.add_argument("--lot-cap", type=int, help="单笔挂单数量上限")
    tr.add_argument("--dry-run", action="store_true", help="只输出上架计划，不真正上架")

    args = p.parse_args(argv)
    if args.cmd == "run":
        from . import runner
        if args.once:
            print(runner.run_once(getattr(args, "account", None)))
        else:
            runner.run_loop()
    elif args.cmd == "sync":
        from . import runner
        print(runner.sync_main(getattr(args, "account", None)))
    elif args.cmd == "login":
        from . import runner
        runner.login_manual(getattr(args, "account", None))
    elif args.cmd == "discover":
        from . import runner
        runner.discover(args.path, getattr(args, "account", None))
    elif args.cmd == "state":
        from . import runner
        runner.print_states()
    elif args.cmd == "open":
        from . import runner
        runner.open_manual(args.account, args.minutes)
    elif args.cmd == "cookies":
        from . import runner
        print(runner.capture_cookies(getattr(args, "account", None)))
    elif args.cmd == "cleanup":
        from .maintenance import cleanup_cli
        cleanup_cli(args.profiles)
    elif args.cmd == "web":
        from .web import serve
        serve(args.host, args.port, args.open)
    elif args.cmd == "trade":
        from . import trade
        sellers = [s.strip() for s in args.sellers.split(",") if s.strip()] if args.sellers else None
        if args.action == "status":
            print(trade.trade_status(args.main, sellers))
        else:
            print(trade.run_transfer(
                main=args.main, sellers=sellers, budget=args.budget,
                keep=args.keep, lot_cap=args.lot_cap, dry_run=args.dry_run,
                list_only=args.action == "list", buy_only=args.action == "buy",
            ))
    else:
        p.print_help()
        return 1
    return 0
