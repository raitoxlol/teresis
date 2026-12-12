"""Receipts: where a memory came from, who said it, and what it replaced.

``memory_why`` / ``teresis why`` answer "why do you know this" with a receipt per id:
origin and trust, platform/profile/author of the write, status, and the versions it
replaced. Core module, zero dependencies.
"""

from __future__ import annotations

from typing import Any

from . import decisions, lessons
from . import provenance as P
from . import rendering as _rendering
from .citation import citation
from .review import day_of

_SAID = {
    P.USER_TYPED: "you said this",
    P.USER_TOOL: "saved from the command line",
    P.ASSISTANT_TOOL: "the assistant saved this",
    P.ASSISTANT_TURN: "reported by the assistant",
    P.TOOL_RESULT: "observed tool output",
    P.IMPORT: "imported from Hermes memory files",
    P.AUTO_CANDIDATE: "picked up automatically from conversation",
    P.SYSTEM_TURN: "from an automated turn, not typed by a person",
    P.LEGACY: "saved before sources were tracked",
}


def receipt(store, memory_id: str, allowed=None, *, include_import_path=False) -> dict[str, Any] | None:
    """One receipt for ``memory_id``, or None when the id does not exist (or, with ``allowed``,
    a scope predicate, when the caller may not read it). Replaced versions it may not read are left out."""
    m = store.get(memory_id)
    if m is None or (allowed is not None and not allowed(m.scope)):
        return None
    if m.source == "hermes:native-dialogue":
        m = store.resolve_uri(memory_id, allowed=allowed)
        if m is None:
            return None
    meta = m.meta or {}
    origin = P.effective_origin(meta, m.source, m.kind)
    show_path = allowed is None or (include_import_path and origin == P.IMPORT
                                    and m.source in ("hermes:import:MEMORY.md", "hermes:import:USER.md"))
    if m.deleted_at is not None:
        status = "forgotten"
    elif m.superseded_by:
        status = "superseded"
    elif m.expires_at is not None and m.expires_at <= store._read_time():
        status = "expired"
    elif P.is_candidate(m.kind):
        status = "candidate"
    elif decisions.support(store, m.id) is False:
        status = "needs_recheck"
    else:
        status = "current"
    succ_id = m.superseded_by
    if succ_id and allowed is not None:
        succ = store.get(succ_id)
        if succ is None or not allowed(succ.scope):
            succ_id = None
    chain = store.history(memory_id, allowed=allowed)
    pos = next((i for i, v in enumerate(chain) if v.id == m.id), 0)
    earlier = [v for v in chain[:pos] if v.id != m.id][-3:]
    replaced = [{"id": v.id, "content": lessons.summary(v.content, v.kind, v.meta),
                 "created": day_of(v.created_at),
                 "until": day_of(v.superseded_at) if v.superseded_at is not None else None} for v in earlier]
    stale: list[dict[str, Any]] = []
    stale_whole = False
    if m.kind == "episode" and status == "current":
        # Past conversation checked the way the packet builder checks it, against the keyed facts
        # this caller may read from the episode's scope chain and the user scope.
        from . import stale as _stale
        from .store import scope_chain

        scopes = [s for s in dict.fromkeys([*scope_chain(m.scope), "user"]) if allowed is None or allowed(s)]
        verdict = _stale.check(store, m, scopes, inherit=False)
        if verdict:
            stale = [s.to_dict() for s in verdict.spans]
            stale_whole = verdict.whole
    return {
        "id": m.id,
        "content": lessons.summary(m.content, m.kind, m.meta),
        "kind": m.kind,
        "key": m.key,
        "scope": m.scope,
        "origin": origin,
        "trust": P.trust_of(origin),
        "peer_origin": meta.get("peer_origin") or None,
        "peer_trust": meta.get("peer_trust") or None,
        "said": _SAID.get(origin, _SAID[P.LEGACY]),
        "source": m.source,
        "platform": meta.get("platform") or None,
        "profile": meta.get("profile") or None,
        "author": meta.get("author") or None,
        "agent": m.agent,
        "source_file": (meta.get("source_file") or None) if show_path else None,
        "session_id": meta.get("session_id") or None,
        "citation": citation(m),
        "created": day_of(m.created_at),
        "status": status,
        "superseded_by": succ_id,
        "kept_via": meta.get("promoted_by") or None,
        "replaced": replaced,
        "stale": stale,
        "stale_whole": stale_whole,
    }


