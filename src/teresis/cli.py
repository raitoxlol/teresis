"""Command line interface: `teresis <command>`."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sqlite3
import stat
import sys
import tempfile
from copy import copy
from pathlib import Path

from . import __version__
from . import clients as _clients
from . import dream
from . import hermes_setup
from . import lessons as _lessons
from . import mmap_cli
from . import project_cli
from . import rendering as _rendering
from .branches import RecallProbe
from .diff import word_diff
from .schema import check_database_overlap, check_output_path
from .store import MemoryStore, default_db_path, scope_chain
from .temporal import parse_as_of
from .text import error_text


def _memory_text(m, previous=None) -> str:
    meta = f"{m.kind} · {m.scope}" + (f" · key={m.key}" if m.key else "")
    score = f" · {m.score:.3f}" if m.score is not None else ""
    state = " · SUPERSEDED" if m.superseded_by else (" · DELETED" if m.deleted_at is not None else "")
    if getattr(m, "_needs_recheck", False):
        state += " · needs_recheck"
    content = m.content
    if _lessons.fields(m.kind, m.meta):
        content = _rendering.memory_content(m).replace("\n", "\n  ")
    text = f"{m.id}  [{meta}{score}{state}]\n    {content}"
    if previous is not None:
        changes = word_diff(_lessons.summary(previous.content, previous.kind, previous.meta),
                            _lessons.summary(m.content, m.kind, m.meta))
        if changes:
            text += f"\n    diff: {changes}"
    if m.why:
        text += f"\n    why: {m.why}"
    return text


def _print_mems(mems, as_json: bool, show_diff: bool = False, *, budget: int | None = None) -> list[str]:
    def compact(m):
        row = m.to_dict(compact=True)
        if getattr(m, "_hide_successor", False):
            row.pop("superseded_by", None)
        return row

    if as_json and budget is None:
        print(json.dumps([compact(m) for m in mems], indent=2))
        return [m.id for m in mems]
    shown, lines = [], []
    used = 3 if as_json else 0  # array brackets and the final newline
    previous = None
    for m in mems:
        if (via := getattr(m, "_context_of", None)) and via not in shown:
            continue
        if as_json:
            text = json.dumps(compact(m), ensure_ascii=False)
        else:
            text = _memory_text(m, previous if show_diff else None)
        cost = len(text) + (0 if as_json and not lines else 1)
        if budget is not None and used + cost > budget * 4:
            continue
        used += cost
        if as_json:
            lines.append(text)
        else:
            print(text)
        shown.append(m.id)
        previous = m
    if as_json:
        print("[" + ",".join(lines) + "]")
    elif not shown:
        message = "(no memories fit)" if mems else "(no memories)"
        if budget is None or len(message) + 1 <= budget * 4:
            print(message)
    return shown


def _visible_versions(store, mems, allowed):
    if allowed is None:
        return mems
    from .mcp import _sanitize_restricted_dict

    out = []
    for m in mems:
        # Keep the actual lifecycle and revision for lesson display and index costs.
        visible = copy(m)
        if m.superseded_by:
            successor = store.get(m.superseded_by)
            visible._hide_successor = successor is None or not allowed(successor.scope)
        row = {"meta": dict(m.meta) if isinstance(m.meta, dict) else {}}
        _sanitize_restricted_dict(row, store, allowed)
        visible.meta = row.get("meta", {})
        out.append(visible)
    return out


def _open_store(args):
    """MemoryStore for ``args.db``, or raise a user-readable error (never a traceback)."""
    try:
        if args.cmd == "ui" and args.demo:
            from .demo import open_demo

            return open_demo()
        if args.cmd == "conflicts" and args.reopen:
            path = Path(args.db) if args.db else default_db_path()
            if not path.exists():
                raise ValueError("no database to reopen this pair in")
            return MemoryStore(path, embedder=None, reranker=None)
        preview = args.cmd in ("packet", "user")
        if (preview or args.cmd in ("ask", "why", "get", "timeline", "history", "conflicts", "resume", "changes", "citations")
                or (args.cmd == "goal" and args.operation in ("list", "show", "history", "queue", "review",
                                                              "context", "evaluate", "preview", "metrics"))
                or (args.cmd == "handoff" and args.operation in ("list", "resume"))
                or (args.cmd == "blocks" and args.action in ("list", "get"))
                or (args.cmd == "decision" and args.operation != "record")
                or (args.cmd == "checkpoint" and args.operation == "list")
                or (args.cmd == "sessions" and args.sessions_cmd in ("search", "recall", "show", "list"))
                or (args.cmd == "restore" and args.apply is None)
                or (args.cmd == "branch" and args.branch_cmd in ("list", "diff", "recall"))):
            path = Path(args.db) if args.db else default_db_path()
            try:
                info = path.stat()
            except FileNotFoundError:
                if preview and str(path) != ":memory:":
                    raise ValueError(f"no database at {path}") from None
                info = None
            if info is None or (stat.S_ISREG(info.st_mode) and info.st_size == 0):
                return MemoryStore(":memory:", embedder=None, reranker=None)
            if preview:
                return MemoryStore(path, read_only="query_only")
            return MemoryStore(path, read_only=True, embedder=None, reranker=None)
        if args.cmd == "dream":
            return MemoryStore(args.db, read_only=True, embedder=None, reranker=None)
        if args.cmd == "branch" and args.branch_cmd == "merge":
            return MemoryStore(args.db, reranker=None)
        if args.cmd in ("branch", "checkpoint", "decision", "handoff", "goal") or (
                args.cmd == "blocks" and args.action == "delete"):
            return MemoryStore(args.db, embedder=None, reranker=None)
        if args.cmd == "recall":
            return MemoryStore(args.db, one_shot_recall=True)
        return MemoryStore(args.db)
    except OSError as exc:
        raise ValueError(f"cannot open database {args.db or default_db_path()}: {error_text(exc)}") from None


def _read_scopes(store, args, grants, default=None):
    scope, inherit = args.scope, not args.no_inherit
    if not grants:
        return scope if scope is not None else default, inherit
    if scope is not None:
        scope = _clients.clean_scope(scope)
        if not grants.can_read(scope):
            raise PermissionError("scope is outside this client's read grants")
    _, exact = store._scope_filter([scope] if scope else grants.scopes, inherit)
    return [s for s in exact if grants.can_read(s)], False


def _read_records(store, args) -> int:
    from . import decisions

    missing, more = [], []
    with store._snapshot():
        grants = _clients.load(store, args.acting_client) if args.acting_client is not None else None
        allowed = grants.can_read if grants else None
        if args.cmd == "recall":
            if args.k < 1 or (args.budget is not None and args.budget < 1):
                raise ValueError("--k and --budget must be positive")
            scope, inherit = _read_scopes(store, args, grants)
            mems = store.recall(
                args.query, scope=scope, inherit=inherit, k=args.k, kinds=args.kind,
                tags=args.tag, budget_tokens=args.budget, defer_budget=True, as_of=args.as_of,
                since=args.since, until=args.until, explain=args.explain, rest=more if args.index else None,
                touch=False)
        elif args.cmd == "get":
            mems = []
            for ref in dict.fromkeys(args.ids):
                m = store.resolve_uri(ref, allowed=allowed)
                if m is None or m.deleted_at is not None:
                    missing.append(ref)
                else:
                    mems.append(m)
        elif args.cmd == "timeline":
            mems = store.timeline(args.id, before=args.before, after=args.after, allowed=allowed)
        else:
            scope = args.scope
            if grants and scope is not None:
                scope = _clients.clean_scope(scope)
                if not allowed(scope):
                    raise PermissionError("scope is outside this client's read grants")
            if args.parents:
                from .mcp import predecessor_reply

                if not args.id or args.key is not None:
                    raise ValueError("--parents requires an id and no --key")
                text, data = predecessor_reply(store, args.id, scope=scope, allowed=allowed,
                                               limit=20 if args.limit is None else args.limit, offset=args.offset or 0)
                print(json.dumps(data, indent=2) if args.json else text)
                return 0
            if args.limit is not None or args.offset is not None:
                raise ValueError("--limit and --offset require --parents")
            mems = store.history(args.id, scope=scope, key=args.key, allowed=allowed)
        mems = _visible_versions(store, mems, allowed)
        more = _visible_versions(store, more, allowed)
        if args.cmd != "recall" or args.as_of is None:
            decisions.mark_results(store, mems + more)

    if args.cmd == "recall" and args.index:
        from .mcp import index_reply

        text, data = index_reply(mems, more, budget_tokens=args.budget, as_json=args.json)
        print(text)
        shown = [row["id"] for row in data["index"]]
    else:
        shown = _print_mems(mems, args.json, show_diff=args.cmd == "history" and not args.no_diff,
                            budget=args.budget if args.cmd == "recall" else None)
    if grants is None and args.cmd == "recall" and args.as_of is None:
        store._touch(shown)
    if missing:
        print(f"not found: {', '.join(missing)}", file=sys.stderr)
        return 1
    return 1 if args.cmd == "history" and not mems else 0


def _block_command(store, args) -> int:
    from . import blocks

    action = args.action
    if action != "list" and not args.name:
        raise ValueError(f"blocks {action} needs a block name")
    if action != "list" and args.no_inherit:
        raise ValueError("--no-inherit is for blocks list")
    if action not in ("set", "append") and (args.expect_new or args.max_chars is not None):
        raise ValueError("--expect-new and --max-chars require blocks set or append")
    client = _clients.clean_id(args.acting_client) if args.acting_client is not None else None
    scope = blocks.clean_scope(args.scope)
    if client:
        scope = _clients.clean_scope(scope)
    if action in ("list", "get"):
        if args.expected_revision is not None:
            raise ValueError("--expected-revision requires blocks set, append or delete")
        with store._snapshot():
            allowed = _clients.load(store, client).can_read if client else None
            if allowed and not allowed(scope):
                raise PermissionError("scope is outside this client's read grants")
            if action == "get":
                item = store.get_block(args.name, scope=scope, allowed=allowed)
                if item is None:
                    raise ValueError(f"not found: {args.name}")
                records = [item]
            else:
                records = store.list_blocks(scope, inherit=not args.no_inherit, allowed=allowed)
        if args.json:
            print(json.dumps(records[0] if action == "get" else records, indent=2))
        elif not records:
            print("no core blocks")
        else:
            for b in records:
                print(f"[{b['name']}] ({b['scope']} · {b['chars']}/{b['max_chars']} chars · ~{b['tokens']} tok"
                      f" · revision {b['revision']})\n  {b['content']}")
        return 0

    # The store calls this again under the final writer lock after preparing the vector.
    def may_write(target):
        return client is None or _clients.load(store, client).can_write(target)

    if action == "delete":
        print(store.delete_block(args.name, scope=scope, allowed=may_write, expected_revision=args.expected_revision))
        return 0
    meta = ({"origin": "assistant-tool", "trust": "assistant", "client": client} if client
            else {"origin": "user-explicit-tool", "trust": "human"})
    b = store.set_block(args.name, args.content, scope=scope, max_chars=args.max_chars, append=action == "append",
                        expected_revision=args.expected_revision, expect_new=args.expect_new, allowed=may_write, meta=meta)
    print(json.dumps(b, indent=2) if args.json else
          f"{b['status']} block {b['name']} ({b['chars']}/{b['max_chars']} chars · revision {b['revision']})")
    return 0


def _cited_read(store, args) -> int:
    from . import answers, receipt

    with store._snapshot():
        grants = _clients.load(store, args.acting_client) if args.acting_client is not None else None
        if args.cmd == "why":
            text, data = receipt.explain(store, args.ids, allowed=grants.can_read if grants else None)
        else:
            scope, inherit = _read_scopes(store, args, grants, default="global")
            data = store.ask(args.query, scope=scope, inherit=inherit, limit=args.limit, budget_tokens=args.budget)
            text = answers.render(data)
            if data["status"] == "no_match":
                from . import sessions as _sess

                hint = _sess.ask_pointer(store, args.query, can_read=grants.can_read if grants else None)
                if hint:
                    data["past_sessions"] = hint
                    names = " and ".join(_sess.HARNESS_NAMES.get(h, h) for h in hint["harnesses"])
                    text += (f"\nNot in saved memory. {hint['matches']} message(s) in past {names} "
                             f"sessions mention this; search them with: "
                             f"teresis sessions search \"{args.query}\"")
    print(json.dumps(data, indent=2) if args.json else text)
    return 1 if args.cmd == "why" and not data["receipts"] else 0


def _selected_profile_user(scopes):
    return next((s for s in scopes if re.fullmatch(r"hermes/[^/]+/user(/[^/]+)?", s)), None)


def _user_model(store, exact, profile) -> int:
    """The standing memory every non-trivial packet opens with, in injection order."""
    from . import decisions, evidence as _evidence

    with store._snapshot():
        rows = store.standing(exact, inherit=False, limit=200, profile_user_scope=profile,
                              shadowed_user_keys=store.user_fallback_keys(exact, profile))
        states = decisions.live_states(store, exact)
    cap = _evidence.MAX_CORE
    if not rows:
        print("no standing memory yet — pin a memory or save keyed facts in the user scope")
        return 0
    print(f"{len(rows)} standing row(s) in priority order (cap {cap} per turn):\n")
    for n, m in enumerate(rows, 1):
        why = _evidence.NEEDS_RECHECK if states.get(m.id) is False else _evidence.trust_gate(m)
        key = f" {m.key}" if m.key else ""
        pin = "pinned" if m.pinned else "user-scope"
        gate = f"BLOCKED: {why}" if why else "eligible"
        print(f"  {n}. [{m.kind}{key}] ({pin}, {gate}) {m.content[:100]}")
    if len(rows) > cap:
        print(f"\nup to {cap} eligible rows fit in the standing section of a packet")
    return 0


def _packet(store, args) -> int:
    """Preview the standing section or the full packet with the profile's exact read scopes."""
    from . import evidence as _evidence

    scopes = [s.strip("/ ") for s in (args.scope or ["hermes/default", "user"]) if s.strip("/ ")]
    if not scopes and args.cmd == "packet":
        raise ValueError("packet needs a non-empty --scope")
    exact = hermes_setup.authorized_read_scopes(scopes)
    profile = _selected_profile_user(scopes)
    if args.cmd == "user":
        return _user_model(store, exact, profile)

    opts = _evidence.PacketOptions(min_score=args.min_score, linked=args.linked,
                                   episodes=not args.no_episodes, explain=args.explain)
    packet = _evidence.build_packet(
        store, args.query, exact, limit=args.k, budget=args.budget, options=opts, inherit=False,
        trivial=hermes_setup.resolve_trivial_prompt(), profile_user_scope=profile)
    if args.json:
        print(json.dumps(packet.to_dict(), indent=2, default=str))
    elif args.explain:
        print(_evidence.explain_text(packet))
    elif packet.text:
        print(packet.text)
    else:
        print(f"(nothing would be injected: {packet.empty_reason})")
    return 0


