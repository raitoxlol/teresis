"""MCP stdio transport shared by the SQLite and standalone native servers."""

from __future__ import annotations

import json
import sys
from typing import Any, Callable, TextIO

from . import __version__
from . import text as _text

SUPPORTED = ("2025-06-18", "2025-03-26", "2024-11-05")


class UnknownTool(KeyError):
    """tools/call named a tool this server does not have: a protocol error, not a tool failure."""


MAX_AGENT_CHARS = 64


def clean_agent(value: Any) -> str | None:
    """An agent name fit to store: one short line of printable text, or None."""
    text = " ".join(str(value or "").split())[:MAX_AGENT_CHARS]
    return text or None


_DROP = object()  # a malformed message with no reply owed (a bad notification)


def invalid_request(msg: Any) -> dict[str, Any] | object | None:
    """Validate one JSON-RPC message before dispatch.

    Returns ``None`` when it is well-formed, ``_DROP`` when it is malformed but no reply is owed
    (a notification, i.e. no ``id``), otherwise the ``-32600`` response to send. MCP has no
    batching: a non-object payload — including a JSON array — is an invalid request."""
    rid = msg.get("id") if isinstance(msg, dict) else None
    bad = not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str)
    if not bad:
        return None
    if rid is None and isinstance(msg, dict):
        return _DROP
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32600, "message": "invalid request"}}


class StdioServer:
    def handle(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if mid is None:  # notification
            return None
        try:
            if method == "initialize":
                info = params.get("clientInfo")
                if isinstance(info, dict):
                    self.client_name = clean_agent(info.get("name"))
                want = params.get("protocolVersion")
                result = {
                    "protocolVersion": want if want in SUPPORTED else SUPPORTED[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "teresis", "version": __version__},
                    "instructions": self.instructions,
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tool_schemas()}
            elif method == "tools/call":
                tool_name = params.get("name")
                if not tool_name:
                    return {"jsonrpc": "2.0", "id": mid,
                            "error": {"code": -32602, "message": "tools/call needs a tool name"}}
                args = params.get("arguments") or {}
                try:
                    text, data = self.call_tool(tool_name, args)
                    result = {"content": [{"type": "text", "text": text}], "structuredContent": data,
                              "isError": False}
                except UnknownTool:
                    return {"jsonrpc": "2.0", "id": mid,
                            "error": {"code": -32602, "message": f"unknown tool: {tool_name}"}}
                except PermissionError as exc:
                    result = {"content": [{"type": "text", "text": f"error: {_text.error_text(exc)}"}],
                              "isError": True}
                except (KeyError, ValueError, TypeError) as exc:
                    msg = _text.error_text(exc)
                    if (isinstance(exc, KeyError) and not isinstance(exc, UnknownTool)
                            and isinstance(exc.args[0] if exc.args else None, str)
                            and exc.args[0] in self.arg_names.get(tool_name, ())
                            and exc.args[0] not in args):
                        msg = f"missing required argument: {exc.args[0]}"
                    result = {"content": [{"type": "text", "text": f"error: {msg}"}], "isError": True}
            elif method in ("resources/list", "prompts/list"):
                result = {method.split("/")[0]: []}
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32603, "message": _text.error_text(exc)}}

    def serve(self, inp: TextIO = sys.stdin, out: TextIO = sys.stdout, log: Callable[[str], None] | None = None) -> None:
        for line in inp:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            else:
                bad = invalid_request(msg)
                if bad is _DROP:
                    continue
                resp = bad if bad is not None else self.handle(msg)
            if resp is not None:
                try:
                    out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                except UnicodeEncodeError:  # a caller supplied a non-UTF-8 stream
                    out.write(json.dumps(resp) + "\n")
                out.flush()