def _lines(r: dict[str, Any], injected: str = "") -> list[str]:
    lines = [f"[{_rendering.prompt_label(r['id'])}] {_rendering.prompt_text(r['content'])}"]
    kind = _rendering.prompt_label(r["kind"] + (f" {r['key']}" if r.get("key") else ""))
    status = r["status"] + (f" (replaced by {r['superseded_by']})" if r.get("superseded_by") else "")
    if r["status"] == "needs_recheck":
        status += " (supporting evidence no longer holds)"
    if r["status"] == "candidate":
        status += " (unreviewed, never injected)"
    lines.append(f"- {kind} in {_rendering.prompt_label(r['scope'])}; status: {status}")
    if injected:
        lines.append(f"- injected: {injected}")
    said = r["said"]
    if r.get("peer_origin"):
        # A sync merge clamped the writer's provenance to the import tier and kept the claim as
        # peer_origin/peer_trust (see sync._merge_meta). The claim is data, not proof: it says what
        # the writer asserted on the peer, never that anyone typed anything here. "imported from
        # Hermes memory files" would be wrong for such a row, so the clamp is named instead.
        claim = str(r["peer_origin"])
        if r.get("peer_trust") and r["peer_trust"] != P.trust_of(claim):
            claim += f" with {r['peer_trust']} trust"
        said = f"{r['trust']}-tier here; the peer claimed {claim} there"
    elif r.get("peer_trust"):
        # The origin passed the merge unclamped, but the writer asserted a trust this machine
        # does not grant (merge keeps it as data only when it diverges from the recomputed one).
        said += f"; the peer claimed {r['peer_trust']} trust"
    if r.get("platform"):
        said += f" on {r['platform']}"
    if r.get("author"):
        said += f" by {r['author']}"
    if r.get("agent"):
        said += f" (agent {r['agent']})"
    if r.get("source_file"):
        said += f" from {r['source_file']}"
    if r.get("profile"):
        said += f", profile {r['profile']}"
    lines.append(f"- source: {said}, {r['created']}")
    lines.append(f"- citation: {r['citation']}")
    if r.get("kept_via"):
        lines.append(f"- kept via: {r['kept_via']}")
    for v in r.get("replaced") or []:
        lines.append(f'- replaced: "{_rendering.prompt_text(v["content"])}"'
                     f' ({v["created"]} to {v["until"]})')
    for s in r.get("stale") or []:
        effect = "packets leave this excerpt out" if r.get("stale_whole") else "packets omit this sentence"
        lines.append(f'- stale: "{_rendering.prompt_text(s["span"])}":'
                     f' {_rendering.prompt_label(s["key"])} is {_rendering.prompt_text(s["value"])}'
                     f' since {s["at"]} '
                     f'(id {s["superseded_by"]}, {s["rule"]}); {effect}, the stored text is unchanged')
    return lines


def render(receipts: list[dict[str, Any]], missing: list[str], notes: dict[str, str] | None = None) -> str:
    """Human-readable receipts, one block each, separated by a blank line.

    ``notes`` maps an id to why the packet builder injected it (``evidence.injected_note``);
    it adds one text line and leaves the receipt keys unchanged.
    """
    if not receipts and not missing:
        return "No memories to explain."
    notes = notes or {}
    blocks = ["\n".join(_lines(r, notes.get(r["id"], ""))) for r in receipts]
    blocks += [f"[{i}] not found" for i in missing]
    return "\n\n".join(blocks)


def explain(store, ids: list[str], allowed=None, *, include_import_path=False) -> tuple[str, dict[str, Any]]:
    """Receipts for ``ids`` (de-duplicated, order kept) plus the rendered text."""
    seen: dict[str, None] = {}
    for i in ids:
        if i:
            seen[str(i)] = None
    receipts, missing = [], []
    for i in seen:
        r = receipt(store, i, allowed, include_import_path=include_import_path)
        (receipts if r else missing).append(r if r else i)
    return render(receipts, missing), {"receipts": receipts, "missing": missing}
