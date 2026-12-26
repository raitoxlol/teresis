"""Stand-alone journal commands. Import the native engine only on execution."""

import argparse
import json
from pathlib import Path
import sys

COMMANDS = ("agent", "agent-models", "agent-compact", "agent-verify")


def add_parsers(sub):
    agent = sub.add_parser("agent", help="serve one native agent context over MCP stdio")
    agent.add_argument("--db", required=True, metavar="PROJECT.agent")
    agent.add_argument("--session", required=True, help="unique, stable name for one context")
    agent.add_argument("--branch", default="main")
    encoders = agent.add_mutually_exclusive_group()
    encoders.add_argument("--embed-model", help="embed writes and queries with this local Ollama model")
    encoders.add_argument("--models", nargs="?", const="", metavar="DIR",
                          help="search by meaning and reread results with the models from `teresis agent-models`")
    agent.add_argument("--fast", action="store_true", help="with --models: use the smaller, faster reader")
    models = sub.add_parser("agent-models", help="download the models that agent recall can run (about 240 MB)")
    models.add_argument("--dir", help="where to keep them (default: ~/.cache/teresis/agent-models)")

    compact = sub.add_parser("agent-compact", help="expire old agent history and replace its journal")
    compact.add_argument("--db", required=True, metavar="PROJECT.agent")
    compact.add_argument("--keep-revisions", required=True, type=int, help="retain this many recent journal revisions")

    verify = sub.add_parser("agent-verify", help="check an existing journal without modifying it")
    verify.add_argument("--db", required=True, metavar="PROJECT.agent")


def main(argv):
    parser = argparse.ArgumentParser(prog="teresis")
    add_parsers(parser.add_subparsers(dest="cmd", required=True))
    return run(parser.parse_args(argv))


def run(args):
    if args.cmd == "agent-verify":
        try:
            from ._mmap_native import AgentEngine

            path = Path(args.db)
            if path.suffix != ".agent" or not path.is_file():
                raise ValueError("expected an existing .agent journal")
            revision = AgentEngine.verify_file(str(path))
            print(json.dumps({"verified": True, "revision": revision}))
            return 0
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            print(f"teresis agent-verify: {exc}", file=sys.stderr)
            return 1
    if args.cmd == "agent-models":
        try:
            from .agent_models import fetch

            print(fetch(args.dir, say=lambda line: print(f"fetching {line}", file=sys.stderr)))
            return 0
        except (ImportError, OSError, ValueError) as exc:
            print(f"teresis agent-models: {exc}", file=sys.stderr)
            return 1
    if args.cmd == "agent-compact":
        try:
            from .agent_store import AgentStore

            if not Path(args.db).is_file():
                raise ValueError("expected an existing agent journal")
            with AgentStore(args.db) as store:
                cutoff = store.compact(keep_revisions=args.keep_revisions)
            print(json.dumps({"oldest_revision": cutoff}))
            return 0
        except (ImportError, OSError, ValueError, RuntimeError, TypeError) as exc:
            print(f"teresis agent-compact: {exc}", file=sys.stderr)
            return 1
    if args.cmd == "agent":
        try:
            from .agent_mcp import AgentServer
            from .agent_store import AgentStore

            encoder = reader = None
            if args.fast and args.models is None:
                raise ValueError("--fast needs --models")
            if args.models is not None:
                from .agent_models import load

                encoder, reader = load(args.models or None, fast=args.fast)
            elif args.embed_model:
                from .embed import OllamaEmbedder

                encoder = OllamaEmbedder(args.embed_model, "http://127.0.0.1:11434", no_redirect=True)
            with AgentStore(args.db, branch=args.branch, embedder=encoder, reader=reader) as store:
                store.sync(args.session)
                AgentServer(store, args.session).serve()
            return 0
        except (ImportError, IndexError, OSError, ValueError, RuntimeError) as exc:
            print(f"teresis agent: {exc}", file=sys.stderr)
            return 1
