import sys


def main():
    if len(sys.argv) > 1:
        from bot.cli import main as cli_main
        return cli_main(sys.argv[1:])
    from bot.gui import main as gui_main
    return gui_main()


if __name__ == "__main__":
    sys.exit(main())