def _sync_command(args) -> int:
    from contextlib import nullcontext

    from . import sync

    db = Path(args.db) if args.db else default_db_path()
    if args.sync_cmd == "merge":
        print(json.dumps(sync.merge_database(Path(args.src), db, dry_run=args.dry_run)))
    elif args.sync_cmd in ("import", "pull"):
        pw = sync.passphrase(args.key_env)
        if args.sync_cmd == "import":
            inp = Path(args.inp)
            check_database_overlap(inp, db)
            records = sync.read_bundle(inp, pw)
        else:
            inp = Path(args.inp) if args.inp else None
            records = sync.pull_bundle(args.src, inp, pw, database=db)
        print(json.dumps(sync.merge_into(db, records, dry_run=args.dry_run)))
    else:
        pw = sync.passphrase(args.key_env, confirm=True)
        with (nullcontext() if args.out else tempfile.TemporaryDirectory()) as tmp:
            out = Path(args.out) if args.out else Path(tmp) / "teresis-sync.json"
            check_output_path(out, db)
            with MemoryStore(db, embedder=None, reranker=None) as store:
                print(json.dumps(sync.export_bundle(store, out, pw, getattr(args, "scope", None))))
            if args.sync_cmd == "push":
                sync.push(out, args.to)
    return 0


