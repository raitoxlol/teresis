"""Standalone commands for the opt-in C++ mmap v1 store."""

import argparse
import json
import os
import sys
from pathlib import Path


def add_parser(sub):
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument("--db", default=argparse.SUPPRESS, metavar="FILE.teresis",
                         help="mmap v1 file (default $TERESIS_MMAP_DB)")
    options.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")
    parser = sub.add_parser("mmap", parents=[options], help="use the optional C++ mmap v1 store (not SQLite)")
    actions = parser.add_subparsers(dest="mmap_cmd", required=True)
    remember = actions.add_parser("remember", parents=[options], help="save text to the mmap file")
    remember.add_argument("content")
    remember.add_argument("--key", default="", help="supersede the previous record with this key")
    recall = actions.add_parser("recall", parents=[options], help="search the mmap file by text")
    recall.add_argument("query")
    recall.add_argument("-k", type=int, default=5, help="maximum matches (default 5)")
    actions.add_parser("stats", parents=[options], help="show record count and quarantined bytes")
    actions.add_parser("checkpoint", parents=[options], help="persist an index for faster reopening")


def run(args):
    try:
        from .mmap_store import MmapStore

        path = args.db if args.db is not None else os.environ.get("TERESIS_MMAP_DB")
        if not path or not path.strip():
            raise ValueError("specify a .teresis file with --db or TERESIS_MMAP_DB")
        if args.mmap_cmd == "recall" and not 0 < args.k <= sys.maxsize:
            raise ValueError("-k must be a positive integer no larger than the platform limit")
        if args.mmap_cmd != "remember" and not Path(path).exists():
            raise ValueError(f"mmap v1 file does not exist: {path}")
        with MmapStore(path) as store:
            if args.mmap_cmd == "remember":
                record_id = store.add(args.content, key=args.key)
                result, lines = {"id": record_id}, [f"saved {record_id}"]
            elif args.mmap_cmd == "recall":
                result = [{"id": h.id, "score": h.score, "content": store.get(h.id).content}
                          for h in store.hybrid(args.query, k=args.k)]
                lines = [f"{hit['id']}\t{hit['content']}" for hit in result]
            elif args.mmap_cmd == "stats":
                result = {"records": len(store), "quarantined_bytes": store.quarantined_bytes}
                lines = [f"{result['records']} records; {result['quarantined_bytes']} quarantined bytes"]
            else:
                if store.quarantined_bytes:
                    raise RuntimeError(".teresis store is read-only after quarantine")
                store.checkpoint()
                result, lines = {"status": "checkpointed"}, ["checkpointed"]
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        print(f"teresis mmap: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result))
    elif lines:
        print("\n".join(lines))
    return 0
