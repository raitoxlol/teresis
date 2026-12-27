"""Hermes setup, also usable with a native-only Python installation."""

import argparse
import json
import os
from pathlib import Path
import shlex
import sys


def add_parser(sub, common):
    hm = sub.add_parser("hermes", help="Hermes Agent integration")
    hm_sub = hm.add_subparsers(dest="hermes_cmd", required=True)
    hi = hm_sub.add_parser("install", help="install the Teresis memory provider", parents=[common])
    hi.add_argument("--home", default=None, help="Hermes home (default $HERMES_HOME or ~/.hermes)")
    hi.add_argument("--link", action="store_true", help="symlink this checkout instead of copying (dev)")
    hi.add_argument("--activate", action="store_true", help="select Teresis for the named Hermes profile")
    hi.add_argument("--profile", help="Hermes profile for --activate (e.g. default or work)")
    hi.add_argument("--dry-run", action="store_true", help="preflight --activate without changing Hermes config")
    hi.add_argument("--capture-turns", action=argparse.BooleanOptionalAction, default=None,
                    help="with --activate: save conversations in the local database so Hermes can recall them "
                         "(on for a first install; an existing install keeps its setting)")
    hi.add_argument("--import-existing", action=argparse.BooleanOptionalAction, default=None,
                    help="with --activate: import existing MEMORY.md and USER.md into Teresis "
                         "(automatic on a first install when those files exist)")
    him = hm_sub.add_parser("import", help="import built-in Hermes MEMORY.md and USER.md into teresis", parents=[common])
    him.add_argument("--home", default=None, help="Hermes home or profile dir (default $HERMES_HOME or ~/.hermes)")
    him.add_argument("--scope", default=None, help="target scope for MEMORY.md (default from config.yaml)")
    him.add_argument("--user-scope", default=None,
                     help="target scope for USER.md (default: hermes/<profile>/user[/<scope>], private to the profile; "
                          "'user' shares it with other profiles and MCP agents)")
    him.add_argument("--dry-run", action="store_true", help="count entries without writing")


def main(argv):
    parser = argparse.ArgumentParser(prog="teresis")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", help="private .agent journal or SQLite database path")
    common.add_argument("--json", action="store_true", help="machine-readable output")
    add_parser(parser.add_subparsers(required=True), common)
    return run(parser.parse_args(argv), parser)


def run(args, p):
    from .hermes_setup import import_memories, install

    if args.home is not None and not str(args.home).strip():
        p.error("--home must be a non-empty path")
    env_home = os.environ.get("HERMES_HOME")
    if args.home is None and env_home is not None and not env_home.strip():
        p.error("HERMES_HOME is set but empty; unset it or pass --home <dir>")
    home = args.home or env_home or str(Path.home() / ".hermes")
    if args.hermes_cmd == "install":
        if args.activate:
            from .hermes_install import _CAPTURE_KEY, activate

            if args.home is not None or args.link:
                p.error("hermes install --activate cannot be combined with --home or --link")
            profile = args.profile or "default"
            try:
                res = activate(profile, args.db, dry_run=args.dry_run,
                               capture_turns=args.capture_turns,
                               import_existing=args.import_existing)
            except (ImportError, OSError, ValueError) as exc:
                print(f"Teresis Hermes setup stopped: {exc}", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"{res['status']}: Teresis for Hermes profile {res['profile']} → {res['db']}")
                if res.get("backend") == "native":
                    print("Private native journal. Save facts explicitly. Conversation capture is off.")
                    print(f"Open in Studio with teresis ui --db {shlex.quote(res['db'])}")
                if res.get("plugin_update"):
                    print(f"planned: plugin files {res['plugin_update']}" if args.dry_run
                          else f"Plugin files: {res['plugin_update']}")
                profile_arg = shlex.quote(res["profile"])
                if res.get("defaults_now_off"):
                    names = " and ".join(key.rsplit(".", 1)[1] for key in res["defaults_now_off"])
                    them = "them" if len(res["defaults_now_off"]) > 1 else "it"
                    print(f"Note: the old plugin had {names} on by default. This version has {them} off, "
                          f"and this profile does not set {them}, so {them} will be off. To keep {them} on:")
                    for key in res["defaults_now_off"]:
                        print(f"  hermes --profile {profile_arg} config set {key} true")
                if res.get("user_scope_now_private"):
                    print("Note: the old plugin saved USER facts to the shared 'user' scope. This version saves them "
                          "per profile and no longer reads 'user' by default; nothing was moved. To keep reading "
                          "those facts:")
                    value = shlex.quote(res.get("extra_scopes_with_user") or "user")
                    print(f"  hermes --profile {profile_arg} config set plugins.teresis.extra_scopes {value}")
                if args.dry_run:
                    if res.get("capture_turns") == "planned":
                        print("planned: turn capture on")
                    if imp := res.get("imported"):
                        total = imp["memory_entries"] + imp["user_entries"]
                        print(f"planned: import {total} existing Hermes memor{'y' if total == 1 else 'ies'}")
                else:
                    if imp := res.get("imported"):
                        print(f"Imported {imp['created']} existing Hermes memor{'y' if imp['created'] == 1 else 'ies'} "
                              f"({imp['duplicates']} already present).")
                    print(f"Check: hermes --profile {shlex.quote(res['profile'])} memory status")
                    print("Start a new Hermes session to use Teresis.")
                    if res.get("capture_turns") == "on":
                        print(f"Conversations are saved on this computer in {res['db']}. To turn that off: "
                              f"hermes --profile {shlex.quote(res['profile'])} config set "
                              "plugins.teresis.capture_turns false")
                    elif "capture_turns" not in res and _CAPTURE_KEY not in res.get("defaults_now_off", ()):
                        print("To let recall use past conversation, turn capture on: "
                              f"hermes --profile {shlex.quote(res['profile'])} config set "
                              "plugins.teresis.capture_turns true")
            return 0
        if args.profile or args.dry_run or args.db or args.capture_turns is not None or args.import_existing is not None:
            p.error("--profile, --dry-run, --db, --capture-turns and --import-existing apply to hermes install --activate")
        try:
            dest = install(home, link=args.link)
        except (ImportError, OSError, ValueError) as exc:
            print(f"Teresis Hermes setup stopped: {exc}", file=sys.stderr)
            return 1
        print(f"installed teresis provider at {dest}\nactivate: hermes config set memory.provider teresis")
        return 0
    try:
        res = import_memories(home, db_path=args.db, scope=args.scope, user_scope=args.user_scope,
                              dry_run=args.dry_run)
    except (ImportError, OSError, ValueError) as exc:
        print(f"Teresis Hermes import stopped: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        mode = "dry-run" if res["dry_run"] else f"created {res['created']}, skipped {res['duplicates']} duplicates"
        print(f"hermes import ({res['hermes_home']} -> {res['db_path']}): "
              f"{res['memory_entries']} MEMORY.md ({res['scope']}), "
              f"{res['user_entries']} USER.md ({res['user_scope']}) — {mode}")
    return 0
