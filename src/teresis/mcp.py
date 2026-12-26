"""Model Context Protocol server over stdio (newline-delimited JSON-RPC 2.0). No dependencies."""

from __future__ import annotations

import json
import math
import sys
from itertools import tee
from pathlib import Path
from typing import Any, Callable, TextIO

from . import __version__
from . import clients as _clients
from . import decisions, dream
from . import lessons as _lessons
from . import rendering as _rendering
from . import temporal as _temporal
from . import text as _text
from . import threats as _threats
from .branches import RecallProbe
from .evidence import PREFETCH_WEAK
from .store import Memory, MemoryStore, RevisionConflict

SUPPORTED = ("2025-06-18", "2025-03-26", "2024-11-05")

# Stems of words too generic to identify one memory in forget-by-query. Query terms are compared after
# stemming, so "places" or "remotely" cannot slip past a list that holds the base forms.
_WEAK_STEMS = frozenset(_text._stem(w) for w in PREFETCH_WEAK) | frozenset(_text._stem(w) for w in (
    "place", "places", "remote", "remotely", "archive", "item", "thing", "stuff", "note", "notes",
    "entry", "entries", "value", "values", "setting", "settings", "detail", "details", "info",
    "information", "weekly", "daily", "monthly", "nightly", "general", "common", "standard", "default",
    "normal", "usual", "regular", "current", "recent", "previous", "earlier", "later", "other",
    "another", "extra", "local", "global"))

INSTRUCTIONS = """teresis is persistent long-term memory shared across sessions and agents.
- Return to a project with memory_resume. Use memory_context for a prompt about a task.
- Use memory_ask for dated, cited evidence. If it reports a conflict, check the sources before deciding.
- Opt into memory_recall_evidence for related candidate evidence in one exact scope. Hand off only
  scope, ID and revision, and use memory_check_citations before relying on the handoff.
- Use memory_check_citations to see if saved IDs and revisions are still current in one scope.
- To pick up work from a different agent, use memory_sessions with op=recall and the exact project directory.
- Use memory_recall for a wider search, including older versions with as_of.
- Save durable facts, user preferences, decisions, and lessons with memory_remember. One fact per call.
- For facts that change over time, pass a stable `key` (e.g. "user.editor", "project.db"): the new value
  supersedes the old one and history is kept.
- Scopes are paths: "global", "user", "project/<name>", "project/<name>/agent-x". Recall in a scope also
  sees its parents. Never store secrets or credentials.
- When asked why you know or said something, call memory_why with the memory id and cite it."""

_EXPECTED = {"type": "string", "description": "The `revision` you last read (from recall or history). "
             "If the memory changed since, the call is refused and nothing changes."}
_SCOPE = {"type": "string", "description": "Scope path, e.g. 'global', 'user', 'project/acme'."}
_PROJECT_SCOPE = {"type": "string", "description": "One exact scope. Defaults to the first configured scope."}

_BRANCH_READS = ("list", "diff", "recall")
_BRANCH_ARGS = {
    "list": {"offset"},
    "fork": {"name", "parent"},
    "remember": {"name", "content", "key", "kind", "tags", "importance", "pinned", "ttl_days", "replaces"},
    "recall": {"name", "query", "k"},
    "diff": {"name", "offset"},
    "merge": {"name", "probes"},
    "rollback": {"merge_id"},
    "delete": {"name"},
}
BRANCH_TOOL = {
    "name": "memory_branch",
    "description": "Fork, list, diff, remember, recall, merge, rollback, or delete a task branch in one exact scope. "
                   "Use branch remember/recall instead of the main memory tools for isolated work. "
                   "Merge targets the fork parent and accepts optional held-out recall probes.",
    "inputSchema": {"type": "object", "required": ["op"], "additionalProperties": False, "properties": {
        "op": {"type": "string", "enum": list(_BRANCH_ARGS)}, "scope": _PROJECT_SCOPE,
        "name": {"type": "string"}, "parent": {"type": "string"}, "merge_id": {"type": "string"},
        "content": {"type": "string"}, "kind": {"type": "string"}, "key": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "importance": {"type": "number", "minimum": 0, "maximum": 1},
        "pinned": {"type": "boolean"}, "ttl_days": {"type": "number"}, "replaces": {"type": "string"},
        "query": {"type": "string"}, "k": {"type": "integer", "minimum": 1, "maximum": 100},
        "offset": {"type": "integer", "minimum": 0},
        "probes": {"type": "array", "maxItems": 50, "items": {
            "type": "object", "required": ["query", "expected_id"], "additionalProperties": False,
            "properties": {"query": {"type": "string"}, "expected_id": {"type": "string"},
                           "k": {"type": "integer", "minimum": 1, "maximum": 100}}}},
    }},
}

# Numeric tool arguments are clamped into these ranges the way the HTTP/UI layer clamps its list
# limits: a negative count is meaningless and an oversized one is a reply the model cannot use.
MAX_K = 100               # memory_recall results; the same cap the UI search uses
MAX_LIMIT = 100           # memory_conflicts pairs, each carrying two full memories
MAX_BUDGET_TOKENS = 4000  # generous headroom over the 1200 memory_context default, and within the
                          # MAX_TOOL_OUTPUT_CHARS (~5000-token) envelope tool replies are sized for

