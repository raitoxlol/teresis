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
    parser = sub.add_parser(
        "mmap", parents=[options], help="track evidence and revisit earlier versions in a .teresis file (C++)",
        description="Use the optional C++ store to record facts and the conclusions that depend on them. "
                    "Open a separate .teresis file. Your usual SQLite database stays in place.",
    )
    actions = parser.add_subparsers(dest="mmap_cmd", required=True)
    remember = actions.add_parser("remember", parents=[options], help="save text to the mmap file")
    remember.add_argument("content")
    remember.add_argument("--key", default="", help="supersede the previous record with this key")
    remember.add_argument("--contradicts", type=_id, action="append", default=[], metavar="ID",
                          help="flag conflicting evidence without replacing it (repeatable)")
    derive = actions.add_parser("derive", parents=[options], help="commit a result from checked inputs")
    derive.add_argument("content")
    derive.add_argument("--input", type=_id, action="append", required=True, metavar="ID",
                        help="a current input ID (repeat for each input)")
    target = derive.add_mutually_exclusive_group()
    target.add_argument("--key", default="", help="new result key")
    target.add_argument("--repair", type=_id, default=0, metavar="ID", help="replace a ready step")
    resume = actions.add_parser("resume", parents=[options], help="inspect current evidence and plan repairs")
    selector = resume.add_mutually_exclusive_group(required=True)
    selector.add_argument("--goal", type=_id, action="append", metavar="ID", help="saved goal ID (repeatable)")
    selector.add_argument("--query", help="find the best matching goal, including previous wording")
    selector.add_argument("--pending", action="store_true", help="all stale results in this file")
    resume.add_argument("--limit", type=_id, default=10000, help="fail above this many steps (default 10000)")
    recall = actions.add_parser("recall", parents=[options], help="search the mmap file by text")
    recall.add_argument("query")
    recall.add_argument("-k", type=int, default=5, help="maximum matches (default 5)")
    actions.add_parser("serve", parents=[options], help="run the MCP server on stdio for one agent; agents sharing "
                       "the file correct each other (embeddings from TERESIS_EMBED)")
    actions.add_parser("stats", parents=[options], help="show record count and quarantined bytes")
    actions.add_parser("checkpoint", parents=[options], help="persist an index for faster reopening")


def _id(value):
    number = int(value)
    if not 0 < number <= sys.maxsize:
        raise argparse.ArgumentTypeError("expected a positive integer within the platform limit")
    return number


def _resume(store, args):
    if args.pending:
        plan = store.pending(limit=args.limit)
    elif args.goal:
        plan = store.resume(args.goal, limit=args.limit)
    else:
        plan = store.focus(args.query, limit=args.limit)
    steps, lines = [], []
    for step in plan.steps:
        node = store.get(step.id)
        state = step.state.name.lower()
        row = {"id": step.id, "key": node.key, "state": state, "inputs": step.inputs, "conflicts": step.conflicts}
        if state == "current":
            row["content"] = node.content
        steps.append(row)
        links = [f"{old}->{new}" if old != new else str(old) for old, new in step.inputs]
        detail = " inputs=" + ",".join(links) if links else ""
        if step.conflicts:
            detail += " conflicts=" + ",".join(map(str, step.conflicts))
        lines.append(f"{step.id}\t{state}{detail}\t{node.key}\t{row.get('content', '')}".rstrip())
    return {"goals": plan.goals, "steps": steps}, lines


def run(args):
    try:
        from .mmap_store import Evidence, MmapStore, Relation

        path = args.db if args.db is not None else os.environ.get("TERESIS_MMAP_DB")
        if not path or not path.strip():
            raise ValueError("specify a .teresis file with --db or TERESIS_MMAP_DB")
        if args.mmap_cmd == "recall" and not 0 < args.k <= sys.maxsize:
            raise ValueError("-k must be a positive integer no larger than the platform limit")
        if args.mmap_cmd not in ("remember", "serve") and not Path(path).exists():
            raise ValueError(f"mmap v1 file does not exist: {path}")
        with MmapStore(path) as store:
            if args.mmap_cmd == "serve":
                from .embed import from_env
                from .mmap_mcp import NativeServer

                NativeServer(store, from_env()).serve()
                return 0
            if args.mmap_cmd in ("remember", "derive"):
                if args.mmap_cmd == "derive":
                    record_id = store.derive(args.content, args.input, key=args.key, repair=args.repair)
                else:
                    if args.contradicts and args.key and store.lookup(args.key) in args.contradicts:
                        raise ValueError("cannot replace and dispute the same record; use a different key")
                    evidence = [Evidence(source, Relation.CONTRADICTS) for source in args.contradicts]
                    record_id = store.add(args.content, key=args.key, evidence=evidence)
                result, lines = {"id": record_id}, [f"saved {record_id}"]
            elif args.mmap_cmd == "resume":
                result, lines = _resume(store, args)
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
    except (ImportError, IndexError, OSError, ValueError, RuntimeError) as exc:
        print(f"teresis mmap: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result))
    elif lines:
        print("\n".join(lines))
    return 0
