"""Start native Studio even when Python was built without SQLite."""

import argparse
import sys

from .storage_paths import studio_journal


def add_parser(sub, common):
    ui = sub.add_parser("ui", help="open Teresis Studio, the local memory inspector", parents=[common])
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=7878)
    ui.add_argument("--no-browser", action="store_true")
    ui.add_argument("--demo", action="store_true",
                    help="practice in a disposable sample database, ignoring --db and TERESIS_DB")


def is_studio(argv):
    # Match only the command slot. A memory's text, key or path can itself be 'ui'.
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--db":
            i += 2
        elif arg == "--json" or arg.startswith("--db="):
            i += 1
        else:
            return arg == "ui"
    return False


def parse(argv):
    parser = argparse.ArgumentParser(prog="teresis", allow_abbrev=False)
    common = argparse.ArgumentParser(add_help=False)
    for target in (parser, common):
        target.add_argument("--db", default=argparse.SUPPRESS, help="a .agent journal or a legacy SQLite file")
        target.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    parser.set_defaults(db=None)
    add_parser(parser.add_subparsers(required=True), common)
    return parser.parse_args(argv)


def run_native(args):
    """Return None for the existing workspace and demo commands."""
    if args.demo:
        return None
    try:
        path = studio_journal(args.db)
        if path is None:
            return None
        from .journal_memory import JournalMemory
        from .ui import serve

        with JournalMemory(path) as store:
            serve(store, host=args.host, port=args.port, open_browser=not args.no_browser)
        return 0
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        print(f"teresis ui: {exc}", file=sys.stderr)
        return 1
