"""Open, search and verify the Studio journal without SQLite."""

import argparse
import json
from pathlib import Path
import sys

from .storage_paths import studio_journal


def add_parser(sub, common):
    ui = sub.add_parser("ui", help="open Teresis Studio, the local memory inspector", parents=[common])
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=7878)
    ui.add_argument("--no-browser", action="store_true")
    ui.add_argument("--demo", action="store_true",
                    help="practice in a disposable sample database, ignoring --db and TERESIS_DB")


def handles(argv):
    # Match only the command slot. A memory's text, key or path can itself be 'ui'.
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--db":
            i += 2
        elif arg == "--json" or arg.startswith("--db="):
            i += 1
        else:
            return arg in ("ui", "recall", "doctor")
    return False


def parse(argv):
    parser = argparse.ArgumentParser(prog="teresis", allow_abbrev=False)
    common = argparse.ArgumentParser(add_help=False)
    for target in (parser, common):
        target.add_argument("--db", default=argparse.SUPPRESS, help="a .agent journal or a legacy SQLite file")
        target.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    parser.set_defaults(db=None, json=False, acting_client=None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    add_parser(sub, common)
    add_recall_parser(sub, common)
    add_doctor_parser(sub, common)
    return parser.parse_args(argv)


def run_native(args):
    """Return None for the existing workspace and demo commands."""
    if args.cmd == "doctor":
        return doctor(args)
    if args.cmd == "ui" and args.demo:
        return None
    try:
        path = studio_journal(args.db, create=args.cmd == "ui")
        if path is None:
            return None
        if args.cmd == "recall":
            return _recall(args, path)
        from .journal_memory import JournalMemory
        from .ui import serve

        with JournalMemory(path) as store:
            serve(store, host=args.host, port=args.port, open_browser=not args.no_browser)
        return 0
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        print(f"teresis {args.cmd}: {exc}", file=sys.stderr)
        return 1


def add_recall_parser(sub, common):
    from .temporal import parse_as_of

    q = sub.add_parser("recall", help="search memories", parents=[common],
                       description="Search memories. Private .agent journals support a key or text query, "
                                   "--k (1–100) and --json. Omit the query for recent entries.")
    q.add_argument("query", nargs="?", default="")
    q.add_argument("-s", "--scope")
    q.add_argument("--no-inherit", action="store_true")
    q.add_argument("-n", "--k", type=int, default=8)
    q.add_argument("--kind", action="append")
    q.add_argument("-t", "--tag", action="append")
    q.add_argument("--budget", type=int, help="fit whole results within this estimated token count")
    q.add_argument("--as-of", type=parse_as_of,
                   help="unix time or ISO 8601 date/datetime (naive = UTC)")
    q.add_argument("--since", type=parse_as_of, help="saved at or after this Unix or ISO time (UTC by default)")
    q.add_argument("--until", type=parse_as_of, help="saved before this Unix or ISO time (UTC by default)")
    q.add_argument("--explain", action="store_true")
    q.add_argument("--index", action="store_true",
                   help="one short line per hit with its token cost; read the ones you want with `get`")


def _recall(args, path):
    from .journal_memory import JournalMemory

    if (args.acting_client is not None or args.scope is not None or args.no_inherit or args.kind
            or args.tag or args.budget is not None or args.as_of is not None or args.since is not None
            or args.until is not None or args.explain or args.index):
        raise ValueError("private journals only support owner searches with a query, --k and --json")
    if not 1 <= args.k <= 100:
        raise ValueError("use --k between 1 and 100 for private journals")
    if not path.is_file():
        raise ValueError("expected an existing .agent journal")
    with JournalMemory(path) as store:
        if args.query:
            rows = store.recall(args.query, k=args.k, skip_unsafe=True)
        else:
            recent, _ = store.browse(limit=args.k, mask_unsafe=True)
            rows = [r for r in recent if r is not None]
    if args.json:
        print(json.dumps([{"id": str(r.id), "key": r.key, "content": r.text} for r in rows], ensure_ascii=False))
    else:
        for r in rows:
            print(f"{r.id}  [{r.key}]\n    {r.text}")
        if not rows:
            print("(no memories)")
    return 0


def add_doctor_parser(sub, common):
    dr = sub.add_parser("doctor", help="verify a native journal or check a SQLite workspace and launchers",
                        parents=[common])
    dr.add_argument("--home", default=None)
    dr.add_argument("--only", help="limit agent checks to comma-separated ids from teresis setup --list")
    dr.add_argument("--embed", action="store_true", help="also ping the configured embedder")
    dr.add_argument("--proof", action="store_true", help="time the SQLite probe and test MCP across two processes")


def doctor(args):
    from .doctor import run_doctor

    try:
        res = run_doctor(args.db, home=None if not args.home else Path(args.home).expanduser(),
                         embed=args.embed, proof=args.proof,
                         only=args.only.split(",") if args.only is not None else None)
    except ValueError as exc:
        print(f"teresis doctor: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        for c in res["checks"]:
            mark = "ok  " if c["ok"] else ("warn" if c.get("warning") else "FAIL")
            print(f"{mark} {c['name']:16} {c['detail']}")
        queue = (res.get("provenance") or {}).get("queue") or []
        if queue:
            print(f"\ncandidate queue ({len(queue)}):")
            for it in queue[:10]:
                print(f"  {it['id']}  [{it['intended_kind']} · origin={it['origin']} · {it['age_days']}d] "
                      f"{(it['content'] or '')[:100]}")
        print(f"\n{'healthy' if res['ok'] else 'problems found'} · db {res['db']}")
    return 0 if res["ok"] else 1