TOOLS: list[dict[str, Any]] = [
    {
        "name": "memory_resume",
        "description": "Return to one exact scope. See current pins and recent facts. Named clients also see "
                       "live blockers, task actions, checks and optionally changes since their own named checkpoint. "
                       "Check and repair describe work to do on the draft before submission or review.",
        "inputSchema": {"type": "object", "properties": {
            "scope": _PROJECT_SCOPE, "since": {"type": "string", "description": "Private checkpoint name."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 8, "description": "Items per section."}},
            "additionalProperties": False},
    },
    {
        "name": "memory_recall_evidence",
        "description": "Opt-in, model-free recall of related candidate records in one exact scope "
                       "(no inheritance). Returns the join operator, witness IDs and cited items. "
                       "Text may be truncated or omitted to preserve citations in large replies. "
                       "Candidates are not verified facts. Pass only scope, id and revision to another "
                       "agent, and use memory_check_citations before acting on the evidence.",
        "inputSchema": {"type": "object", "required": ["query"], "additionalProperties": False, "properties": {
            "scope": _PROJECT_SCOPE,
            "query": {"type": "string", "minLength": 1},
            "k": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5},
        }},
    },
    {
        "name": "memory_check_citations",
        "description": "Check saved references against one exact scope. Returns current, edited, replaced "
                       "or unavailable per position. Checks versions only. Review claims separately.",
        "inputSchema": {"type": "object", "properties": {
            "scope": _PROJECT_SCOPE,
            "references": {"type": "array", "minItems": 1, "maxItems": 50, "items": {
                "type": "object", "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 128},
                    "revision": {"type": "string", "pattern": "^[0-9a-f]{16}$"},
                    "scope": {"type": "string", "description": "Original scope. Defaults to the selected scope."}},
                "required": ["id", "revision"]}}},
            "required": ["references"], "additionalProperties": False},
    },
    {
        "name": "memory_lesson",
        "description": "Evaluate an accountable lesson using an observed condition and exception check, "
                       "or revoke a lesson. Steps are returned only with apply.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "action": {"type": "string", "enum": ["evaluate", "revoke"], "default": "evaluate"},
                "observed": {"type": "string", "description": "Confirmed condition to match against When."},
                "exception_present": {"type": "boolean", "description": "False confirms the stated exception is absent."},
                "expected_revision": {"type": "string", "description": "Optional revision to check when revoking."},
            },
            "required": ["id"],
        },
    },
    {
        "name": "memory_remember",
        "description": "Save one durable memory (fact, preference, decision, lesson, procedure). "
        "Exact and near duplicates are merged automatically; a `key` makes it an updatable slot.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "A single self-contained statement."},
                "scope": _SCOPE,
                "kind": {"type": "string", "description": "fact | preference | decision | event | procedure | lesson",
                         "default": "fact"},
                "lesson": _lessons.SCHEMA,
                "key": {"type": "string", "description": "Stable slot id; a new value supersedes the old one."},
                "tags": {"type": "array", "items": {"type": "string"}},
                "importance": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
                "pinned": {"type": "boolean", "description": "Give this memory first priority in memory_context."},
                "ttl_days": {"type": "number", "description": "Expire after N days (for temporary facts)."},
                "source": {"type": "string", "description": "Who/what produced this memory."},
                "agent": {"type": "string", "description": "Name of the agent saving this (e.g. 'codex'). "
                          "Defaults to the MCP client's name."},
            },
            "required": ["content"],
            "if": {"required": ["lesson"]},
            "then": {"required": ["kind"], "properties": {"kind": {"const": "lesson"}}},
        },
    },
    {
        "name": "memory_ask",
        "description": "Find complete current records by keyword and cite their IDs. No generation or remote "
                       "services. Check status before answering: found, needs_review, no_match or over_budget.",
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "maxLength": 4000},
            "scope": _SCOPE,
            "inherit": {"type": "boolean", "default": True, "description": "Include authorized parent scopes."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            "budget_tokens": {"type": "integer", "minimum": 1, "maximum": MAX_BUDGET_TOKENS, "default": 800,
                              "description": "Estimated token limit on the cited answer."}},
            "required": ["query"], "additionalProperties": False},
    },
    {
        "name": "memory_recall",
        "description": "Search memories by relevance (keyword + fuzzy + semantic when configured), "
        "weighted by recency and importance. Pass `as_of` for a time-travel query: what was "
        "believed at that moment, including versions superseded since. Check needs_recheck before relying on "
        "a decision. With a saved-time range "
        "and an empty query, results are newest first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "scope": _SCOPE,
                "inherit": {"type": "boolean", "default": True, "description": "Include parent scopes."},
                "kinds": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
                "k": {"type": "integer", "default": 8, "minimum": 1, "maximum": MAX_K},
                "budget_tokens": {"type": "integer", "minimum": 1, "maximum": MAX_BUDGET_TOKENS,
                                  "description": "Fit whole results within this many estimated tokens. "
                                  "Index mode counts the previews, excluding the cost footer."},
                "as_of": {"type": ["number", "string"],
                          "description": "Time-travel query: the answer as it was at this moment, including "
                          "versions superseded since. A unix timestamp or an ISO 8601 date/datetime "
                          "('2026-03-01' or '2026-03-01T12:30:00Z'; a naive time is UTC)."},
                "since": {"type": ["number", "string"],
                          "description": "Saved at or after this Unix or ISO 8601 time (UTC by default)."},
                "until": {"type": ["number", "string"],
                          "description": "Saved before this Unix or ISO 8601 time (UTC by default)."},
                "detail": {"type": "string", "enum": ["full", "index"], "default": "full",
                           "description": "'index': one short line per hit with its id and the token "
                           "count of its full text; then fetch the ones you need with memory_get."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_get",
        "description": "Fetch memories by id or memory://scope/key URI, up to 4000 characters each. "
        "If a group is too large, fetch remaining_ids in the next call.",
        "inputSchema": {
            "type": "object",
            "properties": {"ids": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                                   "maxItems": MAX_K}},
            "required": ["ids"],
        },
    },
    {
        "name": "memory_timeline",
        "description": "Show memories saved right before and after an anchor memory id or memory:// URI in the same scope.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Anchor memory id or memory://scope/key URI."},
                "before": {"type": "integer", "default": 3, "minimum": 0, "maximum": 20},
                "after": {"type": "integer", "default": 3, "minimum": 0, "maximum": 20},
            },
            "required": ["id"],
        },
    },
    {
        "name": "memory_blocks",
        "description": "Read or edit named pinned notes. Get the current revision before editing, or use expect_new to reserve a name. Delete purges earlier versions in that scope too.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "get", "set", "append", "delete"], "default": "list"},
                "name": {"type": "string", "description": "Block name such as 'user', 'project', or 'rules'."},
                "scope": _SCOPE,
                "content": {"type": "string", "description": "Block text for set/append."},
                "max_chars": {"type": "integer", "minimum": 64, "maximum": 4000,
                              "description": "Default 1200 for new blocks. Omit to keep the current limit."},
                "expected_revision": _EXPECTED,
                "expect_new": {"type": "boolean", "description": "Refuse to replace an existing block."},
                "inherit": {"type": "boolean", "description": "Include readable parent scopes when listing."},
                "agent": {"type": "string", "description": "Name of the agent making the change."},
            },
        },
    },
    {
        "name": "memory_graph",
        "description": "Inspect entities and typed relations extracted from active memories in scope.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": _SCOPE,
                "query": {"type": "string", "description": "Optional filter term for entities and relations."},
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": MAX_LIMIT},
            },
        },
    },
    {
        "name": "memory_context",
        "description": "A compact prompt block of pinned, important and (optionally) task-relevant memories.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": _SCOPE,
                "query": {"type": "string", "description": "Current task, to bias toward relevant memories."},
                "inherit": {"type": "boolean", "default": True, "description": "Include parent scopes."},
                "include_background": {"type": "boolean", "default": True,
                                       "description": "Set false for pins and task matches only."},
                "include_references": {"type": "boolean", "default": False,
                                       "description": "Report prompt token use and the id, revision, scope and section of each included record."},
                "budget_tokens": {"type": "integer", "default": 1200, "minimum": 1, "maximum": MAX_BUDGET_TOKENS},
            },
        },
    },
    {
        "name": "memory_update",
        "description": "Revise a memory by id. Changing content creates a new version; history is kept.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "content": {"type": "string"},
                "importance": {"type": "number", "minimum": 0, "maximum": 1},
                "pinned": {"type": "boolean"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "expected_revision": _EXPECTED,
                "agent": {"type": "string", "description": "Name of the agent making the change."},
            },
            "required": ["id"],
        },
    },
    {
        "name": "memory_forget",
        "description": "Delete a memory by id, a keyed slot by scope+key, or by description (query). This is a real delete: the "
        "text, its older versions and its search entries are removed. Pass hard=false only for a recoverable soft-delete.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "scope": _SCOPE, "key": {"type": "string"},
                           "hard": {"type": "boolean", "default": True},
                           "expected_revision": _EXPECTED,
                           "inherit": {"type": "boolean", "default": True,
                                       "description": "With query, include authorized parent scopes."},
                           "query": {"type": "string", "description": "Describe what to forget instead of an id. "
                                     "Without confirm nothing is deleted; the matching candidates are listed."},
                           "confirm": {"type": "boolean", "default": False,
                                       "description": "With query: delete the single clear match. Refused when "
                                       "several memories match about equally."}},
        },
    },
    {
        "name": "memory_history",
        "description": "One version path by id or versions of a scope+key, oldest first. Set parents=true with an "
                       "id for a page of the records it directly replaced in its scope, latest replacement first.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "scope": _SCOPE, "key": {"type": "string"},
                           "parents": {"type": "boolean", "default": False},
                           "limit": {"type": "integer", "minimum": 1, "maximum": 100,
                                     "description": "Parents per page (default 20)."},
                           "offset": {"type": "integer", "minimum": 0,
                                      "description": "Use next_offset from the last page of parents."}},
        },
    },
    {
        "name": "memory_why",
        "description": "Explain where a memory came from: who said it, when, on which platform and "
        "profile, what it replaced, and whether it is current. Use it when asked why you know or "
        "said something.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "ids": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "memory_feedback",
        "description": "Rate a recalled memory after using it: helpful ones rank higher, unhelpful ones sink.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "helpful": {"type": "boolean"}, "outcome": {"type": "string", "enum": ["helped", "stale", "wrong_here"]}, "agent": {"type": "string"}, "session": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "memory_conflicts",
        "description": "List pairs of memories that look like contradictions or stale duplicates, for cleanup "
        "(resolve with memory_update, memory_forget, or by re-saving with a key).",
        "inputSchema": {
            "type": "object",
            "properties": {"scope": _SCOPE,
                           "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": MAX_LIMIT}},
        },
    },
    {
        "name": "memory_dream",
        "description": "Get read-only proposals for pending candidates, likely duplicates, contradictions, and "
        "recent changes to keyed facts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "description": "Exact scope. Omit to use all available scopes."},
                "days": {"type": "integer", "default": dream.DEFAULT_DAYS, "minimum": 1},
                "limit": {"type": "integer", "default": dream.DEFAULT_LIMIT, "minimum": 1, "maximum": MAX_LIMIT},
            },
        },
    },
    {
        "name": "memory_sessions",
        "description": "Search and open past coding-agent sessions (Claude Code, Codex, Hermes) indexed "
                       "on this machine by `teresis sessions sync`. New sessions are picked up by "
                       "themselves after the first sync. Use it for 'what did we decide or try last "
                       "time': hits are quotes from old sessions, not current facts. Use op=recall to "
                       "recover exchanges and later references to tickets or files in one call. Omit query "
                       "and provide the exact project directory to pick up recent work. For more quotes, "
                       "repeat a recall query with cursor set to next_cursor. op=search finds "
                       "messages, op=show opens context around a hit's ref, op=recent lists sessions.",
        "inputSchema": {"type": "object", "properties": {
            "op": {"type": "string", "enum": ["search", "recall", "show", "recent"]},
            "query": {"type": "string", "maxLength": 4000, "description": "A question for recall or keywords for search."},
            "cursor": {"type": "string", "maxLength": 26, "description": "Recall only. Keep the same query, filters, limit and budget."},
            "ref": {"type": "string", "description": "show: a ref from a hit, session://<harness>/<session_id>[#<seq>]."},
            "harness": {"type": "string", "enum": ["claude-code", "codex", "hermes"]},
            "project": {"type": "string", "description": "Exact working directory for recall, substring for search and recent."},
            "budget_tokens": {"type": "integer", "minimum": 1, "maximum": MAX_BUDGET_TOKENS,
                              "description": "Recall text budget including citations. Defaults to 1200."},
            "since": {"type": ["number", "string"], "description": "Messages at or after this Unix or ISO 8601 time (UTC by default)."},
            "until": {"type": ["number", "string"], "description": "Messages before this Unix or ISO 8601 time (UTC by default)."},
            "limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 20},
            "before": {"type": "integer", "default": 3, "minimum": 0, "maximum": 10},
            "after": {"type": "integer", "default": 3, "minimum": 0, "maximum": 10}},
            "required": ["op"], "additionalProperties": False},
    },
    {
        "name": "memory_stats",
        "description": "Counts per scope and store configuration.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

# Only a launcher-named client can publish or inspect local workflow receipts.
# Keep the same schemas and permissions across stdio, CLI and the Hermes dispatcher.
_WORKFLOW_ARGS = {
    "memory_goal": {"list": set(), "show": {"id"}, "history": {"id"},
                    "progress": {"id", "task", "version", "event_id"}, "release": {"id", "task", "version"},
                    "context": {"id", "family"}, "evaluate": {"id", "proposal", "observed"}},
    "memory_handoff": {
        "offer": {"id", "expected_sha256"}, "offer_review": {"id"}, "list": set(), "resume": set(),
        "accept": {"id"}, "submit": {"id", "content"}, "verify": {"id", "artifact_id"},
        "approve": {"id", "artifact_id", "sha256"}, "reject": {"id", "artifact_id", "sha256"},
    },
    "memory_decision": {"record": {"id", "basis"}, "inspect": {"id"}, "recheck": set(), "list": set(),
                        "impact": {"id"}},
    "memory_checkpoint": {"save": {"name"}, "list": set(), "changes": {"name"}, "drop": {"name"}},
    "memory_restore": {"preview": {"id"}, "apply": {"id", "token"}},
}
_WORKFLOW_READS = {"show", "history", "context", "evaluate", "resume", "inspect", "impact", "recheck", "list", "changes", "preview"}
_TERM = {"type": "object", "properties": {
    "source_id": {"type": "string"}, "rule": {"enum": ["receipt", "same_text", "at_least"]},
    "minimum": {"type": "integer"}}, "required": ["source_id"], "additionalProperties": False}
_PAGE = {"limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
         "offset": {"type": "integer", "minimum": 0}}
WORKFLOW_TOOLS = [
    {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": {
            "operation": {"type": "string", "enum": list(_WORKFLOW_ARGS[name])},
            "scope": _PROJECT_SCOPE, **properties}, "required": ["operation"], "additionalProperties": False}}
    for name, description, properties in (
        ("memory_goal", "Inspect ongoing goals and report progress on an accepted task. "
         "Use a stable event_id per report and the current task version. Release explicitly. "
         "Context returns approved records for one task family. Evaluate a suggested procedure only after "
         "observing its condition and checking the exception.", {
             "id": {"type": "string"}, "task": {"type": "string"}, "version": {"type": "integer"},
             "event_id": {"type": "string"}, "family": {"type": "string"}, "proposal": {"type": "string"},
             "cursor": {"type": "string"}, "budget": {"type": "integer", "minimum": 0, "maximum": 4000},
             "limit": {"type": "integer", "minimum": 1, "maximum": 50},
             "observed": {"type": "string"}, "exception_present": {"type": "boolean"},
             **{field: {"type": ["string", "null"]} for field in ("done", "failed", "waiting", "next_check")}}),
        ("memory_handoff", "List open tasks and next actions. Offer a task with a known digest (offer), or "
         "ask another client to write a draft (offer_review). Accept and submit UTF-8 text. Independently "
         "verify a digest, or resume a draft and use its artifact_id and sha256 to approve or reject as requester.", {
             "id": {"type": "string"}, "expected_sha256": {"type": "string"}, "artifact_id": {"type": "string"},
             "task_version": {"type": "integer", "description": "Current task version for a returning worker."},
             "sha256": {"type": "string"}, "content": {"type": "string", "maxLength": 4000},
             "feedback": {"type": "string", "maxLength": 1000, "description": "Requested changes on rejection."},
             "state": {"type": "string", "enum": ["open", "done", "all"]}, **_PAGE}),
        ("memory_decision", "Record sufficient groups of source checks. List current blockers, inspect a basis "
         "or recheck past losses. Use impact with a source ID to preview which decisions and handoffs would "
         "lose or regain support on withdrawal or replacement. Impact changes nothing.", {
             "id": {"type": "string"}, "basis": {"type": "array", "items": {"type": "array", "items": _TERM}},
             "replace_with": {"type": "string", "description": "Impact only. Existing same-scope replacement ID."},
             "changed_id": {"type": "string"}, "after": {"type": "integer", "minimum": 0},
             "state": {"type": "string", "enum": ["blocked", "supported", "all"]}, **_PAGE}),
        ("memory_checkpoint", "Save a private checkpoint or list yours. Use changes to compare current records "
         "with a checkpoint. Use drop to remove one. Saving an existing name returns its original state. No memory text is copied.", {
             "name": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$"}, **_PAGE}),
        ("memory_restore", "Preview an older version by ID, then apply only the reviewed token to copy its "
         "text into a fresh version. Never restores forgotten memories. Use only for a requested correction.", {
             "id": {"type": "string", "description": "Earlier retained version in this exact scope."},
             "token": {"type": "string", "description": "Token returned by preview."}}))
]


def workflow_write(name, args):
    return name in _WORKFLOW_ARGS and (not isinstance(args, dict) or not isinstance(args.get("operation"), str)
                                       or args["operation"] not in _WORKFLOW_READS)


_READONLY = {"memory_resume", "memory_ask", "memory_recall_evidence", "memory_check_citations",
             "memory_recall", "memory_get", "memory_timeline", "memory_graph", "memory_context",
             "memory_history", "memory_stats", "memory_conflicts", "memory_dream", "memory_why",
             "memory_sessions"}
for _t in TOOLS:
    _t["annotations"] = {"readOnlyHint": _t["name"] in _READONLY, "destructiveHint": _t["name"] == "memory_forget"}

_ARG_NAMES = {t["name"]: set(t["inputSchema"].get("properties") or ()) for t in [*TOOLS, BRANCH_TOOL]}
_BOOLEAN_ARGS = {
    tool["name"]: tuple(key for key, field in tool["inputSchema"]["properties"].items()
                        if field.get("type") == "boolean")
    for tool in [*TOOLS, BRANCH_TOOL, *WORKFLOW_TOOLS]
}


MAX_MEMORY_CHARS = 4000        # one memory is one self-contained statement, not a document
MAX_TOOL_ITEM_CHARS = 1200     # per memory in a tool reply
MAX_TOOL_OUTPUT_CHARS = 20000  # whole tool reply


def _clip(text: str, n: int = MAX_TOOL_ITEM_CHARS) -> str:
    text = text or ""
    return text if len(text) <= n else f"{text[:n]}... [truncated, {len(text)} chars]"


def _sanitize_restricted_dict(d: dict, store: MemoryStore | None, allowed) -> None:
    """Strip cross-scope conflict IDs and local vault path metadata for restricted readers."""
    if allowed is None:
        return
    meta = d.get("meta")
    if isinstance(meta, dict):
        for k in ("source_file", "vault_path", "vault_root"):
            meta.pop(k, None)
        if "conflicts_with" in meta:
            visible = [cid for cid in (meta.get("conflicts_with") or ())
                       if store is not None and (cm := store.get(str(cid))) is not None
                       and cm.deleted_at is None and allowed(cm.scope)]
            if visible:
                meta["conflicts_with"] = visible
            else:
                meta.pop("conflicts_with", None)
        if "corrected_by" in meta:
            cb = meta["corrected_by"]
            if isinstance(cb, str):
                cm = store.get(cb) if store is not None else None
                if cm is None or cm.deleted_at is not None or not allowed(cm.scope):
                    meta.pop("corrected_by", None)
            elif isinstance(cb, list):
                visible = [cid for cid in cb
                           if store is not None and (cm := store.get(str(cid))) is not None
                           and cm.deleted_at is None and allowed(cm.scope)]
                if visible:
                    meta["corrected_by"] = visible
                else:
                    meta.pop("corrected_by", None)
        if not meta:
            d.pop("meta", None)
    if "conflicts_with" in d:
        visible = [cid for cid in (d.get("conflicts_with") or ())
                   if store is not None and (cm := store.get(str(cid))) is not None
                   and cm.deleted_at is None and allowed(cm.scope)]
        if visible:
            d["conflicts_with"] = visible
        else:
            d.pop("conflicts_with", None)


def _memory_dict(m: Memory, max_chars: int, *, store: MemoryStore | None = None, allowed=None) -> dict:
    from . import provenance as _prov

    d = m.to_dict(compact=True)
    if getattr(m, "_hide_successor", False):
        d.pop("superseded_by", None)
    # The compact form strips the lesson's search projection and hides gated steps.
    d["content"] = _clip(d.get("content", ""), max_chars)
    d["origin"] = _prov.effective_origin(m.meta, m.source, m.kind)
    if m.agent:
        d["agent"] = m.agent
    d["revision"] = m.revision
    if via := getattr(m, "_context_of", None):
        d["context_of"] = via  # the reply to this question hit; it need not share query words
    if (m.meta or {}).get("conflicts_with"):
        d["conflicts_with"] = list(m.meta["conflicts_with"])
    _sanitize_restricted_dict(d, store, allowed)
    if _lessons.fields(m.kind, m.meta) and _item_chars(d) > MAX_TOOL_OUTPUT_CHARS:
        d.get("meta", {}).pop("lesson", None)
        d["lesson_omitted"] = True
    return d


def _clip_dicts(mems, *, store: MemoryStore | None = None, allowed=None) -> list[dict]:
    """Compact dicts for the structured half of a reply, bounded like the text half."""
    out, used = [], 0
    for m in mems:
        d = _memory_dict(m, MAX_TOOL_ITEM_CHARS, store=store, allowed=allowed)
        used += _item_chars(d)
        if used > MAX_TOOL_OUTPUT_CHARS:
            break
        out.append(d)
    return out


def _memory_results(mems, field: str = "memories", *, store: MemoryStore | None = None, allowed=None,
                    total: int | None = None) -> dict:
    rows = _clip_dicts(mems, store=store, allowed=allowed)
    result = {field: rows}
    if total is None:
        total = len(mems)
    if len(rows) < total:
        result["omitted"] = total - len(rows)
    return result


def _clip_receipt(r: dict) -> dict:
    """A receipt with every text field clipped like a recalled memory; the keys are unchanged."""
    out = {k: _clip(v) if isinstance(v, str) else v for k, v in r.items()}
    out["replaced"] = [{k: _clip(v) if isinstance(v, str) else v for k, v in rep.items()}
                       for rep in r.get("replaced") or []]
    return out


def why_reply(store: MemoryStore, groups: list[tuple[str, list[str]]],
              notes: dict[str, str] | None = None, allowed=None, *, include_import_path=False) -> tuple[str, dict]:
    """memory_why text and data for ``(label, ids)`` groups, bounded like other tool replies.

    Each text field is clipped to MAX_TOOL_ITEM_CHARS. Receipts and missing ids stop at
    MAX_TOOL_OUTPUT_CHARS of JSON (``omitted`` counts the rest), and the text is cut at
    MAX_TOOL_OUTPUT_CHARS. A group with a label is rendered under ``<label>:``. ``notes``
    (id -> why the packet injected it) adds a text line per receipt; the data keys are unchanged.
    """
    from . import receipt as _receipt

    sections: list[str] = []
    receipts: list[dict] = []
    missing: list[str] = []
    used = omitted = 0
    for label, ids in groups:
        if not ids:
            continue
        _, data = _receipt.explain(store, ids, allowed, include_import_path=include_import_path)
        shown: list[dict] = []
        gone: list[str] = []
        for item in [_clip_receipt(r) for r in data["receipts"]] + [_clip(i) for i in data["missing"]]:
            size = len(json.dumps(item, default=str)) + 2  # with its ", " in the list
            if used + size > MAX_TOOL_OUTPUT_CHARS:
                omitted += 1
                continue
            used += size
            (shown if isinstance(item, dict) else gone).append(item)
        if not shown and not gone:
            continue
        text = _receipt.render(shown, gone, {k: _clip(v) for k, v in (notes or {}).items()})
        sections.append(f"{label}:\n{text}" if label else text)
        receipts += shown
        missing += gone
    text = "\n\n".join(sections) or "No memories to explain."
    if omitted:
        text += f"\n\n... [{omitted} more not shown; ask for fewer ids]"
    if len(text) > MAX_TOOL_OUTPUT_CHARS:
        text = text[:MAX_TOOL_OUTPUT_CHARS] + "\n... [truncated; ask for fewer ids]"
    data = {"receipts": receipts, "missing": missing}
    if omitted:
        data["omitted"] = omitted
    return text, data


def _day_of(ts: float) -> str:
    from .review import day_of

    return day_of(ts)


def _opt_str(value: Any) -> str | None:
    return None if value is None or value == "" else str(value)


def _finite(value: Any) -> float:
    """float(value), except that NaN and the infinities are not valid tool input."""
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"not a finite number: {value!r}")
    return f


