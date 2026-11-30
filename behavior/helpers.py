"""Shared scaffolding for the Teresis behavioral scenario suite.

Everything here drives public surfaces only: MemoryStore, the MCP Server (call_tool and
JSON-RPC handle), and the `python -m teresis` CLI in a subprocess. Every test gets its own
temporary directory (under $TMPDIR) and its own database.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from teresis.mcp import Server
from teresis.store import MemoryStore


def clean_env(**extra: str) -> dict[str, str]:
    """The current environment without any TERESIS_* settings (offline, no embedder)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("TERESIS_")}
    env.update(extra)
    return env


def origin_of(d: dict[str, Any]) -> str | None:
    """Origin of a memory dict: the top-level field, falling back to meta.origin."""
    return d.get("origin") or (d.get("meta") or {}).get("origin")


def today_strings(ts: float | None = None) -> set[str]:
    """ISO dates (UTC and local) for ``ts`` or now, so date checks do not depend on the TZ."""
    import time

    ts = time.time() if ts is None else ts
    return {
        _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).date().isoformat(),
        _dt.datetime.fromtimestamp(ts).date().isoformat(),
    }


def parse_note(path: Path) -> tuple[dict[str, str], str]:
    """Split a Markdown note into (frontmatter dict, body). Missing frontmatter -> ({}, text)."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        end = text.find("\n---", 4)
        if end < 0 or text[end + 4:].strip():
            return {}, text
    head, body = text[4:end], text[end + 5:]
    fm: dict[str, str] = {}
    for line in head.splitlines():
        m = re.match(r"^([A-Za-z0-9_]+):\s*(.*)$", line)
        if m:
            val = m.group(2).strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            fm[m.group(1)] = val
    return fm, body


def snapshot_tree(root: Path) -> dict[str, tuple[bytes, int]]:
    """{relative path: (bytes, mtime_ns)} for every file under ``root``."""
    out: dict[str, tuple[bytes, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = (p.read_bytes(), p.stat().st_mtime_ns)
    return out


def md_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.md") if p.is_file())


class ScenarioCase(unittest.TestCase):
    """Base class: a private temp dir and DB per test, plus MCP and CLI helpers."""

    maxDiff = None

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="teresis-behavior-")
        self.addCleanup(self._tmpdir.cleanup)
        self.tmp = Path(self._tmpdir.name)
        self.db = str(self.tmp / "memory.db")

    # ------------------------------------------------------------------ store / server
    def open_store(self, db: str | None = None) -> MemoryStore:
        s = MemoryStore(db or self.db, embedder=None, reranker=None)
        self.addCleanup(s.close)
        return s

    def server(self, db: str | None = None, scope: str | list[str] = "global",
               client: str | None = None) -> Server:
        srv = Server(self.open_store(db), default_scope=scope)
        if client:
            self.initialize(srv, client)
        return srv

    @staticmethod
    def initialize(srv: Server, client: str) -> dict[str, Any]:
        resp = srv.handle({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": client, "version": "1.0.0"}},
        })
        srv.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return resp

    @staticmethod
    def call(srv: Server, name: str, args: dict[str, Any]) -> tuple[str, Any]:
        """Direct call_tool; raises on refusal."""
        return srv.call_tool(name, args)

    @staticmethod
    def rpc_call(srv: Server, name: str, args: dict[str, Any], mid: int = 7) -> dict[str, Any]:
        """A tools/call over JSON-RPC. Returns {"error": bool, "text": str, "data": Any}."""
        resp = srv.handle({"jsonrpc": "2.0", "id": mid, "method": "tools/call",
                           "params": {"name": name, "arguments": args}})
        if "error" in resp:
            return {"error": True, "text": resp["error"].get("message", ""), "data": None}
        res = resp["result"]
        text = "\n".join(c.get("text", "") for c in res.get("content") or [])
        return {"error": bool(res.get("isError")), "text": text, "data": res.get("structuredContent")}

    def remember(self, srv: Server, content: str, **args: Any) -> str:
        _, data = self.call(srv, "memory_remember", {"content": content, **args})
        return data["id"]

    def recall(self, srv: Server, query: str, **args: Any) -> tuple[str, list[dict[str, Any]]]:
        text, data = self.call(srv, "memory_recall", {"query": query, **args})
        return text, data["memories"]

    def active_contents(self, db: str | None = None) -> list[str]:
        """Contents of every active (not superseded, not deleted) memory, via the store export."""
        s = MemoryStore(db or self.db, embedder=None, reranker=None)
        try:
            return [r["content"] for r in s.export() if not r.get("superseded_by") and not r.get("deleted_at")]
        finally:
            s.close()

    # ------------------------------------------------------------------ CLI
    def cli(self, *args: str, db: str | None = None, input: str | None = None,
            env: dict[str, str] | None = None, timeout: float = 30) -> subprocess.CompletedProcess:
        cmd = [sys.executable, "-m", "teresis", "--db", db or self.db, *args]
        return subprocess.run(cmd, input=input, capture_output=True, text=True,
                              env=env or clean_env(), timeout=timeout, cwd=str(self.tmp))

    def cli_ok(self, *args: str, **kw: Any) -> subprocess.CompletedProcess:
        res = self.cli(*args, **kw)
        self.assertEqual(res.returncode, 0, f"teresis {' '.join(args)} failed:\n{res.stdout}\n{res.stderr}")
        return res

    def cli_json(self, *args: str, ok: bool = True, **kw: Any) -> tuple[subprocess.CompletedProcess, Any]:
        res = self.cli_ok(*args, **kw) if ok else self.cli(*args, **kw)
        try:
            data = json.loads(res.stdout)
        except json.JSONDecodeError:
            self.fail(f"teresis {' '.join(args)} did not print JSON (exit {res.returncode}):\n"
                      f"{res.stdout}\n{res.stderr}")
        return res, data

    # ------------------------------------------------------------------ disk
    def db_bytes(self, db: str | None = None) -> bytes:
        """Raw bytes of the DB file plus its -wal and -shm siblings, when present."""
        base = Path(db or self.db)
        out = b""
        for p in (base, Path(str(base) + "-wal"), Path(str(base) + "-shm")):
            if p.exists():
                out += p.read_bytes()
        return out
