"""Read-only maintenance proposals for a memory store."""

from __future__ import annotations

import json
import shlex
import sqlite3
import sys
from collections import Counter, defaultdict
from itertools import islice
from typing import Any, Callable, Sequence

from . import lessons, review
from .store import DAY, MemoryStore
from .text import jaccard, same_order, term_seq

DEFAULT_DAYS = 7
DEFAULT_LIMIT = 20
SECTIONS = {
    "candidates": "Awaiting review",
    "duplicates": "Likely duplicates",
    "conflicts": "Likely contradictions",
    "changes": "Recently changed facts",
}


def _summary(row: sqlite3.Row | dict[str, Any], prefix: str = "") -> dict[str, Any]:
    content = row[prefix + "content"]
    # Conflict pairs already have compact content. SQL rows still carry the search projection.
    if isinstance(row, sqlite3.Row) and (kind := row[prefix + "kind"]) in ("lesson", "candidate"):
        content = lessons.summary(content, kind, json.loads(row[prefix + "meta"] or "{}"))
    return {"id": row[prefix + "id"], "scope": row["scope"], "content": content}


def _duplicates(rows: list[sqlite3.Row], limit: int,
                command: Callable[..., str]) -> list[dict[str, Any]]:
    def group(row: sqlite3.Row) -> tuple[str, str, str | None]:
        return row["scope"], row["kind"], row["key"]

    counts = Counter(map(group, rows))
    rows = [row for row in rows if counts[group(row)] > 1]
    postings: dict[tuple[str, str, str | None, frozenset[str], str], dict[int, list[int]]] = defaultdict(dict)
    sequences = [term_seq(row["content"]) for row in rows]
    terms = [set(seq) for seq in sequences]
    frequency = Counter(term for words in terms for term in words)
    found = []
    for i, row in enumerate(rows):
        # At 90% Jaccard at most one tenth of either set can be missing from the
        # other. Their first common term in rarest-first order must be in both prefixes.
        prefix = sorted(terms[i], key=lambda t: (frequency[t], t))[:len(terms[i]) // 10 + 1]
        slot = (*group(row), review.numbered_terms(terms[i]))
        size = len(terms[i])
        matches = set()
        for pos, term in enumerate(prefix):
            by_size = postings[(*slot, term)]
            for other, indices in by_size.items():
                # At the first shared term, at most size-pos terms can overlap.
                # Jaccard >= 9/10 requires 19 * overlap >= 9 * (size + other).
                if 19 * min(size - pos, other) >= 9 * (size + other):
                    matches.update(indices)
            by_size.setdefault(size, []).append(i)
        for j in sorted(matches):
            newer = rows[j]
            similarity = jaccard(terms[i], terms[j])
            if (similarity >= 0.9 and same_order(sequences[i], sequences[j])
                    and review.same_claim(row["content"], newer["content"])):
                found.append({"older": _summary(row), "newer": _summary(newer),
                              "similarity": round(similarity, 3),
                              "next_command": command("forget", "--", row["id"])})
                if len(found) == limit:
                    return found
    return found


def digest(store: MemoryStore, *, scope: str | Sequence[str] | None = None,
           allowed: Callable[[str], bool] | None = None, days: int = DEFAULT_DAYS,
           limit: int = DEFAULT_LIMIT, owner: bool = False) -> dict[str, Any]:
    """Collect proposals across exact scopes, newest first within review and history."""
    if days < 1 or limit < 1:
        raise ValueError("days and limit must be positive integers")
    limit = min(limit, sys.maxsize)

    db = str(store.path)
    if db != ":memory:":
        db = str(store.path.resolve())

    def command(subcommand: str, *args: str) -> str:
        return shlex.join(["teresis", subcommand, "--db", db, *args])

    with store._snapshot():
        active, active_params = store._active_sql()
        now, = active_params
        since = now - min(days, sys.float_info.max) * DAY
        scope_sql, params = review.scope_filter(store, scope, allowed)
        rows = store._q(
            "SELECT id, scope, kind, key, content, source, meta, created_at, expires_at FROM memories m"
            f" WHERE {active} AND m.kind != 'episode' AND {scope_sql}"
            " ORDER BY m.created_at DESC, m.id DESC", [*active_params, *params],
        )
        changes = store._q(
            "SELECT m.id, m.scope, m.key, m.kind, m.meta, m.content, m.superseded_at,"
            " n.id AS new_id, n.kind AS new_kind, n.meta AS new_meta, n.content AS new_content"
            " FROM memories m JOIN memories n ON m.superseded_by=n.id AND m.scope=n.scope AND m.key=n.key"
            f" WHERE {scope_sql} AND m.key != '' AND m.content != n.content"
            " AND m.deleted_at IS NULL AND n.deleted_at IS NULL AND m.superseded_at BETWEEN ? AND ?"
            " ORDER BY m.superseded_at DESC, m.id LIMIT ?", [*params, since, now, limit],
        )
        pairs = store.conflicts(scope, limit=limit, allowed=allowed)
        proposals = []
        if owner and allowed is None:
            from .learning import evidence
            if evidence.installed(store._conn):
                for row in store._conn.execute(
                    "SELECT g.id,g.scope,g.outcome,v.id AS proposal,v.family,v.facet FROM goals g "
                    "JOIN learn_versions v ON v.goal=g.id AND v.revision=g.revision "
                    "WHERE v.status='tested' AND g.status='active' AND g.learning=1 ORDER BY v.created DESC"):
                    if scope and row["scope"] not in ([scope] if isinstance(scope, str) else scope):
                        continue
                    if evidence.sources(store.project(row["scope"]), row["proposal"]):
                        proposals.append(dict(row, next_command=command("goal", "review", row["id"], "-s", row["scope"])))
                    if len(proposals) >= limit:
                        break

    candidates = [
        {**review.describe(r, now), "sightings": r["meta"].get("seen") or [],
         "corroborated": review.corroborated(r["meta"]),
         "next_command": command("review", "promote", "--", r["id"])}
        for r in islice(review.pending(rows), limit)
    ]
    duplicates = _duplicates(rows, limit, command)
    conflicts = [
        {"older": _summary(pair["older"]), "newer": _summary(pair["newer"]),
         "similarity": pair["similarity"],
         "next_command": command("get", "--", pair["older"]["id"], pair["newer"]["id"])}
        for pair in pairs
    ]
    recent = [
        {"older": _summary(r), "newer": _summary(r, "new_"),
         "key": r["key"], "changed_at": r["superseded_at"],
         "next_command": command("history", f'--scope={r["scope"]}', f'--key={r["key"]}')}
        for r in changes
    ]
    return {**({"goals": proposals} if proposals else {}), "days": days, "candidates": candidates, "duplicates": duplicates,
            "conflicts": conflicts, "changes": recent}


def format_text(report: dict[str, Any]) -> str:
    lines = []
    if report.get("goals"):
        lines.append("Goal lessons awaiting review")
        for item in report["goals"]:
            lines.append(f'  [{item["scope"]}] {item["outcome"]} · {item["family"]} · {item["facet"]}')
            lines.append(f'    {item["next_command"]}')
    for section, label in SECTIONS.items():
        header = f'{label} (last {report["days"]} days)' if section == "changes" else label
        lines.append(header)
        if not report[section]:
            lines.append("  None.")
        for item in report[section]:
            if section == "candidates":
                lines.append(f'  [{item["scope"]}] {item["id"]} {item["content"]}')
                lines.append(f'    {len(item["sightings"])} sightings across {item["sessions"]} sessions'
                             f' and {item["days"]} days'
                             + (" (corroborated)" if item["corroborated"] else ""))
                for sighting in item["sightings"]:
                    lines.append(f'      {sighting.get("d") or "Unknown date"}'
                                 f' · {sighting.get("s") or "unknown session"}')
            else:
                older, newer = item["older"], item["newer"]
                key = f' {item["key"]}' if section == "changes" else ""
                lines.append(f'  [{older["scope"]}]{key} {older["id"]} {older["content"]}')
                relation = "->" if section == "changes" else "vs"
                lines.append(f'    {relation} {newer["id"]} {newer["content"]}')
            lines.append(f'    Suggested: {item["next_command"]}')
        if omitted := report.get("omitted", {}).get(section):
            lines.append(f"  {omitted} more proposals omitted from this reply.")
    return "\n".join(lines)
