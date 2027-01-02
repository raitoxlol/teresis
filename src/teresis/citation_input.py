"""Extract version references from local handovers, never their instructions or memory text."""

import json
import re
from urllib.parse import unquote

from .rendering import INJECT_LEAD

MAX_CHARS = 256 * 1024
_INVALID = "expected a Teresis handover, cited answer or JSON reference list with IDs and revisions"
_HEADER = re.compile(r"# Project (?:changes|handover) · `([^`]+)`")
# A brief's nested Outdated line is historical context, never a current claim.
_PREVIEW = re.compile(r"^- (?:Pinned|Recent|Added|Edited|Revised|Open|Current|Decision|Reported done) · ")
_FOOT = re.compile(r" · ID( \(encoded\))? `([^`]{1,1536})` · revision `([a-f0-9]{16})`$")
_ANSWER = re.compile(r"^- \[((?:[^\\\]]|\\[\\\]])+)\] .* \(id ([\w./:@-]{1,128})\) · revision ([a-f0-9]{16})$")


def _rows(rows, scope=None):
    if not isinstance(rows, list):
        raise ValueError(_INVALID)
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(_INVALID)
        ref = {"id": row.get("id"), "revision": row.get("revision")}
        if "scope" in row or scope is not None:
            ref["scope"] = row.get("scope", scope)
        yield ref


def _json(text):
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise ValueError(_INVALID) from None
    if isinstance(data, list):
        yield from _rows(data)
    elif isinstance(data, dict):
        if "references" in data:
            yield from _rows(data["references"])
        elif "highlights" in data:
            if "changes" in data:
                yield from _changes(data["changes"])
            yield from _rows(data["highlights"], data.get("scope"))
        else:
            yield from _changes(data)


def _changes(data):
    if not isinstance(data, dict) or not isinstance(data.get("checkpoint", {}), dict):
        raise ValueError(_INVALID)
    yield from _rows(data.get("items"), data.get("checkpoint", {}).get("scope"))


def _lines(text):
    header, *lines = text.splitlines()
    if project := _HEADER.fullmatch(header):
        for line in lines:
            if _PREVIEW.match(line):
                if not (ref := _FOOT.search(line)):
                    raise ValueError(_INVALID)
                mid = unquote(ref[2], errors="strict") if ref[1] else ref[2]
                yield {"scope": project[1], "id": mid, "revision": ref[3]}
    elif header == INJECT_LEAD:
        for line in lines:
            if line.strip().startswith("- "):
                if not (ref := _ANSWER.fullmatch(line.strip())):
                    raise ValueError(_INVALID)
                scope = re.sub(r"\\([\\\]])", r"\1", ref[1])
                yield {"scope": scope, "id": ref[2], "revision": ref[3]}


def parse(document: str) -> list[dict]:
    """Accept the selected page only. The project validates IDs, revisions and scope."""
    if not isinstance(document, str) or not document.strip():
        raise ValueError(_INVALID)
    if len(document) > MAX_CHARS:
        raise ValueError(f"report too large. Use at most {MAX_CHARS} characters")
    text = document.strip()
    refs = list(_json(text) if text.startswith(("[", "{")) else _lines(text))
    if not refs:
        raise ValueError(_INVALID)
    return refs