def _backup(args) -> int:
    """`teresis backup`: a consistent snapshot of the whole SQLite file (vectors, links, history),
    taken with the online backup API so agents can keep writing while it runs."""
    import os

    path = Path(args.db) if args.db else default_db_path()
    if not path.exists():
        print(f"teresis: no database at {path}", file=sys.stderr)
        return 1
    out = Path(args.out)
    try:  # write to a fresh temporary neighbour first, so the target never halves a failure
        check_output_path(out, path)
        if os.path.lexists(out) and not args.force:
            raise ValueError(f"{out} already exists (pass --force to overwrite it)")
        out.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        tmp = None
        for _ in range(16):
            candidate = out.with_name(f".{out.name}.{os.urandom(6).hex()}.tmp")
            try:
                fd = os.open(candidate, flags, 0o600)
                os.close(fd)
                tmp = candidate
                break
            except FileExistsError:
                continue
        if tmp is None:
            raise FileExistsError(f"could not create a temporary file next to {out}")
        try:
            src = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
            try:
                dst = sqlite3.connect(str(tmp))
                try:
                    src.backup(dst)
                    # A restored copy must not deliver learned material or start duplicate jobs automatically.
                    from . import goals
                    if goals.installed(dst):
                        with dst:
                            dst.execute("UPDATE goals SET status='paused',version=version+1 WHERE status='active'")
                            if dst.execute("SELECT 1 FROM sqlite_master WHERE name='learn_versions'").fetchone():
                                dst.execute("UPDATE learn_versions SET status='tested' WHERE status='active'")
                            if dst.execute("SELECT 1 FROM sqlite_master WHERE name='learn_policies'").fetchone():
                                dst.execute("UPDATE learn_policies SET status='tested' WHERE status='active'")
                    check = dst.execute("PRAGMA quick_check").fetchone()[0]
                finally:
                    dst.close()
            finally:
                src.close()
            if check != "ok":
                raise ValueError(f"the backup copy failed its integrity check ({check}); nothing was written")
            os.replace(tmp, out)
        except BaseException:
            tmp.unlink(missing_ok=True)
            for suffix in ("-wal", "-shm"):  # sidecars of the temporary copy, never of the target
                Path(f"{tmp}{suffix}").unlink(missing_ok=True)
            raise
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"teresis: backup failed: {error_text(exc)}", file=sys.stderr)
        return 1
    size = out.stat().st_size
    payload = {"path": str(out), "bytes": size, "quick_check": "ok"}
    print(json.dumps(payload) if args.json else f"backup → {out} ({size / 1024:.0f} KB, quick_check ok)")
    return 0


def _sessions_command(store, args, can_read) -> int:
    """`teresis sessions <sub>`; sync/forget are owner-only, reads honour --client grants."""
    from . import sessions as _sessions

    sub = args.sessions_cmd
    if sub == "sync":
        if args.acting_client is not None:
            raise PermissionError("sessions sync is owner-only; run it without --client")
        res = _sessions.sync(store, home=args.home,
                             only=args.only.split(",") if args.only else None)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            for h, s in res["harnesses"].items():
                parts = (f"{h}: {s['files']} files, {s['sessions']} sessions, "
                         f"{s['messages_added']} messages added")
                for key in ("duplicates", "unreadable"):
                    if s[key]:
                        parts += f", {s[key]} {key}"
                print(parts)
            print(f"total: {res['messages']} messages indexed")
        return 0
    if sub == "forget":
        if args.acting_client is not None:
            raise PermissionError("sessions forget is owner-only; run it without --client")
        n = _sessions.forget(store, harness=args.harness, session_id=args.session, all=args.all)
        out = {"removed": n}
        print(json.dumps(out) if args.json else f"forgot {n} session{'s' if n != 1 else ''}")
        return 0
    if sub == "recall":
        from . import session_recall

        text, data = session_recall.recall(store, args.query, harness=args.harness, project=args.project,
                                           since=args.since, until=args.until, limit=args.limit,
                                           budget_tokens=args.budget, can_read=can_read, cursor=args.cursor)
        print(json.dumps(data, indent=2) if args.json else text)
        return 0
    if sub == "search":
        hits = _sessions.search(store, args.query, harness=args.harness, project=args.project,
                                since=args.since, until=args.until, limit=args.limit, can_read=can_read)
        if args.json:
            print(json.dumps(hits, indent=2))
        elif not hits:
            print("(no past session messages match)")
        else:
            for h in hits:
                project = Path(h["project"]).name if h["project"] else "?"
                print(f"{h['at'] or '?'} · {h['harness']} · {project}\n{h['snippet']}\n{h['ref']}")
        return 0
    if sub == "list":
        rows = _sessions.recent(store, harness=args.harness, project=args.project,
                                limit=args.limit, can_read=can_read)
        if args.json:
            print(json.dumps(rows, indent=2))
        elif not rows:
            print("(no past sessions indexed)")
        else:
            for r in rows:
                project = Path(r["project"]).name if r["project"] else "?"
                print(f"{_sessions._iso(r['ended_at']) or '?'} · {r['harness']} · {project} · "
                      f"{r['messages']} msgs  {r['title'] or ''}\n{r['ref']}")
        return 0
    data = _sessions.show(store, args.ref, before=args.before, after=args.after, can_read=can_read)
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        s = data["session"]
        print(f"{s['harness']} · {s['project'] or '?'} · {s['title'] or ''}\n{s['ref']}")
        for m in data["messages"]:
            print(f"#{m['seq']} {m['role']} {m['at'] or ''}\n{m['text']}")
        if data["more_before"] or data["more_after"]:
            print(f"(more_before={data['more_before']} more_after={data['more_after']})")
    return 0


def _conflicts(store, args):
    from . import dismissals

    if args.reopen:
        if not dismissals.reopen(store, *args.reopen, args.token, scope=args.scope):
            raise ValueError("this pair changed. Check conflicts --kept before reopening")
        print(json.dumps({"reopened": True}) if args.json else "Reopened pair. Both memories stay active.")
        return

    if args.kept:
        kept, _ = dismissals.page(store, args.scope, limit=args.limit, offset=args.offset or 0)
        pairs = [{"dismissed_at": p.dismissed_at, "token": p.token,
                  "newer": p.newer.to_dict(compact=True), "older": p.older.to_dict(compact=True)}
                 for p in kept]
    else:
        pairs = store.conflicts(args.scope or None, limit=args.limit)
    if args.json:
        print(json.dumps(pairs, indent=2))
    elif not pairs:
        print("No kept pairs." if args.kept else "No likely conflicts.")
    else:
        for pair in pairs:
            a, b = pair["newer"], pair["older"]
            label = "kept" if args.kept else f"{pair['similarity']:.2f}"
            print(f"{label}  [{a['id']}] {a['content']}\n      vs [{b['id']}] {b['content']}")
            if args.kept:
                print("      " + shlex.join(["--reopen", a["id"], b["id"], "--token", pair["token"]]))