def _clamp_int(value: Any, lo: int, hi: int) -> int:
    """An integer argument clamped into [lo, hi], the way the HTTP/UI layer clamps list limits.
    Non-numeric input raises (TypeError/ValueError), which the caller reports as a tool error."""
    return max(lo, min(int(_finite(value)), hi))


def _budget(value: Any) -> int | None:
    return None if value is None else _clamp_int(value, 1, MAX_BUDGET_TOKENS)


def _importance(value: Any) -> float:
    return min(1.0, max(0.0, _finite(value)))


def _ttl_days(value: Any) -> float | None:
    """``ttl_days`` range is meaningful as passed (a negative one is born expired), but a NaN
    would silently store as no-expiry and infinity is not a duration: both are rejected."""
    return None if value is None else _finite(value)


parse_as_of = _temporal.parse_as_of


class UnknownTool(KeyError):
    """tools/call named a tool this server does not have: a protocol error, not a tool failure."""


MAX_AGENT_CHARS = 64


def clean_agent(value: Any) -> str | None:
    """An agent name fit to store: one short line of printable text, or None."""
    text = " ".join(str(value or "").split())[:MAX_AGENT_CHARS]
    return text or None


def _memory_line(m: Memory, max_chars: int) -> str:
    bits = [_rendering.prompt_label(m.kind), _rendering.prompt_label(m.scope)]
    if m.kind == "candidate":
        bits = [f"candidate:{_rendering.prompt_label(m.meta.get('candidate_kind', '?'))},"
                " unreviewed, not injected", _rendering.prompt_label(m.scope)]
    if getattr(m, "_needs_recheck", False):
        bits.append("needs_recheck")
    if m.key:
        bits.append(f"key={_clip(_rendering.prompt_label(m.key))}")
    if m.superseded_by and not getattr(m, "_hide_successor", False):
        bits.append(f"superseded_by={_rendering.prompt_label(m.superseded_by)}")
    if m.created_at:
        day = _day_of(m.created_at)
        bits.append(f"{_clip(_rendering.prompt_label(m.agent), 64)} · {day}" if m.agent else day)
    if _lessons.fields(m.kind, m.meta):
        content = _rendering.memory_content(m, max_chars=max_chars)
    else:
        content = _temporal.with_saved_note(m.content, m.created_at, display_content=_clip(m.content, max_chars))
    return f"[{_rendering.prompt_label(m.id)}] ({', '.join(bits)}) {content}"


def _fmt(mems, *, total: int | None = None) -> str:
    lines = []
    used = 0
    for m in mems:
        line = _memory_line(m, MAX_TOOL_ITEM_CHARS)
        used += len(line) + bool(lines)
        lines.append(line)
        if used > MAX_TOOL_OUTPUT_CHARS:
            if total is None:
                total = len(mems)
            return ("\n".join(lines)[:MAX_TOOL_OUTPUT_CHARS]
                    + f"\n... [truncated, {total} results; narrow the query or lower k]")
    return "\n".join(lines) if lines else "No memories found."


INDEX_SUMMARY_CHARS = 80


def _summary(content: str, n: int = INDEX_SUMMARY_CHARS) -> str:
    """One line of at most ``n`` characters: the start of the memory, whitespace collapsed."""
    line = " ".join((content or "").split())
    return line if len(line) <= n else line[: n - 1].rstrip() + "…"


def full_tokens(m: Memory) -> int:
    """Cost of fetching this memory alone with memory_get, excluding its footer."""
    return _text.estimate_tokens(_memory_line(m, MAX_MEMORY_CHARS))


