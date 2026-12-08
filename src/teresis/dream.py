"""Read-only maintenance proposals for a memory store."""

from __future__ import annotations

import shlex
from collections import defaultdict
from typing import Any, Callable, Sequence

from . import provenance, review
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


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    return {field: row[field] for field in ("id", "scope", "content")}


def _duplicates(rows: list[dict[str, Any]], limit: int,
                command: Callable[..., str]) -> list[dict[str, Any]]:
    postings: dict[tuple[str, str], list[int]] = defaultdict(list)
    sequences = [term_seq(row["content"]) for row in rows]
    terms = [set(seq) for seq in sequences]
    found = []
    for i, row in enumerate(rows):
        scope = row["scope"]
        matches = {j for term in terms[i] for j in postings[(scope, term)]}
        for j in sorted(matches):
            newer = rows[j]
            if row["key"] != newer["key"] or row["kind"] != newer["kind"]:
                continue
            similarity = jaccard(terms[i], terms[j])
            if (similarity >= 0.9 and same_order(sequences[i], sequences[j])
                    and review.same_claim(row["content"], newer["content"])):
                found.append({"older": _summary(row), "newer": _summary(newer),
                              "similarity": round(similarity, 3),
                              "next_command": command("forget", "--", row["id"])})
                if len(found) == limit:
                    return found
        for term in terms[i]:
            postings[(scope, term)].append(i)
    return found


def digest(store: MemoryStore, *, scope: str | Sequence[str] | None = None,
           allowed: Callable[[str], bool] | None = None, days: int = DEFAULT_DAYS,
           limit: int = DEFAULT_LIMIT, db: str | None = None) -> dict[str, Any]:
    """Collect proposals across exact scopes, newest first within review and history."""
    if days < 1 or limit < 1:
        raise ValueError("days and limit must be positive integers")

    def command(subcommand: str, *args: str) -> str:
        parts = ["teresis", subcommand]
        if db is not None:
            parts.append(f"--db={db}")
        return shlex.join([*parts, *args])

    with store._snapshot():
        now = store.clock()
        rows = [r for r in store.export(scope=scope) if allowed is None or allowed(r["scope"])]
        pairs = store.conflicts(scope, limit=limit, allowed=allowed)

    rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
    active = [r for r in rows if review.is_active(r, now)]
    pending = [r for r in active if provenance.needs_review(r["kind"], r["meta"], r["source"])]
    candidates = [
        {**review.describe(r, now), "sightings": r["meta"].get("seen") or [],
         "corroborated": review.corroborated(r["meta"]),
         "next_command": command("review", "promote", "--", r["id"])}
        for r in pending[:limit]
    ]
    duplicates = _duplicates([r for r in active if r["kind"] != "episode"], limit, command)
    conflicts = [
        {"older": _summary(pair["older"]), "newer": _summary(pair["newer"]),
         "similarity": pair["similarity"],
         "next_command": command("get", "--", pair["older"]["id"], pair["newer"]["id"])}
        for pair in pairs
    ]
    by_id = {r["id"]: r for r in rows}
    changes = []
    for old in rows:
        changed_at = old["superseded_at"]
        if not old["key"] or changed_at is None or not 0 <= (now - changed_at) / DAY <= days:
            continue
        new = by_id.get(old["superseded_by"])
        if (new is None or (old["scope"], old["key"]) != (new["scope"], new["key"])
                or old["content"] == new["content"] or old["deleted_at"] or new["deleted_at"]):
            continue
        changes.append({"older": _summary(old), "newer": _summary(new), "key": old["key"],
                        "changed_at": changed_at,
                        "next_command": command("history", f'--scope={old["scope"]}', f'--key={old["key"]}')})
    changes.sort(key=lambda item: (-item["changed_at"], item["older"]["id"]))
    return {"days": days, "candidates": candidates, "duplicates": duplicates,
            "conflicts": conflicts, "changes": changes[:limit]}


def format_text(report: dict[str, Any]) -> str:
    lines = []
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