def _branch_command(store, args) -> int:
    branches = store.branches(args.scope)
    op = args.branch_cmd
    if op == "list":
        result = {"branches": branches.list()}
    elif op == "fork":
        result = branches.fork(args.name, parent=args.parent)
    elif op == "remember":
        result = branches.remember(args.name, args.content, key=args.key, kind=args.kind, tags=args.tag,
                                   importance=args.importance, pinned=args.pin, ttl_days=args.ttl,
                                   replaces=args.replaces).to_dict()
    elif op == "recall":
        result = {"memories": [m.to_dict(compact=True) for m in branches.recall(args.name, args.query, k=args.k)]}
    elif op == "diff":
        result = branches.diff(args.name)
    elif op == "merge":
        result = branches.merge(args.name, probes=[RecallProbe(query, mid, args.k) for query, mid in args.probe])
    elif op == "rollback":
        result = branches.rollback(args.merge_id)
    else:
        branches.delete(args.name)
        result = {"status": "deleted", "name": args.name}
    print(json.dumps(result, indent=None if args.json else 2, ensure_ascii=False))
    return int(result.get("status") == "blocked")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default=argparse.SUPPRESS,
                        help="database path (default $TERESIS_DB or ~/.local/share/teresis/memory.db)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")

    p = argparse.ArgumentParser(prog="teresis", description="Local long-term memory for agents.")
    p.add_argument("--db", default=None, help="database path (default $TERESIS_DB or ~/.local/share/teresis/memory.db)")
    p.add_argument("--json", action="store_true", default=False, help="machine-readable output")
    p.add_argument("--client", dest="acting_client", metavar="ID",
                   help="use owner-granted scopes for direct memory and vault commands")
    p.add_argument("--version", action="version", version=f"teresis {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    demo = sub.add_parser("demo", help="see how Teresis catches a changed meeting time offline",
                          description="Check a change of plan using temporary notes. Ignores --db and TERESIS_DB. "
                                      "The optional C++ engine also checks a draft reminder.")
    demo.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")
    demo.add_argument("--db", help=argparse.SUPPRESS)
    mmap_cli.add_parser(sub)
    transfer = sub.add_parser("agent-migrate", help="copy one SQLite scope to a new standalone agent journal")
    source = transfer.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-sqlite", type=Path, metavar="SOURCE.db")
    source.add_argument("--hermes-home", type=Path, metavar="PROFILE",
                        help="copy this private profile’s facts into teresis/migrated.agent")
    transfer.add_argument("--db", type=Path, default=argparse.SUPPRESS, metavar="PROJECT.agent")
    transfer.add_argument("--scope", help="one exact scope in a single trust boundary")
    transfer.add_argument("--dry-run", action="store_true", help="validate and report counts without writing")
    transfer.add_argument("--with-history", action="store_true", help="include superseded fact revisions")
    transfer.add_argument("--facts-only", action="store_true", help="allow other live record kinds to be excluded")
    transfer.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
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

    branch = sub.add_parser("branch", help="stage and merge isolated memory writes", parents=[common])
    actions = branch.add_subparsers(dest="branch_cmd", required=True)
    for op in ("list", "fork", "remember", "recall", "diff", "merge", "rollback", "delete"):
        action = actions.add_parser(op, parents=[common])
        action.add_argument("-s", "--scope", default="global", help="one exact scope (default global)")
        if op == "rollback":
            action.add_argument("merge_id")
        elif op != "list":
            action.add_argument("name")
        if op == "fork":
            action.add_argument("--parent", default="main")
        elif op == "remember":
            action.add_argument("content")
            action.add_argument("--key")
            action.add_argument("--kind", default="fact")
            action.add_argument("--tag", action="append", default=[])
            action.add_argument("--importance", type=float, default=0.5)
            action.add_argument("--pin", action="store_true")
            action.add_argument("--ttl", type=float, metavar="DAYS")
            action.add_argument("--replaces")
        elif op == "recall":
            action.add_argument("query", nargs="?", default="")
        elif op == "merge":
            action.add_argument("--probe", action="append", nargs=2, metavar=("QUERY", "EXPECTED_ID"), default=[])
        if op in ("merge", "recall"):
            action.add_argument("-k", type=int, default=8)

    r = sub.add_parser("remember", help="store a memory", parents=[common])
    r.add_argument("content")
    r.add_argument("-s", "--scope", default="global")
    r.add_argument("-k", "--kind", default="fact")
    r.add_argument("--key")
    r.add_argument("-t", "--tag", action="append", default=[])
    r.add_argument("-i", "--importance", type=float, default=0.5)
    r.add_argument("--pin", action="store_true")
    r.add_argument("--ttl-days", type=float)
    r.add_argument("--source")
    r.add_argument("--trigger", help="when a lesson applies")
    r.add_argument("--step", dest="steps", action="append", help="lesson step, repeat in order")
    r.add_argument("--check", dest="checks", action="append", help="lesson verification, repeat as needed")
    r.add_argument("--why", help="reasoning behind a lesson")
    r.add_argument("--dead-end", dest="dead_ends", action="append", help="rejected lesson approach and its reason")
    r.add_argument("--when", help="observed condition for an accountable lesson")
    r.add_argument("--how", action="append", help="accountable lesson step, repeat in order")
    r.add_argument("--lesson-source", help="evidence or citation for an accountable lesson")
    r.add_argument("--exception", help="condition that blocks application of an accountable lesson")

    le = sub.add_parser("lesson", help="evaluate or revoke a lesson", parents=[common])
    le.add_argument("action", choices=["evaluate", "revoke"])
    le.add_argument("id")
    le.add_argument("--observed", default="", help="confirmed condition to match")
    le.add_argument("--exception-present", action=argparse.BooleanOptionalAction, default=None)
    le.add_argument("--expected-revision", help="check this revision before revoking")

    ask = sub.add_parser("ask", help="look up current evidence with dates and source IDs", parents=[common])
    ask.add_argument("query")
    ask.add_argument("-s", "--scope", help="search scope (default global or the client's granted scopes)")
    ask.add_argument("--no-inherit", action="store_true", help="skip parent scopes")
    ask.add_argument("--budget", type=int, default=800, help="estimated tokens in the answer (1–4000)")
    ask.add_argument("--limit", type=int, default=5, help="maximum number of complete records (1–10)")
    ask.add_argument("--client", dest="project_client", metavar="ID", help="registered local client ID")

    q = sub.add_parser("recall", help="search memories", parents=[common])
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

    g = sub.add_parser("get", help="full text of memories by id or memory:// URI", parents=[common])
    g.add_argument("ids", nargs="+", help="memory ids or memory://scope/key URIs")
    tl = sub.add_parser("timeline", help="memories saved right before and after an id or memory:// URI", parents=[common])
    tl.add_argument("id")
    tl.add_argument("--before", type=int, default=3)
    tl.add_argument("--after", type=int, default=3)
    bl = sub.add_parser("blocks", help="named pinned memory blocks", parents=[common])
    bl.add_argument("action", nargs="?", default="list", choices=["list", "get", "set", "append", "delete"])
    bl.add_argument("name", nargs="?")
    bl.add_argument("content", nargs="?")
    bl.add_argument("-s", "--scope", default="user")
    bl.add_argument("--client", dest="project_client", metavar="ID", help="use this client's read or write grants")
    bl.add_argument("--no-inherit", action="store_true", help="list only the exact scope")
    bl.add_argument("--max-chars", type=int, help="64 to 4000 characters. Defaults to the existing limit or 1200")
    guard = bl.add_mutually_exclusive_group()
    guard.add_argument("--expect-new", action="store_true", help="fail if this name is already in use")
    guard.add_argument("--expected-revision", metavar="REVISION", help="edit or delete only the version from get")

    c = sub.add_parser("context", help="prompt-ready memory block", parents=[common])
    c.add_argument("-s", "--scope", default="global")
    c.add_argument("-q", "--query", default="")
    c.add_argument("--budget", type=int, default=1200, help="estimated token cap for the whole prompt")
    c.add_argument("--no-inherit", action="store_true", help="only use the exact scope")
    c.add_argument("--no-background", action="store_true", help="only include pins and task matches")

    u = sub.add_parser("update", help="revise a memory (new version)", parents=[common])
    u.add_argument("id")
    u.add_argument("content", nargs="?")
    u.add_argument("-i", "--importance", type=float)
    u.add_argument("--pin", action=argparse.BooleanOptionalAction, default=None)

    f = sub.add_parser("forget", help="delete a memory", parents=[common])
    f.add_argument("id", nargs="?")
    f.add_argument("-s", "--scope")
    f.add_argument("--key")
    f.add_argument("--hard", action="store_true")

    h = sub.add_parser("history", help="versions of a fact", parents=[common])
    h.add_argument("id", nargs="?")
    h.add_argument("-s", "--scope")
    h.add_argument("--key")
    h.add_argument("--no-diff", action="store_true", help="hide word changes between versions")
    h.add_argument("--parents", action="store_true", help="show records this id directly replaced in its scope")
    h.add_argument("--limit", type=int, help="parents per page (1–100, default 20)")
    h.add_argument("--offset", type=int, help="parents to skip")

    w2 = sub.add_parser("why", help="explain where a memory came from", parents=[common])
    w2.add_argument("ids", nargs="+")
    w2.add_argument("--client", dest="project_client", metavar="ID", help="registered local client ID")

    pk = sub.add_parser("packet", help="show what Hermes prefetch would inject for a query (read-only)",
                        parents=[common])
    pk.add_argument("query")
    pk.add_argument("--explain", action="store_true", help="also show why each memory is in or out")
    pk.add_argument("-s", "--scope", action="append",
                    help="read scope (repeatable). The first is the agent scope, the only one past "
                         "conversation comes from. Default: hermes/default and user")
    pk.add_argument("--budget", type=int, default=hermes_setup.DEFAULTS["prefetch_budget_tokens"],
                    help="estimated token cap (prefetch_budget_tokens, default %(default)s)")
    pk.add_argument("-n", "--k", type=int, default=hermes_setup.DEFAULTS["prefetch_k"],
                    help="max memories (prefetch_k, default %(default)s)")
    pk.add_argument("--min-score", type=float, default=hermes_setup.DEFAULTS["prefetch_min_score"],
                    help="score floor (prefetch_min_score, default %(default)s)")
    pk.add_argument("--linked", action="store_true", help="also try one linked fact (prefetch_linked)")
    pk.add_argument("--no-episodes", action="store_true", help="leave out past conversation (capture_turns off)")

    um = sub.add_parser("user", help="show the standing user model: pinned rows and keyed user facts",
                        parents=[common])
    um.add_argument("-s", "--scope", action="append",
                    help="read scope (repeatable). Default: hermes/default and user")

    rel = sub.add_parser("relations", help="list typed relations, or rebuild rule extraction",
                         parents=[common])
    rel.add_argument("action", nargs="?", default="list", choices=["list", "rebuild"])
    rel.add_argument("-s", "--scope", action="append",
                     help="read scope (repeatable). Default: hermes/default and user")

    project_cli.add_parsers(sub, common)
    sub.add_parser("stats", help="store statistics", parents=[common])
    m = sub.add_parser("maintain", help="purge expired/deleted, optimize indexes", parents=[common])
    m.add_argument("--vacuum", action="store_true")
    sub.add_parser("embed", help="backfill vectors with the configured embedder", parents=[common])
    ex = sub.add_parser("export", help="dump memories (with history) as JSONL to stdout", parents=[common])
    ex.add_argument("--include-deleted", action="store_true",
                    help="also include soft-deleted memories (hard-deleted ones are gone for good)")
    sub.add_parser("import", help="load JSONL from stdin", parents=[common])
    bk = sub.add_parser("backup", help="consistent snapshot of the whole SQLite file (vectors and links included)",
                        parents=[common])
    bk.add_argument("--out", required=True, help="target file (must not exist unless --force)")
    bk.add_argument("--force", action="store_true", help="overwrite an existing target file")

    s = sub.add_parser("serve", help="run the MCP server on stdio", parents=[common])
    s.add_argument("-s", "--scope", action="append",
                   help="default scope (repeatable: writes use the first, recall searches all)")
    s.add_argument("--goal-model", default="", help="trusted pinned model@revision for approved goal context")
    s.add_argument("--goal-host", default="", help="versioned host capabilities for goal context")
    s.add_argument("--all-profiles", action="store_true",
                   help="admin: also reach private hermes/<profile> memories (default: shared scopes only)")
    s.add_argument("--client", metavar="ID",
                   help="hold this server to the owner's grants for client ID (see `teresis clients`); "
                        "set it in that agent's MCP config, not from the agent")

    for command, operations in (("handoff", ["offer", "offer_review", "list", "resume", "accept", "submit",
                                              "verify", "approve", "reject"]),
                                ("decision", ["record", "inspect", "recheck", "list", "impact"])):
        w = sub.add_parser(command, help=f"named-client {command} receipts", parents=[common])
        w.add_argument("operation", choices=operations)
        w.add_argument("id", nargs="?", help="task or decision memory ID, or the source ID for impact")
        w.add_argument("--client", required=True, help="registered local client ID")
        w.add_argument("-s", "--scope", required=True, help="exact receipt scope")
        w.add_argument("--limit", type=int, help="maximum rows per page (1–100)")
        w.add_argument("--offset", type=int, help="number of rows to skip")
        if command == "handoff":
            w.add_argument("--state", choices=["open", "done", "all"], help="tasks to list (default open)")
            w.add_argument("--expected-sha256", help="accepted UTF-8 artifact digest")
            w.add_argument("--artifact-id", help="artifact receipt to verify or inspect")
            w.add_argument("--content", help="UTF-8 text artifact to submit")
            w.add_argument("--task-version", type=int, help="current goal task version for a returning worker")
            w.add_argument("--sha256", help="digest of the draft you reviewed")
            w.add_argument("--feedback", help="requested changes when rejecting a draft")
        else:
            w.add_argument("--state", choices=["blocked", "supported", "all"], help="current decisions to list")
            w.add_argument("--basis", type=json.loads, help="JSON array of alternative groups of source checks")
            w.add_argument("--replace-with", help="for impact, preview keeping this ID instead of withdrawing the source")
            w.add_argument("--changed-id", help="previous or replacement source receipt")
            w.add_argument("--after", type=int, help="exclusive recheck cursor")

    cl = sub.add_parser("clients", help="owner control: which agent clients may read or write which scopes",
                        parents=[common])
    cl_sub = cl.add_subparsers(dest="clients_cmd", required=True)
    cl_sub.add_parser("list", help="every registered client and its grants", parents=[common])
    cls = cl_sub.add_parser("show", help="one client's grants and what it wrote", parents=[common])
    cls.add_argument("client")
    clg = cl_sub.add_parser("grant", help="register a client (if new) and grant it a scope and its children",
                            parents=[common])
    clg.add_argument("client")
    clg.add_argument("scope")
    clg.add_argument("--write", action="store_true", help="read and write (default: read only)")
    clg.add_argument("--note", default=None, help="a label for the owner, e.g. which agent this is")
    clr = cl_sub.add_parser("revoke", help="remove one scope grant, or all with --all (the client stays registered "
                            "and gets nothing)", parents=[common])
    clr.add_argument("client")
    clr.add_argument("scope", nargs="?")
    clr.add_argument("--all", action="store_true", help="revoke every grant of this client")
    clx = cl_sub.add_parser("remove", help="forget the client; launches that name it are refused", parents=[common])
    clx.add_argument("client")

    se = sub.add_parser("sessions", help="index and search past Claude Code, Codex and Hermes sessions on this machine")
    se_sub = se.add_subparsers(dest="sessions_cmd", required=True)
    ssy = se_sub.add_parser("sync", help="index session transcripts under --home (owner only)",
                            parents=[common])
    ssy.add_argument("--home", default=None, help="home directory to scan (default ~)")
    ssy.add_argument("--only", default=None, help="comma-separated harnesses (claude-code,codex,hermes)")
    for op, help_text in (("search", "keyword search over past session messages"),
                          ("recall", "recover quoted exchanges and follow project references across agents")):
        ss = se_sub.add_parser(op, help=help_text, parents=[common])
        if op == "recall":
            ss.add_argument("query", nargs="?", help="omit to resume recent work in --project")
        else:
            ss.add_argument("query")
        ss.add_argument("--harness", choices=["claude-code", "codex", "hermes"])
        ss.add_argument("--project", help="exact working directory for recall, substring for search")
        ss.add_argument("--since", type=parse_as_of, help="messages at or after this Unix or ISO time (UTC)")
        ss.add_argument("--until", type=parse_as_of, help="messages before this Unix or ISO time (UTC)")
        ss.add_argument("--limit", type=int, default=8)
        ss.add_argument("--client", dest="project_client", metavar="ID", help="use this client's read grants")
        if op == "recall":
            ss.add_argument("--budget", type=int, default=1200, help="estimated tokens including citations")
            ss.add_argument("--cursor", help="continue the same query with the previous reply's next_cursor")
    sh = se_sub.add_parser("show", help="open messages around a session ref", parents=[common])
    sh.add_argument("ref", help="session://<harness>/<session_id>[#<seq>]")
    sh.add_argument("--before", type=int, default=3)
    sh.add_argument("--after", type=int, default=3)
    sh.add_argument("--client", dest="project_client", metavar="ID", help="use this client's read grants")
    sl = se_sub.add_parser("list", help="indexed sessions, most recently active first", parents=[common])
    sl.add_argument("--harness", choices=["claude-code", "codex", "hermes"])
    sl.add_argument("--project")
    sl.add_argument("--limit", type=int, default=10)
    sl.add_argument("--client", dest="project_client", metavar="ID", help="use this client's read grants")
    sf = se_sub.add_parser("forget", help="remove indexed sessions (owner only)", parents=[common])
    sf_group = sf.add_mutually_exclusive_group(required=True)
    sf_group.add_argument("--harness", choices=["claude-code", "codex", "hermes"])
    sf_group.add_argument("--session", metavar="ID")
    sf_group.add_argument("--all", action="store_true")

    w = sub.add_parser("http", help="run the local HTTP API", parents=[common])
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--port", type=int, default=7077)
    w.add_argument("-s", "--scope", action="append")
    w.add_argument("--all-profiles", action="store_true",
                   help="admin: also reach private hermes/<profile> memories")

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

    b = sub.add_parser("bench", help="run the retrieval benchmark", parents=[common])
    b.add_argument("--scale", type=int, default=10000, help="distractor memories for the latency test")
    sc = sub.add_parser("scrub", help="find bad auto-extracted rows (dry-run unless --apply)", parents=[common])
    sc.add_argument("--apply", action="store_true",
                    help="soft-delete flagged rows. Default is a dry-run and never runs on its own.")
    sc.add_argument("--expiry-days", type=float, default=14.0,
                    help="unreviewed auto-extracted rows older than this are flagged (default 14)")
    rv = sub.add_parser("review", help="list quarantined auto-captured candidates; promote or reject them",
                        parents=[common])
    rv.add_argument("action", nargs="?", default="list", choices=["list", "promote", "reject"])
    rv.add_argument("ids", nargs="*", help="memory ids (or unique prefixes of 6+ characters)")
    rv.add_argument("--expected-revision", help="approve or reject only the version shown by review --json")

    from . import studio_cli
    studio_cli.add_parser(sub, common)

    st = sub.add_parser("setup", help="pin supported desktop MCP launchers to this store", parents=[common])
    st.add_argument("--home", default=None, help="home directory to configure (default ~)")
    st.add_argument("--only", default=None, help="comma-separated client ids")
    st.add_argument("--hermes-profile", default=None,
                    help="also activate Teresis for this Hermes profile (e.g. default)")
    st.add_argument("--dry-run", action="store_true")

    dr = sub.add_parser("doctor", help="probe the DB and check saved launcher configuration", parents=[common])
    dr.add_argument("--home", default=None)
    dr.add_argument("--embed", action="store_true", help="also ping the configured embedder")
    dr.add_argument("--proof", action="store_true", help="report write and recall timings for the rolled-back probe")

    sy = sub.add_parser("sync", help="encrypted multi-machine sync")
    sy_sub = sy.add_subparsers(dest="sync_cmd", required=True)
    se = sy_sub.add_parser("export", parents=[common], help="write an encrypted bundle")
    se.add_argument("--out", required=True)
    se.add_argument("--scope", action="append")
    se.add_argument("--key-env", default="TERESIS_SYNC_KEY")
    si = sy_sub.add_parser("import", parents=[common], help="decrypt a bundle and merge it")
    si.add_argument("--in", dest="inp", required=True)
    si.add_argument("--key-env", default="TERESIS_SYNC_KEY")
    si.add_argument("--dry-run", action="store_true")
    sm = sy_sub.add_parser("merge", parents=[common], help="merge another plain teresis .db")
    sm.add_argument("--from", dest="src", required=True)
    sm.add_argument("--dry-run", action="store_true")
    sp = sy_sub.add_parser("push", parents=[common], help="export and copy to host:/path over ssh")
    sp.add_argument("--out", default=None)
    sp.add_argument("--to", required=True)
    sp.add_argument("--key-env", default="TERESIS_SYNC_KEY")
    spl = sy_sub.add_parser("pull", parents=[common], help="fetch host:/path over ssh and merge")
    spl.add_argument("--from", dest="src", required=True)
    spl.add_argument("--in", dest="inp", default=None)
    spl.add_argument("--key-env", default="TERESIS_SYNC_KEY")
    spl.add_argument("--dry-run", action="store_true")

    va = sub.add_parser("vault", help="Obsidian vault: one Markdown note per memory")
    va_sub = va.add_subparsers(dest="vault_cmd", required=True)
    ve = va_sub.add_parser("export", parents=[common], help="write one note per active memory into DIR")
    ve.add_argument("dir")
    ve.add_argument("-s", "--scope", help="only this scope (and its sub-scopes)")
    vi = va_sub.add_parser("import", parents=[common],
                           help="apply vault edits to the database (never writes to the vault)")
    vi.add_argument("dir")
    vi.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    vi.add_argument("-s", "--scope", help="only notes for this scope (and its sub-scopes); a note moved "
                    "outside it is a conflict")
    vi.add_argument("--accept-deletes", action="store_true",
                    help="soft-delete memories whose exported note was removed from the vault")

    lk = sub.add_parser("link", help="attach an entity to a memory", parents=[common])
    lk.add_argument("id")
    lk.add_argument("entity")
    lk.add_argument("--kind", default="concept", choices=["person", "project", "host", "tool", "concept"])
    lk.add_argument("--weight", type=float, default=1.0)
    ul = sub.add_parser("unlink", help="detach an entity from a memory", parents=[common])
    ul.add_argument("id")
    ul.add_argument("entity")
    en = sub.add_parser("entities", help="list entities, or rebuild the graph", parents=[common])
    en.add_argument("--limit", type=int, default=50)
    en.add_argument("--rebuild", action="store_true")
    li = sub.add_parser("links", help="entities attached to a memory", parents=[common])
    li.add_argument("id")
    cf = sub.add_parser("conflicts", help="list likely contradictions for cleanup", parents=[common])
    cf.add_argument("-s", "--scope")
    cf.add_argument("--limit", type=int, help="pairs to show (default 20)")
    cf.add_argument("--offset", type=int, help="kept pairs to skip")
    mode = cf.add_mutually_exclusive_group()
    mode.add_argument("--kept", action="store_true", help="list active pairs marked Keep both")
    mode.add_argument("--reopen", nargs=2, metavar=("ID_A", "ID_B"), help="allow warnings again for a kept pair")
    cf.add_argument("--token", help="review token from --kept, required with --reopen")
    dr = sub.add_parser("dream", help="propose memory cleanup and review (read-only)", parents=[common])
    dr.add_argument("-s", "--scope", help="only this exact scope")
    dr.add_argument("--days", type=int, default=dream.DEFAULT_DAYS, help="window for changed facts (default 7)")
    dr.add_argument("--limit", type=int, default=dream.DEFAULT_LIMIT, help="proposals per section (default 20)")
    return p