def _index_row(m: Memory) -> tuple[str, dict]:
    kind = (f"candidate:{_rendering.prompt_label(m.meta.get('candidate_kind', '?'))}"
            if m.kind == "candidate" else _rendering.prompt_label(m.kind))
    summary = _summary(_lessons.summary(m.content, m.kind, m.meta))
    tokens = full_tokens(m)
    row = {"id": m.id, "kind": m.kind, "scope": m.scope, "summary": summary, "tokens": tokens}
    if getattr(m, "_needs_recheck", False):
        kind += ", needs_recheck"
        row["needs_recheck"] = True
    line = (f"[{_rendering.prompt_label(m.id)}] ({kind}, {_rendering.prompt_label(m.scope)})"
            f" {summary} · {tokens} tokens")
    return line, row


def _item_chars(value: dict | str, *, ensure_ascii: bool = True) -> int:
    # Two characters pay for the array brackets or the next comma and space.
    return len(json.dumps(value, ensure_ascii=ensure_ascii)) + 2


def _pack_rows(mems: list[Memory], *, detail: str, budget_tokens: int | None = None,
               suffix: str = "", json_budget: bool = False,
               store: MemoryStore | None = None, allowed=None,
               missing: tuple[str, ...] | list[str] = ()) -> tuple[str, list[dict], dict[str, int]]:
    """Admit a whole row to both reply formats or leave it for a later call."""
    limit = MAX_TOOL_OUTPUT_CHARS - len(suffix)
    structured_limit = MAX_TOOL_OUTPUT_CHARS
    if detail == "parents":
        limit -= 128  # leave room for counts and the continuation offset
        structured_limit -= 128
    if budget_tokens is not None:
        if json_budget:
            structured_limit = min(structured_limit, budget_tokens * 4)
        else:
            limit = min(limit, budget_tokens * 4)
    max_chars = MAX_MEMORY_CHARS if detail == "get" else MAX_TOOL_ITEM_CHARS
    ascii_json = not json_budget and detail != "get"
    lines, rows, shown = [], [], set()
    prices = {}
    chars = structured = 0
    if detail == "get":
        # Each requested id either stays in missing/remaining_ids or is
        # replaced by the full record when it fits on this page.
        structured = (sum(_item_chars(mid, ensure_ascii=False) for mid in missing)
                      + sum(_item_chars(m.id, ensure_ascii=False) for m in mems))
        if structured > structured_limit:
            raise ValueError("memory_get references exceed the reply limit. Split the list into smaller batches.")
    for m in mems:
        if (via := getattr(m, "_context_of", None)) and via not in shown:
            continue
        if chars >= limit or structured >= structured_limit or len(rows) >= MAX_K:
            break
        if detail == "index":
            line, row = _index_row(m)
            prices[m.id] = row["tokens"]
        else:
            line = _memory_line(m, max_chars)
        length = chars + bool(lines) + len(line)
        if length <= limit:
            if detail == "get":
                structured -= _item_chars(m.id, ensure_ascii=False)
            if detail == "index":
                row["revision"] = m.revision
            else:
                row = _memory_dict(m, max_chars, store=store, allowed=allowed)
            size = _item_chars(row, ensure_ascii=ascii_json)
            row_limit = structured_limit if detail == "parents" else MAX_TOOL_OUTPUT_CHARS
            if size > row_limit and detail != "index":
                # A large source, tag list or metadata object must not make
                # the same id reappear on every page of an explicit fetch.
                row = {k: row[k] for k in ("id", "scope", "kind", "content", "revision", "origin",
                                           "created_at", "superseded_by", "context_of", "lesson_omitted",
                                           "needs_recheck") if k in row}
                row["metadata_omitted"] = True
                size = _item_chars(row, ensure_ascii=ascii_json)
            if structured + size <= structured_limit:
                lines.append(line)
                rows.append(row)
                shown.add(m.id)
                chars, structured = length, structured + size
                continue
        if detail in ("get", "parents"):
            break  # The next page starts with the first unreturned record.
    if detail == "parents":
        return "\n".join(lines) or "No earlier records found.", rows, {}
    omitted = {m.id: prices.get(m.id) or full_tokens(m) for m in mems if m.id not in shown}
    text = "\n".join(lines)
    if not lines:
        empty = "No memories fit." if omitted else "No memories found."
        text = empty if len(empty) <= limit else ""
    elif omitted and detail == "full" and budget_tokens is None:
        text += f"\n... [truncated, {len(omitted)} more results; narrow the query or lower k]"
    return text + suffix, rows, omitted


def predecessor_reply(store, mid, *, scope=None, allowed=None, limit=20, offset=0):
    """Use the same contiguous pages for CLI, HTTP and agent reads."""
    mems, total = store.predecessors(mid, scope=scope, allowed=allowed, limit=limit, offset=offset)
    text, rows, _ = _pack_rows(mems, detail="parents", store=store, allowed=allowed)
    if mems and not rows:
        raise ValueError("a predecessor exceeds the tool reply limit. Open the record in Studio")
    end = offset + len(rows)
    more = end < total
    if more:
        text += f"\nShowing {offset + 1}–{end} of {total} direct predecessors. Next offset {end}."
    return text, {"versions": rows, "total": total, "more": more, "next_offset": end if more else None}


def index_reply(mems: list[Memory], more: list[Memory], *, budget_tokens: int | None = None,
                as_json: bool = False) -> tuple[str, dict]:
    """Pack ranked previews instead of charging the full statements to the index budget."""
    text, index, omitted = _pack_rows(mems, detail="index", budget_tokens=budget_tokens, json_budget=as_json)
    if as_json:
        text = json.dumps(index, ensure_ascii=False)
    cost = recall_cost(text, index, more, omitted=omitted)
    data = {"index": index, "cost": cost}
    return (json.dumps(data, ensure_ascii=False) if as_json else f"{text}\n{cost_footer(cost)}"), data


def recall_cost(text: str, shown, more=(), *, omitted: dict[str, int] | None = None) -> dict:
    """Token accounting for a recall reply. ``shown_tokens`` counts ``text`` exactly as returned
    (before the footer); ``more`` are the other matches the same search ranked (its candidate pool,
    not every row that shares a word) and ``more_tokens`` what they would cost in full."""
    omitted = omitted or {}
    return {"shown_tokens": _text.estimate_tokens(text), "shown": len(shown),
            "more": len(more) + len(omitted),
            "more_tokens": sum(full_tokens(m) for m in more) + sum(omitted.values()),
            "counter": "chars/4, as budget_tokens"}


def cost_footer(cost: dict) -> str:
    return (f"~{cost['shown_tokens']:,} tokens shown; {cost['more']} more match{'' if cost['more'] == 1 else 'es'} "
            f"(~{cost['more_tokens']:,} tokens)")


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


class Server:
    instructions = INSTRUCTIONS
    arg_names = _ARG_NAMES

    def __init__(self, store: MemoryStore, default_scope: str | list[str] = "global", scope_guard=None,
                 allow_private: bool = False, client: str | None = None):
        """``default_scope`` may be a list: writes go to the first scope, reads search all of them.

        ``client`` is the id the launcher (``serve --client``, or the Hermes provider's config) says
        this server speaks for. When set, every call is held to that client's owner-managed grants
        (see ``teresis.clients``), read fresh per call; the MCP clientInfo name never selects them."""
        self.store = store
        self.read_scopes = [default_scope] if isinstance(default_scope, str) else list(default_scope)
        self.write_scope = self.read_scopes[0]
        # Trusted reporter for outcome feedback: a callable returning (agent, session), set only by an
        # embedding host that knows who is calling (the Hermes provider). Caller-supplied agent and
        # session fields, and the MCP client name, are never treated as identity.
        self.reporter = None
        self.scope_guard = scope_guard
        self.profile_user_scope: str | None = None
        self.allow_private = allow_private
        self.goal_model = ""
        self.goal_host = ""
        self.client_name: str | None = None  # from initialize.clientInfo.name
        self.client = _clients.clean_id(client) if client else None
        self._grants: _clients.Grants | None = None  # snapshot for the current call
        self.workflow_writes = not store.read_only
        self.local_import_paths = True
        self.touch = True  # recall bookkeeping (access counts); off for read-only callers

    def tool_schemas(self):
        """A goal tool is useful only after the owner starts a goal the client can see."""
        if not self.client:
            return [*TOOLS, BRANCH_TOOL]
        from . import goals
        with self.store._snapshot() as db:
            self._grants = None
            try:
                visible = goals.installed(db) and any(
                    self._scope_ok(scope) for scope, in db.execute(
                        "SELECT DISTINCT scope FROM goals WHERE status!='closed'"))
            except PermissionError:
                visible = False
        return [*TOOLS, BRANCH_TOOL, *(t for t in WORKFLOW_TOOLS if t["name"] != "memory_goal" or visible)]

    def _scope_ok(self, scope: str) -> bool:
        """May a by-id call touch a memory in ``scope``? ``scope_guard`` decides when given. Otherwise
        ``hermes/<profile>`` namespaces are private (as in the Hermes provider): a server reaches one
        only when it is one of its own scopes or under one -- never a sibling such as
        ``hermes/ops-staging`` next to ``hermes/ops``. Shared scopes (user, global, project/...)
        stay reachable. ``global`` does not grant access to them; ``allow_private`` (``--all-profiles``)
        is the explicit admin override."""
        if self.client and not self.grants().can_read(scope):
            return False
        if self.scope_guard:
            return bool(self.scope_guard(scope))
        if self.allow_private:
            return True
        scope = (scope or "global").strip("/ ") or "global"
        own = [(r or "global").strip("/ ") or "global" for r in self.read_scopes]
        if not (scope == "hermes" or scope.startswith("hermes/")):
            return True
        return any(scope == r or scope.startswith(r + "/") for r in own)

    def grants(self) -> "_clients.Grants":
        """This call's grant snapshot (an unknown or removed client gets nothing)."""
        if self._grants is None:
            self._grants = _clients.load_or_deny(self.store, self.client)
        return self._grants

    def _require_write(self, scope: Any) -> None:
        if self.client and not self._write_ok(scope):
            raise PermissionError(f"client {self.client} has no write grant for {scope}; nothing was changed")

    def _write_ok(self, scope: str) -> bool:
        return self._scope_ok(scope) and (not self.client or self.grants().can_write(scope))

    def _block_write_ok(self, scope: str) -> bool:
        # Blocks select a version before embedding and check it again in the final write.
        self._grants = None
        return self._write_ok(scope)

    def _check_writes(self, name: str, a: dict) -> None:
        """Owner grants for a launcher-named client: every scope a write tool would change."""
        if not self.client:
            return
        g = self.grants()
        if not g.known:
            raise PermissionError(f"client {self.client} is not registered with this store; nothing was read or changed")
        targets: list[Any] = []
        if name == "memory_remember":
            targets.append(self._scope(a))
        elif name == "memory_blocks" and str(a.get("action") or "list") not in ("list", "get"):
            targets.append(self._scope(a))
        elif name in ("memory_update", "memory_feedback", "memory_forget") or (
                name == "memory_lesson" and a.get("action") == "revoke"):
            if a.get("id"):
                row = self.store.get(str(a["id"]))
                if row is not None and not self._scope_ok(row.scope):
                    # Same reply as any unreadable id: not even the row's scope is named.
                    raise PermissionError(f"memory {a['id']} is outside this server's scopes; nothing was read or changed")
                if row is not None:
                    targets.append(row.scope)
            elif name == "memory_forget" and a.get("scope"):
                targets.append(a["scope"])
        for t in targets:
            self._require_write(t)

    def _check_ids(self, name: str, a: dict) -> None:
        mids = [a["id"]] if a.get("id") else []
        if name == "memory_why" and isinstance(a.get("ids"), (list, tuple)):
            mids += list(a["ids"])
        for mid in mids:
            row = self.store.get(str(mid))
            if row is not None and not self._scope_ok(row.scope):
                raise PermissionError(f"memory {mid} is outside this server's scopes; nothing was read or changed")
        if a.get("scope") and not self._scope_ok(str(a["scope"])):
            raise PermissionError(f"scope {a['scope']} is outside this server's scopes; nothing was read or changed")

    def _agent(self, args: dict) -> str | None:
        """Explicit ``agent`` argument, else the MCP client's own name from initialize."""
        return clean_agent(args.get("agent")) or self.client_name

    def _restricted(self) -> bool:
        return bool(self.scope_guard) or not self.allow_private or bool(self.client)

    def _require_scopes(self, scope: Any) -> None:
        for x in ([scope] if isinstance(scope, str) else list(scope or [])):
            if not self._scope_ok(str(x)):
                raise PermissionError(f"scope {x} is outside this server's scopes; nothing was read or changed")

    def _guarded_read(self, args: dict) -> tuple[str | list[str], bool]:
        """Read scopes for a search: an explicit unauthorized scope is refused, and a restricted server
        expands inheritance itself, keeping only scopes it may read (then searches without inheritance)."""
        self._require_scopes(args.get("scope"))
        scope, inherit = self._read_scope(args), args.get("inherit", True)
        if self._restricted():
            from .store import scope_chain
            scopes = [scope] if isinstance(scope, str) else scope
            scope = list(dict.fromkeys(x for s in scopes for x in (scope_chain(s) if inherit else [s])
                                       if self._scope_ok(x)))
            inherit = False
        return scope, inherit

    def _succ_hidden(self, succ_id: str | None) -> bool:
        """Restricted servers fail closed: a successor id is shown only if it exists and is readable."""
        if not succ_id or not self._restricted():
            return False
        succ = self.store.get(succ_id)
        return succ is None or not self._scope_ok(succ.scope)

    def _hide_successor(self, m):
        """Hide an unreadable successor on display without changing the row's revision."""
        if self._succ_hidden(m.superseded_by):
            from copy import copy
            m = copy(m)
            m._hide_successor = True
        return m

    def _key_history(self, scope: str, key: str) -> tuple[str, dict]:
        # _check_ids checked the supplied spelling. A custom guard can distinguish
        # it from the stored scope, which must be readable even to reveal the count.
        scope = scope.strip("/")
        if not self._scope_ok(scope):
            return _fmt([]), {"versions": []}
        total, batches = self.store._key_history_batches(scope, key)

        def versions():
            for batch in batches:
                decisions.mark_results(self.store, batch)
                for m in batch:
                    yield self._hide_successor(m)

        # Each format stops independently. Only the longer prefix is read.
        lines, rows = tee(versions())
        allowed = self._scope_ok if self._restricted() else None
        return _fmt(lines, total=total), _memory_results(rows, "versions", store=self.store,
                                                        allowed=allowed, total=total)

    def _forget_by_query(self, a: dict) -> tuple[str, dict]:
        """Forget by description, safely.

        Without ``confirm`` nothing is deleted: the reply lists the candidates (ids and text) so the
        caller can forget one by id. With ``confirm=true`` exactly one memory is deleted, and only
        when it is the single strong match (it holds at least half of the query's terms, at least
        two of them, and no other candidate does); otherwise nothing is deleted and the candidates
        are listed. A query of one meaningful word, or of common words only, never deletes. With
        ``expected_revision`` (from the preview) the match must still be that exact revision.
        """
        if a.get("id") or a.get("key"):
            raise ValueError("use a query or a direct delete target, not both")
        if not isinstance(a["query"], str) or not a["query"].strip():
            raise ValueError("query must be nonempty text")
        query = a["query"].strip()
        confirm = a.get("confirm", False)
        q_terms = _text.term_set(query)
        # Distinctive query terms: not everyday words (in any inflection), at least 4 letters. A strong
        # match must hold more than half of them (and at least two), so overlap on generic words
        # ("weekly notes", "places remotely") while the specific ones are missing never deletes anything.
        distinct = {t for t in q_terms
                    if len(t) >= 4 and t not in PREFETCH_WEAK and _text._stem(t) not in _WEAK_STEMS}

        with self.store.transaction() if confirm else self.store._snapshot():
            self._grants = None
            scope, inherit = self._guarded_read(a)
            cands, strong = [], []
            for m in self.store.active_lexical_matches(query, scope=scope, inherit=inherit, exclude_kinds=("episode",)):
                terms = _text.term_set(m.content)
                overlap = len(q_terms & terms)
                if not overlap:
                    continue  # fuzzy-only hits never count as a description match
                cover = overlap / len(q_terms)
                cands.append({"id": m.id, "content": _clip(m.content), "scope": m.scope,
                              "revision": m.revision, "match": round(cover, 2)})
                held = len(distinct & terms)
                if cover >= 0.5 and held >= 2 and held * 2 > len(distinct):
                    strong.append(m)
            if len(cands) > 10:
                sid = {m.id for m in strong} if len(strong) > 1 else set()
                cands = [c for i, c in enumerate(cands) if i < 10 or c["id"] in sid]
            listing = "\n".join(f"[{c['id']}] ({c['scope']}) {c['content']}" for c in cands)
            if not confirm:
                text = (f"nothing deleted: {len(cands)} candidate(s). Forget one by id, or repeat with "
                        f"confirm=true to delete a single clear match.\n{listing}" if cands else
                        "nothing deleted: no memory matches that description.")
                return text, {"forgotten": 0, "candidates": cands}
            if len(strong) != 1:
                why = "no memory clearly matches" if not strong else f"{len(strong)} memories match about equally"
                text = f"nothing deleted: {why}. Forget one by id.\n{listing}".rstrip()
                return text, {"forgotten": 0, "candidates": cands}
            target = strong[0]
            expected = _opt_str(a.get("expected_revision"))
            if expected is not None and target.revision != expected:
                text = (f"nothing deleted: [{target.id}] is not the revision you previewed ({expected}); it was "
                        f"changed or replaced since. Preview again.\n{listing}").rstrip()
                return text, {"forgotten": 0, "candidates": cands}
            self._require_write(target.scope)
            n = self.store.forget(target.id, hard=a.get("hard", True), expected_revision=target.revision,
                                  allowed=self._write_ok)
        return (f"forgot {n} memor{'y' if n == 1 else 'ies'}: [{target.id}] {_clip(target.content)}",
                {"forgotten": n, "id": target.id, "candidates": cands})

    def _scope(self, args: dict) -> str:
        return args.get("scope") or self.write_scope

    def _read_scope(self, args: dict) -> str | list[str]:
        return args.get("scope") or self.read_scopes

    def _project_tool(self, name, scope, args):
        from .project import Project
        from .project_cli import citation_summary, resume_text

        project = Project(self.store, scope, self.client, read_only=not self.workflow_writes)
        self._require_scopes(project.scope)
        op = args.get("operation")
        if name == "memory_resume":
            if args.keys() - {"scope", "limit", "since"}:
                raise ValueError("resume accepts only scope, limit and since")
            if "since" in args and not self.client:
                raise PermissionError("reading a checkpoint requires a launcher-configured client")
            data = project.resume(since=args.get("since"), limit=args.get("limit", 5),
                                  include_goals=bool(self.client), goal_model=self.goal_model, goal_host=self.goal_host)
            # The selected task is first. Drop whole background goals before
            # removing guidance so a citation or exception is never cut in half.
            while len(data.get("goals", ())) > 1 and len(json.dumps(data, ensure_ascii=False)) > MAX_TOOL_OUTPUT_CHARS:
                data["goals"].pop()
                data["more_goals"] = True
            if "guidance" in data and len(json.dumps(data, ensure_ascii=False)) > MAX_TOOL_OUTPUT_CHARS:
                data.pop("guidance")
            text = _rendering.INJECT_LEAD + "\n" + resume_text(data)
            if len(json.dumps(data, ensure_ascii=False)) > MAX_TOOL_OUTPUT_CHARS:
                raise ValueError("project report exceeds the reply budget. Use a smaller limit.")
            return text, data
        if name == "memory_recall_evidence":
            from .witness import recall_evidence

            if args.keys() - _ARG_NAMES[name]:
                raise ValueError("evidence recall accepts only scope, query and k")
            query = args["query"]
            if not isinstance(query, str):
                raise ValueError("query must be a string")
            data = recall_evidence(project, query, k=args.get("k", 5))
            lead = _rendering.INJECT_LEAD + "\n"
            text = lead + json.dumps(data, ensure_ascii=False)
            if len(text) > MAX_TOOL_OUTPUT_CHARS:
                records = data["items"]
                items = [{key: row[key] for key in ("scope", "id", "revision")} for row in records]
                data["items"] = items
                remaining = MAX_TOOL_OUTPUT_CHARS - len(lead) - len(json.dumps(data, ensure_ascii=False))
                if remaining < 0:
                    raise ValueError("evidence citations exceed the reply budget. Use a smaller k.")
                for i, (item, row) in enumerate(zip(items, records)):
                    excerpt = {**item, "content": _clip(row["content"])}
                    cost = _item_chars(excerpt, ensure_ascii=False) - _item_chars(item, ensure_ascii=False)
                    if cost <= remaining:
                        items[i] = excerpt
                        remaining -= cost
                text = lead + json.dumps(data, ensure_ascii=False)
            return text, data
        if name == "memory_check_citations":
            if args.keys() - _ARG_NAMES[name]:
                raise ValueError("citations accepts only scope and references")
            data = project.check_citations(args.get("references"))
        elif op == "save":
            data = project.checkpoint(args["name"])
        elif op == "list":
            data = project.checkpoints()
        elif op == "drop":
            data = project.drop_checkpoint(args["name"])
        elif op == "changes":
            data = project.changes(args["name"], limit=args.get("limit", 20), offset=args.get("offset", 0))
        elif op == "preview":
            data = project.preview_restore(args["id"])
        elif op == "apply":
            agent = self.reporter()[0] if self.reporter else self.client_name
            data = project.restore(args["id"], args["token"], agent=agent)
        else:
            raise ValueError("unknown operation")
        text = json.dumps(data, ensure_ascii=False)
        if len(text) > MAX_TOOL_OUTPUT_CHARS:
            raise ValueError("project result exceeds the reply budget. Use the local CLI to inspect it.")
        if name == "memory_check_citations":
            text = citation_summary(data)
        return text, data

    def _workflow(self, name, args):
        from . import handoff

        if not self.client:
            raise PermissionError("this operation requires a launcher-configured client")
        op = args.get("operation")
        if not isinstance(op, str) or op not in _WORKFLOW_ARGS[name]:
            raise ValueError("unknown operation")
        required = _WORKFLOW_ARGS[name][op]
        optional = {"resume": {"id", "artifact_id"}, "recheck": {"changed_id", "after"},
                    "impact": {"replace_with", "limit", "offset"},
                    "changes": {"limit", "offset"}, "reject": {"feedback"}}.get(op, set())
        if name == "memory_goal":
            optional = {"list": {"limit"}, "show": {"task"}, "history": {"limit", "cursor"}, "context": {"budget", "task"},
                        "evaluate": {"exception_present", "task"}, "progress": {"done", "failed", "waiting", "next_check"}
                        }.get(op, set())
        if op == "submit" and name == "memory_handoff":
            optional = {"task_version"}
        if op == "list" and name in ("memory_handoff", "memory_decision"):
            optional = {"state", "limit", "offset"}
        if not required <= args.keys() or args.keys() - required - optional - {"scope", "operation"}:
            raise ValueError(f"invalid arguments for {op}; required fields: {', '.join(sorted(required))}")
        scope = args.get("scope", self.write_scope)
        if not isinstance(scope, str) or not scope:
            raise ValueError("expected one exact scope")
        if name in ("memory_checkpoint", "memory_restore"):
            return self._project_tool(name, scope, args)
        write = workflow_write(name, args)
        with self.store.transaction() if write else self.store._snapshot():
            # Refresh under the same DB lock/snapshot as the operation.
            self._grants = _clients.load_or_deny(self.store, self.client)
            self._require_scopes(scope)
            if write:
                if not self.workflow_writes:
                    raise PermissionError("workflow writes are disabled")
                self._require_write(scope)
            if name == "memory_goal":
                from .project import Project
                project = Project(self.store, scope, self.client, read_only=not self.workflow_writes)
                params = {k: v for k, v in args.items() if k not in ("scope", "operation")}
                if op == "context":
                    data = project.goal_context(params.pop("id"), host=self.goal_host, model=self.goal_model, **params)
                    text = data["text"]
                else:
                    data = project.goal(op, **params)
                    text = _rendering.INJECT_LEAD + "\n" + json.dumps(data, ensure_ascii=False)
                if len(json.dumps(data, ensure_ascii=False)) > MAX_TOOL_OUTPUT_CHARS:
                    raise ValueError("goal report exceeds reply budget, request fewer items")
                return text, data
            if op not in ("recheck", "list", "impact") and not decisions.installed(self.store):
                if not write:
                    raise ValueError("no workflow records in this scope")
                decisions.install(self.store._conn)
            if op == "list":
                options = {k: args[k] for k in optional if k in args}
                if name == "memory_handoff":
                    data = handoff.inbox(self.store, scope, self.client,
                                         writable=self.workflow_writes and self._write_ok(scope), **options)
                else:
                    data = decisions.review_queue(self.store, scope, **options)
            elif name == "memory_handoff":
                data = handoff.run(self.store, scope, self.client, op, args)
            elif op == "record":
                data = decisions.record(self.store, scope, args["id"], args["basis"])
            elif op == "inspect":
                data = decisions.inspect(self.store, scope, args["id"])
            elif op == "impact":
                if "replace_with" in args and not isinstance(args["replace_with"], str):
                    raise ValueError("replace_with must be a memory ID")
                data = decisions.impact(self.store, scope, args["id"], **{k: args[k] for k in optional if k in args})
            else:
                data = decisions.recheck(self.store, scope, args.get("changed_id"), args.get("after", 0))
        return json.dumps(data, ensure_ascii=False), data

    def call_tool(self, name: str, a: dict[str, Any]) -> tuple[str, Any]:
        self._grants = None  # read the owner's grants again: a revoke applies to this call
        if not isinstance(a, dict):
            raise ValueError("expected a tool argument object")
        # A nonempty string such as "false" must never authorize a delete.
        for key in _BOOLEAN_ARGS.get(name, ()):
            if key in a and type(a[key]) is not bool:
                raise ValueError(f"{key} must be a boolean")
        try:
            if name == "memory_branch":
                return self._branch_tool(a)
            if name in _WORKFLOW_ARGS:
                return self._workflow(name, a)
            read_blocks = name == "memory_blocks" and (a.get("action") or "list") in ("get", "list")
            if read_blocks or name in ("memory_ask", "memory_recall", "memory_get", "memory_timeline",
                                      "memory_history", "memory_why", "memory_sessions"):
                if name == "memory_sessions":
                    self._refresh_sessions(a)
                with self.store._snapshot():
                    self._check_writes(name, a)
                    text, data = self._call_tool(name, a)
                if self.touch and not self.client and (name == "memory_get" or
                        (name == "memory_recall" and a.get("as_of") is None)):
                    shown = data.get("index", data.get("memories", ()))
                    self.store._touch([row["id"] for row in shown])
                return text, data
            self._check_writes(name, a)
            return self._call_tool(name, a)
        except RevisionConflict as exc:
            if exc.superseded_by and self._succ_hidden(exc.superseded_by):
                raise RevisionConflict(exc.memory_id, exc.current, exc.expected, None) from None
            raise

    def _branch_tool(self, a):
        op = a["op"]
        if not isinstance(op, str) or op not in _BRANCH_ARGS or a.keys() - (_BRANCH_ARGS[op] | {"op", "scope"}):
            raise ValueError("invalid branch operation or arguments")
        scope = a.get("scope", self.write_scope)
        branches = self.store.branches(scope)
        self._require_scopes(scope)
        if op not in _BRANCH_READS and (not self.workflow_writes or not self._write_ok(scope)):
            raise PermissionError("branch writes are disabled or outside this client's grants")
        offset = _clamp_int(a.get("offset", 0), 0, 2**31 - 1)
        if op == "list":
            result = {"branches": branches.list()}
        elif op == "fork":
            result = branches.fork(a["name"], parent=a.get("parent", "main"))
        elif op == "remember":
            tags = a.get("tags", [])
            if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
                raise ValueError("tags must be a list of strings")
            content = a["content"]
            if not isinstance(content, str):
                raise ValueError("content must be a string")
            if hit := _threats.first_threat(content):
                raise ValueError(_threats.rejection_message(hit))
            result = branches.remember(a["name"], content, key=_opt_str(a.get("key")), tags=tags,
                                       kind=_opt_str(a.get("kind")) or "fact",
                                       importance=_importance(a.get("importance", 0.5)),
                                       pinned=a.get("pinned", False), ttl_days=_ttl_days(a.get("ttl_days")),
                                       replaces=_opt_str(a.get("replaces"))).to_dict()
        elif op == "recall":
            rows = branches.recall(a["name"], _opt_str(a.get("query")) or "", k=_clamp_int(a.get("k", 8), 1, MAX_K))
            for row in rows:
                if row.superseded_by and self._succ_hidden(row.superseded_by):
                    row._hide_successor = True
            result = _memory_results(rows, store=self.store, allowed=self._scope_ok if self._restricted() else None)
        elif op == "diff":
            result = branches.diff(a["name"])
            for change in result["changes"]:
                for side in ("before", "after"):
                    row = change[side]
                    change[side] = ({k: row[k] for k in ("kind", "key") if k in row}
                                    | {"content": _clip(row["content"])} if row else None)
        elif op == "merge":
            probes = a.get("probes", [])
            if not isinstance(probes, list) or len(probes) > 50 or any(not isinstance(p, dict) for p in probes):
                raise ValueError("probes must be a list of up to 50 probe objects")
            result = branches.merge(a["name"], probes=[RecallProbe(**p) for p in probes])
        elif op == "rollback":
            result = branches.rollback(a["merge_id"])
        else:
            branches.delete(a["name"])
            result = {"status": "deleted", "name": a["name"]}
        for field in ("branches", "changes", "conflicts", "regressions", "ids"):
            if field not in result:
                continue
            rows = result[field]
            result[field] = page = []
            size = _item_chars(result) + 128
            for row in rows[offset:]:
                size += _item_chars(row) + 2
                if size > MAX_TOOL_OUTPUT_CHARS:
                    break
                page.append(row)
            if offset + len(page) < len(rows):
                result["omitted"] = len(rows) - offset - len(page)
                if op in ("list", "diff"):
                    result["next_offset"] = offset + len(page)
        text = json.dumps(result, ensure_ascii=False)
        return _clip(text, MAX_TOOL_OUTPUT_CHARS), result

    def _ask(self, args):
        from . import answers

        if args.keys() - _ARG_NAMES["memory_ask"]:
            raise ValueError("unexpected argument to memory_ask")
        if "scope" in args and (not isinstance(args["scope"], str) or not args["scope"].strip(" /")):
            raise ValueError("expected a nonempty scope")
        scope, inherit = self._guarded_read(args)
        _, exact = self.store._scope_filter(scope, inherit)
        data = answers.ask(self.store, args["query"], scope=exact, inherit=False, limit=args.get("limit", 5),
                           budget_tokens=args.get("budget_tokens", 800), profile_user_scope=self.profile_user_scope)
        if data["status"] == "no_match":
            from . import sessions

            hint = sessions.ask_pointer(self.store, args["query"], can_read=self._scope_ok)
            if hint:
                data["past_sessions"] = hint
                names = " and ".join(sessions.HARNESS_NAMES.get(h, h) for h in hint["harnesses"])
                return (f"{answers.render(data)}\nNot in saved memory. {hint['matches']} message(s) in "
                        f"past {names} sessions mention this; use memory_sessions with op=recall for quotes.", data)
        return answers.render(data), data

    def _call_tool(self, name: str, a: dict[str, Any]) -> tuple[str, Any]:
        if name in ("memory_remember", "memory_update") and len(str(a.get("content") or "")) > MAX_MEMORY_CHARS:
            raise ValueError(f"memory too long ({len(str(a['content']))} chars, max {MAX_MEMORY_CHARS}): "
                             "save a short summary, or split it into separate facts")
        s = self.store
        if name in ("memory_resume", "memory_recall_evidence", "memory_check_citations"):
            return self._project_tool(name, a.get("scope", self.write_scope), a)
        if name == "memory_ask":
            return self._ask(a)
        if name == "memory_history":
            if a.get("parents"):
                if "key" in a or a.keys() - _ARG_NAMES[name]:
                    raise ValueError("parents requires an id and no key")
                allowed = self._scope_ok if self._restricted() or not self.local_import_paths else None
                return predecessor_reply(s, a.get("id"), scope=a.get("scope"), allowed=allowed,
                                         limit=a.get("limit", 20), offset=a.get("offset", 0))
            if "limit" in a or "offset" in a:
                raise ValueError("limit and offset require parents=true")
        if name in ("memory_update", "memory_forget", "memory_history", "memory_why", "memory_feedback",
                    "memory_lesson"):
            self._check_ids(name, a)
        if name == "memory_lesson":
            action = a.get("action", "evaluate")
            if action == "revoke":
                decision = s.revoke_lesson(a["id"], expected_revision=_opt_str(a.get("expected_revision")),
                                           allowed=self._write_ok)
            elif action == "evaluate":
                observed = a.get("observed", "")
                exception_present = a.get("exception_present")
                if not isinstance(observed, str):
                    raise ValueError("observed must be text")
                decision = s.evaluate_lesson(a["id"], observed=observed, exception_present=exception_present,
                                             allowed=self._scope_ok)
            else:
                raise ValueError("lesson action must be evaluate or revoke")
            text = json.dumps(decision)
            if len(text) > MAX_TOOL_OUTPUT_CHARS:
                raise ValueError("lesson result exceeds the reply budget")
            return text, decision
        if name in ("memory_remember", "memory_update") and a.get("content"):
            hit = _threats.first_threat(str(a["content"]))
            if hit:
                raise ValueError(_threats.rejection_message(hit))
        if name == "memory_remember" and a.get("source"):
            hit = _threats.first_threat(str(a["source"]))
            if hit:
                raise ValueError(_threats.rejection_message(hit))
        if name == "memory_remember":
            self._require_scopes(self._scope(a))
            meta = {"origin": "assistant-tool", "trust": "assistant"}
            if "lesson" in a:
                lesson = _lessons.normalize(a.get("kind", "fact"), a["lesson"])
                values = [value for _, value in _lessons.lines(lesson)]
                if len(str(a["content"])) + sum(len(value) + 2 for value in values) > MAX_MEMORY_CHARS:
                    raise ValueError(f"memory and lesson fields exceed {MAX_MEMORY_CHARS} chars")
                for value in values:
                    if hit := _threats.first_threat(value):
                        raise ValueError(_threats.rejection_message(hit))
                meta["lesson"] = lesson
            if agent := self._agent(a):
                meta["agent"] = agent
            if self.client:
                meta["client"] = self.client  # launcher-attested, unlike agent
            r = s.remember(
                a["content"], scope=self._scope(a), kind=a.get("kind", "fact"), key=a.get("key"),
                tags=a.get("tags") or (), importance=_importance(a.get("importance", 0.5)), pinned=a.get("pinned", False),
                ttl_days=_ttl_days(a.get("ttl_days")), source=a.get("source"), meta=meta,
            )
            msg = f"{r.status}: {r.id}" + (f" (replaced {', '.join(r.replaced)})" if r.replaced else "")
            if r.correction:
                msg += f"; updated {r.correction}. Tell the user what changed."
            return msg, r.to_dict()
        if name == "memory_recall":
            scope, inherit = self._guarded_read(a)
            detail = str(a.get("detail") or "full")
            if detail not in ("full", "index"):
                raise ValueError(f"detail must be 'full' or 'index', got {detail!r}")
            budget = _budget(a.get("budget_tokens"))
            window = {field: parse_as_of(a.get(field), field=field) for field in ("as_of", "since", "until")}
            rest: list = []  # what else ranked, from the same search; only counted, never shown
            mems = s.recall(
                a.get("query", ""), scope=scope, inherit=inherit, kinds=a.get("kinds"),
                tags=a.get("tags"), k=_clamp_int(a.get("k", 8), 1, MAX_K),
                budget_tokens=budget, defer_budget=True, touch=False, rest=rest, **window,
            )
            kept = {m.id for m in s.abstain_weak(a.get("query", ""), mems + rest, scope=scope,
                                                 inherit=inherit, **window)}
            mems = [self._hide_successor(m) for m in mems if m.id in kept]
            more = [self._hide_successor(m) for m in rest if m.id in kept]
            if window["as_of"] is None:
                decisions.mark_results(s, mems + more)
            if detail == "index":
                return index_reply(mems, more, budget_tokens=budget)
            allowed = self._scope_ok if self._restricted() else None
            text, shown, omitted = _pack_rows(mems, detail="full", budget_tokens=budget, store=s, allowed=allowed)
            data = {"memories": shown, "cost": recall_cost(text, shown, more, omitted=omitted)}
            if omitted:
                data["omitted"] = len(omitted)
            return text, data
        if name == "memory_get":
            ids = a.get("ids")
            if isinstance(ids, str):
                ids = [ids]
            if not isinstance(ids, (list, tuple)) or not ids:
                raise ValueError("memory_get needs ids: a list of memory ids")
            if len(ids) > MAX_K:
                raise ValueError(f"memory_get accepts up to {MAX_K} ids per call. Split the list into batches.")
            ids = list(dict.fromkeys(str(i) for i in ids))
            found, missing = {}, []
            default_sc = self._scope({}) if not self._restricted() else None
            for mid in ids:
                m = s.resolve_uri(mid, default_scope=default_sc, allowed=self._scope_ok)
                if m is None or m.deleted_at is not None or not self._scope_ok(m.scope):
                    missing.append(mid)  # unreadable is reported like absent: no existence oracle
                else:
                    found[m.id] = self._hide_successor(m)
            suffix = f"\nnot found: {', '.join(_clip(i, 64) for i in missing)}" if missing else ""
            allowed = self._scope_ok if self._restricted() else None
            decisions.mark_results(s, found.values())
            text, shown, omitted = _pack_rows(list(found.values()), detail="get", suffix=suffix,
                                              missing=missing, store=s, allowed=allowed)
            if omitted and not shown:
                raise ValueError("No record fits this memory_get reply. Split the list or use teresis get with the id.")
            data = {"memories": shown, "missing": missing}
            if omitted:
                data["remaining_ids"] = list(omitted)
                data["omitted"] = len(omitted)
                text += f"\n... [{len(omitted)} more; fetch remaining_ids with memory_get]"
            data["cost"] = recall_cost(text, shown, omitted=omitted)
            return f"{text}\n~{data['cost']['shown_tokens']:,} tokens shown", data
        if name == "memory_timeline":
            ref = str(a.get("id") or "").strip()
            if not ref:
                raise ValueError("memory_timeline needs an id or memory:// URI")
            before = _clamp_int(a.get("before", 3), 0, 20)
            after = _clamp_int(a.get("after", 3), 0, 20)
            anchor = s.resolve_uri(ref, allowed=self._scope_ok)
            if anchor is None or anchor.deleted_at is not None or not self._scope_ok(anchor.scope):
                return "No matching memory in scope.", {"memories": [], "anchor_id": None}
            mems = s.timeline(anchor.id, before=before, after=after, allowed=self._scope_ok)
            if not mems:
                return "No matching memory in scope.", {"memories": [], "anchor_id": None}
            mems = [self._hide_successor(m) for m in mems]
            decisions.mark_results(s, mems)
            allowed = self._scope_ok if self._restricted() else None
            return _fmt(mems), {**_memory_results(mems, store=s, allowed=allowed), "anchor_id": anchor.id}
        if name == "memory_blocks":
            from .blocks import clean_scope

            if a.keys() - _ARG_NAMES[name]:
                raise ValueError("unexpected argument to memory_blocks")
            if "scope" in a:
                a = {**a, "scope": clean_scope(a["scope"])}
            action = a.get("action", "list")
            if "expected_revision" in a and (not isinstance(a["expected_revision"], str)
                                             or not a["expected_revision"].strip()):
                raise ValueError("expected_revision must be a nonempty string")
            if "expect_new" in a and action not in ("set", "append"):
                raise ValueError("expect_new requires set or append")
            if "max_chars" in a and a["max_chars"] is None:
                raise ValueError("max_chars must be an integer")
            if action == "list":
                scope, inherit = self._guarded_read(a)
                blocks = s.list_blocks(scope, inherit=inherit, allowed=self._scope_ok)
                if not blocks:
                    return "No core blocks set yet.", {"blocks": []}
                text = "\n".join(
                    f"[{_rendering.prompt_label(b['name'])}] ({_rendering.prompt_label(b['scope'])},"
                    f" {b['chars']}/{b['max_chars']} chars, ~{b['tokens']} tok) {b['content']}"
                    for b in blocks
                )
                return text, {"blocks": blocks}
            bname = a.get("name")
            if not isinstance(bname, str) or not bname.strip():
                raise ValueError(f"memory_blocks action={action!r} needs name")
            sc = a["scope"] if "scope" in a else clean_scope(self.write_scope)
            if action == "get":
                self._require_scopes(sc)
                b = s.get_block(bname, scope=sc, allowed=self._scope_ok)
                if b is None:
                    return f"Block '{bname}' not found.", {"block": None}
                return (f"[{_rendering.prompt_label(b['name'])}] ({b['chars']}/{b['max_chars']} chars,"
                        f" ~{b['tokens']} tok, revision {b['revision']})\n{b['content']}", {"block": b})
            if action in ("set", "append"):
                self._require_scopes(sc)
                meta = {"origin": "assistant-tool", "trust": "assistant"}
                agent = self._agent(a)
                if agent:
                    meta["agent"] = agent
                if self.client:
                    meta["client"] = self.client
                b = s.set_block(
                    bname, a.get("content"), scope=sc, allowed=self._block_write_ok,
                    max_chars=a.get("max_chars"), expected_revision=a.get("expected_revision"),
                    expect_new=a.get("expect_new", False), append=(action == "append"),
                    source=f"agent:{agent}" if agent else "assistant:block",
                    meta=meta,
                )
                return f"{b['status']} block '{b['name']}' ({b['chars']}/{b['max_chars']} chars, ~{b['tokens']} tok)", {"block": b}
            if action == "delete":
                self._require_scopes(sc)
                n = s.delete_block(bname, scope=sc, allowed=self._block_write_ok,
                                   expected_revision=a.get("expected_revision"))
                return f"deleted {n} block{'s' if n != 1 else ''}", {"deleted": n}
            raise ValueError(f"unknown memory_blocks action {action!r}")
        if name == "memory_graph":
            scope, inherit = self._guarded_read({"scope": a.get("scope")})
            limit = _clamp_int(a.get("limit", 25), 1, MAX_LIMIT)
            q = (a.get("query") or "").strip().lower()
            scope_sql, sparams = s._scope_filter(scope, inherit)
            active, aparams = s._active_sql("m")
            explicit_expr = "max(me.explicit)" if s._link_explicit else "0"
            if q:
                like = f"%{q}%"
                ent_rows = s._q(
                    f"SELECT e.key, e.name, e.kind, {explicit_expr} AS explicit, count(me.memory_id) AS memories"
                    " FROM entities e JOIN memory_entities me ON me.entity_key=e.key"
                    f" JOIN memories m ON m.id=me.memory_id WHERE {active} AND {scope_sql}"
                    " AND (lower(e.name) LIKE ? OR lower(e.key) LIKE ? OR lower(m.content) LIKE ?)"
                    " GROUP BY e.key ORDER BY memories DESC, e.key LIMIT ?",
                    [*aparams, *sparams, like, like, like, limit],
                )
            else:
                ent_rows = s._q(
                    f"SELECT e.key, e.name, e.kind, {explicit_expr} AS explicit, count(me.memory_id) AS memories"
                    " FROM entities e JOIN memory_entities me ON me.entity_key=e.key"
                    f" JOIN memories m ON m.id=me.memory_id WHERE {active} AND {scope_sql}"
                    " GROUP BY e.key ORDER BY memories DESC, e.key LIMIT ?",
                    [*aparams, *sparams, limit],
                )
            entities = [dict(r) for r in ent_rows]
            rels = s.relations(scope, inherit=inherit, limit=500 if q else limit)
            if q:
                rels = [r for r in rels if q in f"{r['subject']} {r['predicate']} {r['object']}".lower()][:limit]
            lines = []
            if entities:
                lines.append("Entities: " + ", ".join(
                    f"{_rendering.prompt_label(e['name'])} ({e['memories']})" for e in entities[:15]))
            if rels:
                lines.append("Relations:")
                lines.extend(
                    f"- {_rendering.prompt_label(r['subject'])} --{_rendering.prompt_label(r['predicate'])}-->"
                    f" {_rendering.prompt_label(r['object'])} (id {_rendering.prompt_label(r['evidence_id'])})"
                    for r in rels[:15])
            return ("\n".join(lines) or "No entities or relations in scope."), {"entities": entities, "relations": rels}
        if name == "memory_context":
            scope, inherit = self._guarded_read(a)
            budget = _clamp_int(a.get("budget_tokens", 1200), 1, MAX_BUDGET_TOKENS)
            refs = [] if a.get("include_references") else None
            block = s.context(scope, query=a.get("query", ""), budget_tokens=budget, inherit=inherit,
                              include_background=a.get("include_background", True), references=refs,
                              profile_user_scope=self.profile_user_scope, touch=self.touch and not self.client)
            return block or "No memories fit this context.", _rendering.context_data(block, budget, refs)
        if name == "memory_update":
            changes = {k: a[k] for k in ("importance", "pinned", "tags") if k in a}
            if "importance" in changes:
                changes["importance"] = _importance(changes["importance"])
            cur = s.get(a["id"]) if a.get("content") else None
            same_text = cur is not None and str(a["content"]).strip() == _lessons.summary(
                cur.content, cur.kind, cur.meta)
            if a.get("content") and not same_text:  # the new version is written by this agent
                changes["meta"] = {"origin": "assistant-tool", "trust": "assistant"}
                changes["meta"]["agent"] = self._agent(a)  # None clears an older version's agent
                if self.client:
                    changes["meta"]["client"] = self.client
                elif cur is not None and (cur.meta or {}).get("client"):
                    changes["meta"]["client"] = None  # not written through that client's launch
            r = s.update(a["id"], a.get("content"), expected_revision=_opt_str(a.get("expected_revision")),
                         **changes)
            return f"{r.status}: {r.id}", r.to_dict()
        if name == "memory_forget":
            if "query" in a:
                return self._forget_by_query(a)
            n = s.forget(a.get("id"), scope=a.get("scope"), key=a.get("key"), hard=a.get("hard", True),
                         expected_revision=_opt_str(a.get("expected_revision")), allowed=self._write_ok)
            return f"forgot {n} memor{'y' if n == 1 else 'ies'}", {"forgotten": n}
        if name == "memory_history":
            if a.get("scope") and a.get("key"):
                return self._key_history(a["scope"], a["key"])
            mems = s.history(a.get("id"), scope=a.get("scope"), key=a.get("key"), allowed=self._scope_ok)
            mems = [self._hide_successor(m) for m in mems]
            decisions.mark_results(s, mems)
            allowed = self._scope_ok if self._restricted() else None
            return _fmt(mems), _memory_results(mems, "versions", store=s, allowed=allowed)
        if name == "memory_why":
            ids = [str(i) for i in (a.get("ids") or [])] + ([str(a["id"])] if a.get("id") else [])
            if not ids:
                raise ValueError("memory_why needs an id")
            guard = self._scope_ok if self._restricted() or not self.local_import_paths else None
            return why_reply(s, [("", ids)], allowed=guard,
                             include_import_path=self.local_import_paths and not self.client and not self.scope_guard)
        if name == "memory_feedback":
            for f in ("agent", "session"):
                if f in a and not isinstance(a[f], str):
                    raise ValueError(f"memory_feedback {f} must be a string")
            if "helpful" not in a and not a.get("outcome"):
                raise ValueError("memory_feedback needs helpful or outcome")
            agent, session = self.reporter() if self.reporter else (None, None)
            if self.client and a.get("outcome") == "wrong_here":
                agent = self.client
            r = s.feedback(a["id"], a.get("helpful", a.get("outcome") == "helped"), by=self._agent(a),
                           outcome=a.get("outcome"), agent=agent, session=session, where=self.write_scope,
                           trusted_by=False)
            return f"importance now {r['importance']}" + (" (flagged for review)" if r["flagged"] else ""), r
        if name == "memory_dream":
            scope = a.get("scope") or None
            self._require_scopes(scope)
            days = a.get("days", dream.DEFAULT_DAYS)
            if type(days) is not int or days < 1:
                raise ValueError("days must be a positive integer")
            data = dream.digest(s, scope=scope, days=days, allowed=self._scope_ok if self._restricted() else None,
                                limit=_clamp_int(a.get("limit", dream.DEFAULT_LIMIT), 1, MAX_LIMIT))
            omitted = {}
            for section in dream.SECTIONS:
                kept, used = [], 0
                for item in data[section]:
                    for row in (item["older"], item["newer"]) if "older" in item else (item,):
                        row["content"] = _clip(row["content"])
                    used += len(json.dumps(item, ensure_ascii=False))
                    if used > (MAX_TOOL_OUTPUT_CHARS - 1000) // len(dream.SECTIONS):
                        break
                    kept.append(item)
                if len(kept) < len(data[section]):
                    omitted[section] = len(data[section]) - len(kept)
                data[section] = kept
            if omitted:
                data["omitted"] = omitted
            return dream.format_text(data), data
        if name == "memory_conflicts":
            limit = _clamp_int(a.get("limit", 20), 1, MAX_LIMIT)
            if a.get("scope"):
                self._require_scopes(a["scope"])
                pairs = s.conflicts(a["scope"], limit=limit)
            elif self._restricted():
                pairs = s.conflicts(None, limit=limit, allowed=self._scope_ok)
            else:
                pairs = s.conflicts(None, limit=limit)
            if not pairs:
                return "No likely conflicts.", {"conflicts": []}
            shown, used = [], 32  # {"conflicts": [], "more": N}
            allowed = self._scope_ok if self._restricted() else None
            for p in pairs:
                pair = {}
                for k, v in p.items():
                    if isinstance(v, dict):
                        d = {**v, "content": _clip(v.get("content", ""))}
                        if isinstance(d.get("meta"), dict):
                            d["meta"] = dict(d["meta"])
                        _sanitize_restricted_dict(d, s, allowed)
                        pair[k] = d
                    else:
                        pair[k] = v
                size = len(json.dumps(pair))
                if size + 32 > MAX_TOOL_OUTPUT_CHARS:
                    for side in ("newer", "older"):
                        row = pair.get(side)
                        if isinstance(row, dict) and isinstance(row.get("meta"), dict) and "lesson" in row["meta"]:
                            row["meta"].pop("lesson", None)
                            row["lesson_omitted"] = True
                    size = len(json.dumps(pair))
                if used + size + (2 if shown else 0) > MAX_TOOL_OUTPUT_CHARS:
                    break
                used += size + (2 if shown else 0)
                shown.append(pair)
            text = "\n".join(f"{p['similarity']:.2f}  [{p['newer']['id']}] {p['newer']['content']}\n"
                             f"      vs [{p['older']['id']}] {p['older']['content']}" for p in shown)
            more = len(pairs) - len(shown)
            if len(text) > MAX_TOOL_OUTPUT_CHARS:
                text = text[:MAX_TOOL_OUTPUT_CHARS] + f"\n... [truncated, {len(pairs)} pairs; lower the limit]"
            if more:
                text += f"\n... [{more} more pair{'s' if more > 1 else ''} not shown; lower the limit]"
            data: dict[str, Any] = {"conflicts": shown}
            if more:
                data["more"] = more
            return text, data
        if name == "memory_stats":
            st = s.stats(self._scope_ok if self._restricted() else None)
            return json.dumps(st, indent=2), st
        if name == "memory_sessions":
            return self._sessions(a)
        raise UnknownTool(name)

    _SESSION_SHOW_CHARS = 4000

    def _refresh_sessions(self, a: dict) -> None:
        """Re-index opted-in homes before a session read; a denied call never triggers it."""
        from . import sessions

        if a.get("op") not in ("search", "recall", "show", "recent") or a.keys() - _ARG_NAMES["memory_sessions"]:
            return
        if a.get("op") == "show":
            match = sessions._REF.match(str(a.get("ref") or "").strip())
            target = match.group(1) if match else None
        else:
            target = _opt_str(a.get("harness"))
        wanted = [target] if target in sessions.HARNESSES else list(sessions.HARNESSES)
        with self.store._snapshot():
            allowed = any(self._scope_ok(f"sessions/{h}") for h in wanted)
        if allowed:
            sessions.refresh(self.store)

    def _sessions(self, a: dict) -> tuple[str, Any]:
        from . import sessions

        if a.keys() - _ARG_NAMES["memory_sessions"]:
            raise ValueError("unexpected argument to memory_sessions")
        op = a.get("op")
        if op not in ("search", "recall", "show", "recent"):
            raise ValueError("memory_sessions op must be search, recall, show or recent")
        can_read = self._scope_ok
        if "cursor" in a and op != "recall":
            raise ValueError("cursor is only for session recall")
        if not any(can_read(f"sessions/{h}") for h in sessions.HARNESSES):
            return ("no read grant covers past sessions; the owner grants one with "
                    "`teresis clients grant <client> sessions`", {"sessions": [], "denied": True})
        limit = _clamp_int(a.get("limit", 8), 1, 20)
        common = {"harness": _opt_str(a.get("harness")), "project": _opt_str(a.get("project")),
                  "limit": limit, "can_read": can_read}
        if op == "recall":
            from . import session_recall

            return session_recall.recall(self.store, a.get("query"), since=a.get("since"), until=a.get("until"),
                                         cursor=a.get("cursor"),
                                         budget_tokens=_clamp_int(a.get("budget_tokens", 1200), 1, MAX_BUDGET_TOKENS),
                                         **common)
        if op == "search":
            hits = sessions.search(self.store, str(a.get("query") or ""),
                                   since=a.get("since"), until=a.get("until"), **common)
            text = "\n\n".join(
                f"{h['at'] or '?'} · {h['harness']} · {Path(h['project']).name if h['project'] else '?'}"
                f" ({h['role']})\n{h['snippet']}\n{h['ref']}" for h in hits)
            return text or "No past session messages match.", {"sessions": hits}
        if op == "recent":
            rows = sessions.recent(self.store, **common)
            text = "\n".join(
                f"{r['ended_at'] and sessions._iso(r['ended_at']) or '?'} · {r['harness']} · "
                f"{Path(r['project']).name if r['project'] else '?'} · {r['messages']} msgs"
                f"  {r['title'] or ''}\n{r['ref']}" for r in rows)
            return text or "No past sessions indexed.", {"sessions": rows}
        data = sessions.show(self.store, str(a.get("ref") or ""), can_read=can_read,
                             before=_clamp_int(a.get("before", 3), 0, 10),
                             after=_clamp_int(a.get("after", 3), 0, 10))
        if not data["messages"]:
            return "No messages in that range.", data
        base_ref = f"session://{data['session']['harness']}/{data['session']['session_id']}"
        msgs = data["messages"]
        try:  # the ref's seq always gets room first, then neighbours while budget remains
            focus = next(i for i, m in enumerate(msgs)
                         if m["seq"] == sessions._parse_ref(str(a.get("ref")))[2])
        except StopIteration:
            focus = 0
        order = [focus] + [j for d in range(1, len(msgs))
                           for j in (focus + d, focus - d) if 0 <= j < len(msgs)]
        picked, texts, used = [], {}, 0
        for j in order:
            room = self._SESSION_SHOW_CHARS - used
            m = msgs[j]
            if room <= 0:
                break
            shown_text = m["text"] if len(m["text"]) <= room else m["text"][:room]
            picked.append(j)
            texts[j] = shown_text
            used += len(shown_text)
            if len(m["text"]) > room:
                break
        picked.sort()
        lines = [f"#{msgs[j]['seq']} {msgs[j]['role']} {msgs[j]['at'] or ''}\n{texts[j]}" +
                 (f" … [cut; full text: teresis sessions show {base_ref}#{msgs[j]['seq']} --before 0]"
                  if len(msgs[j]["text"]) > len(texts[j]) else "")
                 for j in picked]
        shown = [{**msgs[j], "text": texts[j]} for j in picked]
        data["messages"] = shown
        text = "\n\n".join(lines)
        data["more_before"] = data["more_before"] or any(m["seq"] < shown[0]["seq"] for m in msgs)
        later = [m for m in msgs if m["seq"] > shown[-1]["seq"]]
        data["more_after"] = data["more_after"] or bool(later)
        if data["more_after"]:
            next_ref = f"{base_ref}#{later[0]['seq']}" if later else data["next_ref"]
            data["next_ref"] = next_ref
            text += f"\n... [more; continue with ref {next_ref} and before=0]"
        return text, data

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