def _quiet_broken_pipe() -> int:
    # stdout was closed early (e.g. `teresis export | head -1`): exit quietly.
    with open(os.devnull, "wb") as devnull:
        os.dup2(devnull.fileno(), sys.stdout.fileno())
    return 0


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    if getattr(args, "project_client", None) is not None:
        if args.acting_client is not None:
            p.error("specify --client only once")
        args.acting_client = args.project_client
    if args.acting_client is not None and args.cmd not in (
            *project_cli.COMMANDS, "ask", "why", "blocks",
            "remember", "recall", "get", "timeline", "context", "update", "forget", "history", "vault", "review",
            "lesson", "sessions"):
        p.error(f"--client cannot be used with {args.cmd}; MCP launchers use serve --client ID")
    if args.cmd == "ui":
        from .studio_cli import run_native
        status = run_native(args)
        if status is not None:
            return status
    if args.cmd == "conflicts":
        if bool(args.reopen) != (args.token is not None):
            p.error("--reopen and --token must be used together")
        if args.offset is not None and not args.kept:
            p.error("--offset requires --kept")
        if args.limit is not None and args.reopen:
            p.error("--limit cannot be used with --reopen")
        if args.limit is None:
            args.limit = 20
    if args.cmd == "demo":
        try:
            from .meeting_demo import run

            run(as_json=args.json)
            return 0
        except BrokenPipeError:
            return _quiet_broken_pipe()
        except (ImportError, OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            print(f"teresis demo: {exc}", file=sys.stderr)
            return 1
    if args.cmd == "agent-migrate":
        from .agent_migrate import migrate_agent, migrate_hermes

        if args.hermes_home is not None and (args.db is not None or args.scope is not None):
            p.error("--hermes-home selects its own private database, scope and journal")
        if args.from_sqlite is not None and not (args.db and args.scope):
            p.error("--from-sqlite requires --scope and --db")
        options = dict(dry_run=args.dry_run, with_history=args.with_history, facts_only=args.facts_only)
        try:
            if args.hermes_home is not None:
                report = migrate_hermes(args.hermes_home, **options)
            else:
                report = migrate_agent(args.from_sqlite, Path(args.db), args.scope, **options)
        except (ImportError, OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            print(f"teresis agent-migrate: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report))
            return 0
        action = "Inspected" if args.dry_run else "Copied and verified"
        facts, versions = report["facts"], report["historical"]
        print(f"{action} {facts} {'fact' if facts == 1 else 'facts'} and "
              f"{versions} previous {'version' if versions == 1 else 'versions'}.")
        excluded = report["other_live_records"]
        if excluded:
            print(f"Excluded {excluded} other live {'record' if excluded == 1 else 'records'}.")
        print("Only text and keys transfer. Keep SQLite for recovery and access controls.")
        if report["requires_facts_only"]:
            print("Pass --facts-only to accept exclusions.")
        if args.hermes_home is not None:
            if report["excluded_preferences"]:
                print(f"Excluded preferences in the user scope: {report['excluded_preferences']}.")
            print("Hermes settings are unchanged.")
            if report["verified"]:
                print(f"Inspect the copy with teresis ui --db {shlex.quote(report['destination'])}")
        return 0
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
    if args.cmd == "mmap":
        try:
            status = mmap_cli.run(args)
            sys.stdout.flush()
            return status
        except BrokenPipeError:
            return _quiet_broken_pipe()
    if args.cmd == "bench":
        from .bench import main as bench_main

        return bench_main(scale=args.scale, as_json=args.json)
    if args.cmd == "hermes":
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
                except (OSError, ValueError) as exc:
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
            except (OSError, ValueError) as exc:
                print(f"Teresis Hermes setup stopped: {exc}", file=sys.stderr)
                return 1
            print(f"installed teresis provider at {dest}\nactivate: hermes config set memory.provider teresis")
            return 0
        try:
            res = import_memories(home, db_path=args.db, scope=args.scope, user_scope=args.user_scope,
                                  dry_run=args.dry_run)
        except (OSError, ValueError) as exc:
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

    if args.cmd == "setup":
        from .doctor import setup

        rows = setup(None if not args.home else Path(args.home), db=args.db,
                     only=(args.only.split(",") if args.only else None), dry_run=args.dry_run,
                     hermes_profile=args.hermes_profile)
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            for r in rows:
                print(f"{r['status']:12} {r['name']:14} {r['detail']}")
        return 1 if any(r["status"] in {"failed", "partial"} for r in rows) else 0
    if args.cmd == "doctor":
        from .doctor import run_doctor

        res = run_doctor(args.db, home=None if not args.home else Path(args.home), embed=args.embed, proof=args.proof)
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

    if args.cmd == "backup":
        return _backup(args)

    try:
        if args.cmd == "sync":
            return _sync_command(args)
        store = _open_store(args)
    except (KeyError, ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"teresis: {error_text(exc)}", file=sys.stderr)
        return 1
    try:
        if args.cmd in ("packet", "user"):
            return _packet(store, args)
        if args.cmd == "branch":
            return _branch_command(store, args)
        if args.cmd == "blocks":
            return _block_command(store, args)
        if args.cmd in ("ask", "why"):
            return _cited_read(store, args)
        if args.cmd in ("recall", "get", "timeline", "history"):
            return _read_records(store, args)
        grants = _clients.load(store, args.acting_client) if args.acting_client is not None else None
        can_read = grants.can_read if grants else None
        can_write = grants.can_write if grants else None
        scope = getattr(args, "scope", None)
        if grants and scope is not None:
            scope = _clients.clean_scope(scope)
            if not can_read(scope):
                raise PermissionError("scope is outside this client's read grants")
        if grants and args.cmd in ("remember", "forget", "vault"):
            if args.cmd == "vault" and not scope:
                raise ValueError("named client vault commands require --scope")
            writing = args.cmd != "vault" or args.vault_cmd == "import"
            if writing and scope is not None and not can_write(scope):
                raise PermissionError("scope is outside this client's write grants")
        if grants and args.cmd in ("update", "forget") and args.id:
            target = store.get(args.id)
            if target is None or not can_read(target.scope):
                raise PermissionError("memory is outside this client's scopes")
            if not can_write(target.scope):
                raise PermissionError("scope is outside this client's write grants")
        if args.cmd in project_cli.COMMANDS:
            from .project import Project

            if scope is None:
                scope = grants.scopes[0] if grants and grants.scopes else "global"
            # A CLI report describes the client's next invocation, even on a read-only connection.
            return project_cli.run(Project(store, scope, args.acting_client, read_only=False), args)
        elif args.cmd == "remember":
            lesson = {field: getattr(args, field) for field in ("trigger", "steps", "checks", "why", "dead_ends")
                      if getattr(args, field) is not None}
            accountable = {"when": args.when, "how": args.how, "source": args.lesson_source,
                           "exception": args.exception}
            if any(value is not None for value in accountable.values()):
                lesson.update({field: value for field, value in accountable.items() if value is not None})
                if "checks" in lesson:
                    lesson["check"] = lesson.pop("checks")
            meta = {"origin": "user-explicit-tool", "trust": "human"}
            if grants:
                meta = {"origin": "assistant-tool", "trust": "assistant", "client": grants.client}
            if lesson:
                meta["lesson"] = _lessons.normalize(args.kind, lesson)
            r = store.remember(
                args.content, scope=scope, kind=args.kind, key=args.key, tags=args.tag,
                importance=args.importance, pinned=args.pin, ttl_days=args.ttl_days, source=args.source,
                meta=meta,
            )
            print(json.dumps(r.to_dict()) if args.json else f"{r.status} {r.id}" +
                  (f" (replaced {', '.join(r.replaced)})" if r.replaced else ""))
        elif args.cmd == "lesson":
            if args.action == "evaluate":
                result = store.evaluate_lesson(args.id, observed=args.observed,
                                               exception_present=args.exception_present, allowed=can_read)
            else:
                result = store.revoke_lesson(args.id, expected_revision=args.expected_revision, allowed=can_write)
            if args.json:
                print(json.dumps(result))
            else:
                print(result["status"])
                for label, value in _lessons.lines(result):
                    print(f"  {label}: {value}")
                if result.get("reason"):
                    print(result["reason"])
        elif args.cmd == "context":
            inherit = not args.no_inherit
            if grants and inherit:
                scope = [s for s in scope_chain(scope) if can_read(s)]
                inherit = False
            refs = [] if args.json else None
            block = store.context(scope, query=args.query, budget_tokens=args.budget, inherit=inherit,
                                  include_background=not args.no_background, references=refs, touch=grants is None)
            print(json.dumps(_rendering.context_data(block, args.budget, refs), indent=2) if args.json else block)
        elif args.cmd == "update":
            changes = {}
            if args.importance is not None:
                changes["importance"] = args.importance
            if args.pin is not None:
                changes["pinned"] = args.pin
            cur = store.get(args.id) if args.content is not None else None
            if cur is not None and args.content.strip() != _lessons.summary(cur.content, cur.kind, cur.meta):
                changes["meta"] = {"origin": "user-explicit-tool", "trust": "human"}
                if grants:
                    changes["meta"] = {"origin": "assistant-tool", "trust": "assistant",
                                       "client": grants.client, "agent": None}
            r = store.update(args.id, args.content, **changes)
            print(json.dumps(r.to_dict()) if args.json else f"{r.status} {r.id}")
        elif args.cmd == "forget":
            removed = store.forget(args.id, scope=scope, key=args.key, hard=args.hard, allowed=can_write)
            print(removed)
            if not removed:
                return 1
        elif args.cmd == "relations":
            if args.action == "rebuild":
                res = store.rebuild_relations()
                print(json.dumps(res) if args.json else
                      f"relations rebuild: scanned {res['scanned']} live rows, inserted {res['inserted']} "
                      f"({res['relations']} total)")
            else:
                scopes = list(dict.fromkeys(s.strip("/ ") for s in (args.scope or ["hermes/default", "user"])
                                            if s.strip("/ ")))
                rows = store.relations(scopes, inherit=True)
                if args.json:
                    print(json.dumps(rows, indent=2))
                elif not rows:
                    print("(no relations)")
                else:
                    for row in rows:
                        print(f"{row['subject']} -[{row['predicate']}]-> {row['object']}"
                              f"  (evidence {row['evidence_id']} · {row['scope']})")
        elif args.cmd in ("handoff", "decision"):
            from .mcp import Server
            from .clients import clean_id

            server = Server(store, default_scope=args.scope, client=clean_id(args.client))
            if args.cmd == "handoff" and args.operation == "list":
                server.workflow_writes = True  # Show the actions the client's grants permit next.
            fields = ("operation", "scope", "id", "task_version", "expected_sha256", "artifact_id", "content",
                      "basis", "changed_id", "replace_with", "after", "state", "limit", "offset", "sha256", "feedback")
            payload = {k: getattr(args, k) for k in fields if getattr(args, k, None) is not None}
            _, result = server.call_tool("memory_" + args.cmd, payload)
            print(json.dumps(result, indent=None if args.json else 2, ensure_ascii=False))
            if args.operation == "verify" and result["status"] == "failed":
                return 1
        elif args.cmd == "clients":
            c = args.clients_cmd
            if c == "list":
                out = _clients.list_clients(store)
                text = "\n".join(_clients.fmt(i) for i in out) or "No clients registered."
            elif c == "show":
                out = _clients.show(store, args.client)
                text = _clients.fmt(out)
            elif c == "grant":
                out = _clients.grant(store, args.client, args.scope, write=args.write, note=args.note)
                text = _clients.fmt(out)
            elif c == "revoke":
                if bool(args.scope) == bool(args.all):
                    raise ValueError("revoke needs a scope, or --all")
                n = _clients.revoke(store, args.client, None if args.all else args.scope)
                out = {"client": args.client, "revoked": n}
                text = f"revoked {n} grant{'s' if n != 1 else ''} from {args.client}"
            else:
                out = {"client": args.client, "removed": _clients.remove(store, args.client)}
                text = f"removed {args.client}" if out["removed"] else f"no client {args.client}"
            print(json.dumps(out, indent=2) if getattr(args, "json", False) else text)
        elif args.cmd == "sessions":
            return _sessions_command(store, args, can_read)
        elif args.cmd == "stats":
            print(json.dumps(store.stats(), indent=2))
        elif args.cmd == "maintain":
            print(json.dumps(store.maintain(vacuum=args.vacuum)))
        elif args.cmd == "embed":
            print(f"embedded {store.embed_missing()} memories")
        elif args.cmd == "review":
            from . import review as _review

            if args.expected_revision is not None and (args.action == "list" or len(args.ids) != 1):
                raise ValueError("--expected-revision requires a single proposal to promote or reject")
            items = _review.queue(store, allowed=can_read)
            if args.action == "list":
                if args.json:
                    print(json.dumps(items, indent=2))
                elif not items:
                    print("review: nothing waiting")
                else:
                    print(f"review: {len(items)} waiting (not injected until promoted)")
                    for it in items:
                        legacy = " legacy-unreviewed" if it["legacy"] else ""
                        print(f"{it['id']}  [{it['intended_kind']} · {it['scope']} · origin={it['origin']} "
                              f"trust={it['trust']} src={it['source']} age={it['age_days']}d "
                              f"seen={it['sessions']}s/{it['days']}d{legacy}]\n    {it['content']}")
                        if "days_to_expire" in it:
                            print(f"    Expires in {it['days_to_expire']}d")
                        for label, value in it.get("lesson_fields", ()):
                            print(f"    {label}: {value}")
                    print("promote: teresis review promote <id>…   reject: teresis review reject <id>…")
            else:
                known = {it["id"]: it["revision"] for it in items}
                apply_review = _review.promote if args.action == "promote" else _review.reject
                done, missing = [], []
                for raw in args.ids:
                    hits = [i for i in known if i == raw or (len(raw) >= 6 and i.startswith(raw))]
                    if len(hits) != 1:
                        missing.append(raw)
                        continue
                    expected = known[hits[0]] if args.expected_revision is None else args.expected_revision
                    apply_review(store, hits[0], allowed=can_write, expected_revision=expected)
                    done.append(hits[0])
                payload = {"action": args.action, "done": done, "not_found": missing}
                print(json.dumps(payload) if args.json else
                      f"review {args.action}: {len(done)} done" + (f", not found/ambiguous: {', '.join(missing)}" if missing else ""))
                if missing or (args.ids == [] and args.action != "list"):
                    return 1
        elif args.cmd == "scrub":
            from . import provenance as _prov
            from .extract import extraction_problem
            from .store import DAY

            flagged = []
            now = store.clock()
            for rec in store.export():
                if rec.get("deleted_at") is not None or rec.get("superseded_by") is not None:
                    continue
                kind, meta, source = rec.get("kind") or "", rec.get("meta") or {}, rec.get("source") or ""
                reviewed = meta.get("promoted_by") in {"review", "ui-review"}
                reason = None if reviewed else extraction_problem(rec.get("content") or "", kind=kind, source=source)
                if not reason and kind != "episode" and not reviewed:
                    origin = _prov.effective_origin(meta, source, kind)
                    expired = rec.get("expires_at") is not None and rec["expires_at"] <= now
                    age = now - (rec.get("created_at") or now)
                    if source == "hermes:pre-compress":
                        reason = "pre-compress-source"
                    elif origin == _prov.AUTO_CANDIDATE and not _prov.is_promoted(meta):
                        if kind == _prov.CANDIDATE_KIND and expired:
                            reason = "expired-candidate"
                        elif kind != _prov.CANDIDATE_KIND and age > args.expiry_days * DAY:
                            reason = "stale-unreviewed-auto"
                    elif origin == _prov.SYSTEM_TURN:
                        reason = "system-turn-row"
                if reason:
                    flagged.append({"id": rec["id"], "kind": kind, "source": rec.get("source"),
                                    "reason": reason, "content": rec.get("content")})
            removed = 0
            if args.apply:
                for row in flagged:
                    removed += store.forget(row["id"]) or 0
            payload = {"dry_run": not args.apply, "flagged": len(flagged), "removed": removed, "rows": flagged}
            if args.json:
                print(json.dumps(payload, indent=2))
            else:
                mode = "applied" if args.apply else "dry-run"
                tail = f", soft-deleted {removed}" if args.apply else ", pass --apply to soft-delete"
                print(f"scrub ({mode}): {len(flagged)} bad extracted rows{tail}")
                if not args.apply:
                    for row in flagged:
                        print(f"{row['id']}  [{row['reason']}] {row['content'][:160]}")
        elif args.cmd == "export":
            from . import sync as _sync

            excluded = 0
            with store._snapshot():
                for rec in store.export(portable=True):
                    if rec.get("deleted_at") is not None and not args.include_deleted:
                        excluded += 1
                        continue
                    sys.stdout.write(json.dumps(rec) + "\n")
                for t in _sync.tombstone_records(store):
                    sys.stdout.write(json.dumps(t) + "\n")
            if excluded:
                print(f"note: {excluded} soft-deleted memor{'y' if excluded == 1 else 'ies'} not exported "
                      "(they cannot be restored from this file); pass --include-deleted to keep them",
                      file=sys.stderr)
        elif args.cmd == "import":
            print(f"imported {store.import_(json.loads(line) for line in sys.stdin if line.strip())}")
        elif args.cmd == "ui":
            from .ui import serve

            serve(store, host=args.host, port=args.port, open_browser=not args.no_browser, demo=args.demo)
        elif args.cmd == "vault":
            from . import vault as _vault

            if args.vault_cmd == "export":
                rep_ = _vault.export(store, args.dir, scope=scope, allowed=can_read)
                if args.json:
                    print(json.dumps(rep_, indent=2))
                else:
                    print(f"vault export → {rep_['vault']}: wrote {len(rep_['written'])}, "
                          f"unchanged {rep_['unchanged']}, skipped {len(rep_['skipped'])}")
                    for sk in rep_["skipped"]:
                        print(f"  skipped {sk.get('path') or sk.get('id')}: {sk['reason']}")
                    for rm in rep_["removed"]:
                        print(f"  removed {rm} (its memory was forgotten)")
                    for ke in rep_["kept_edited"]:
                        print(f"  kept {ke['path']}: {ke['reason']}")
            else:
                res = _vault.import_(store, args.dir, dry_run=args.dry_run, accept_deletes=args.accept_deletes,
                                     scope=scope, client=grants)
                if args.json:
                    print(json.dumps(res, indent=2))
                else:
                    mode = "dry-run" if args.dry_run else ("applied" if res["applied"] else "not applied")
                    print(f"vault import ({mode}): {len(res['creates'])} new, {len(res['updates'])} edited, "
                          f"{len(res['deletes'])} removed from the vault"
                          + ("" if args.accept_deletes else " (kept; pass --accept-deletes)")
                          + f", {len(res['conflicts'])} conflicts, {res['unchanged']} unchanged")
                    for c in res["conflicts"]:
                        print(f"  conflict {c.get('path') or '<unknown>'} ({c.get('id') or '<unknown>'}): {c['reason']}")
                    for b in res["blocked_forgotten"]:
                        print(f"  blocked {b['path']} ({b['id']}): {b['reason']}")
                    for sk in res.get("skipped", ()):
                        print(f"  skipped {sk.get('path') or sk.get('id')}: {sk['reason']}")
                if res["conflicts"]:
                    return 2
        elif args.cmd == "link":
            print(store.link(args.id, args.entity, kind=args.kind, weight=args.weight))
        elif args.cmd == "unlink":
            print(store.unlink(args.id, args.entity))
        elif args.cmd == "entities":
            rebuilt = store.reindex_entities() if args.rebuild else None
            ents = store.top_entities(limit=args.limit)
            if args.json:
                print(json.dumps({"rebuild": rebuilt, "entities": ents} if args.rebuild else ents,
                                 indent=2))
            else:
                if rebuilt is not None:
                    print(f"entities rebuild: {rebuilt['entities']} entities from "
                          f"{rebuilt['memories']} memories")
                for e in ents:
                    mark = " explicit" if e["explicit"] else ""
                    print(f"{e['memories']:4}  {e['name']}  [{e['kind']}{mark}]")
        elif args.cmd == "dream":
            report = dream.digest(store, scope=args.scope or None, days=args.days, limit=args.limit, owner=True)
            print(json.dumps(report, indent=2) if args.json else dream.format_text(report))
        elif args.cmd == "conflicts":
            _conflicts(store, args)
        elif args.cmd == "links":
            for e in store.entities_for(args.id):
                mark = " explicit" if e["explicit"] else ""
                print(f"{e['weight']:.2f}  {e['name']}  [{e['kind']}{mark}]")
        elif args.cmd == "serve":
            from .mcp import Server

            scopes = args.scope
            if args.client:
                g = _clients.load(store, args.client)  # an unregistered client is refused before serving
                scopes = scopes or g.scopes or ["global"]
            server = Server(store, default_scope=scopes or ["global"], allow_private=args.all_profiles,
                            client=args.client)
            server.goal_model, server.goal_host = args.goal_model, args.goal_host
            server.serve()
        elif args.cmd == "http":
            from .http import serve

            serve(store, host=args.host, port=args.port, default_scope=args.scope or ["global"],
                  allow_private=args.all_profiles)
    except BrokenPipeError:
        return _quiet_broken_pipe()
    except (KeyError, ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"teresis: {error_text(exc)}", file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0
