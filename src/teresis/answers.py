"""Local, read-only answers made of complete, cited records in caller-authorized scopes."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from itertools import combinations

from . import claims, evidence, lessons, provenance, rendering, secrets, text, threats
from .facts import ScopeFacts, safe_label
from .memory import Memory
from .store import _corrections, _pair


_FILLER = evidence.PREFETCH_WEAK | frozenset("""
    remember remembered recall tell know show find give saved stored memory memories everything
    information info details anything else things currently current recent latest near
    preferred favorite favourite usually prefer preference preferences project projects
""".split())
_REVIEW = "Possible conflict. The related records could not all fit."


def _terms(query):
    # A credential placeholder is never a search term.
    clean = re.sub(r"\[REDACTED:\w+\]", " ", secrets.redact_secrets(query)[0])
    return list(dict.fromkeys(t for t in text.tokens(clean) if len(t) >= 2 and t not in _FILLER))


def _project(view, m):
    if (m.retired or m.kind.casefold() in ("episode", "candidate", "capture") or not view.allows(m)
            or m.source in ("hermes:tool-receipt", "hermes:pre-compress")
            or "capture_id" in m.meta or "native_digest" in m.meta
            or not re.fullmatch(r"[\w./:@-]{1,128}", m.id)
            or any(safe_label(value, size) != value
                   for value, size in ((m.scope, 256), (m.kind, 40), (m.key or "", 96)))):
        return None
    summary = lessons.summary(m.content, m.kind, m.meta)
    if lessons.SEARCH_PROJECTION in m.meta and summary == m.content:
        return None  # a malformed projection cannot be separated from its private suffix
    if m.kind == "lesson" and summary == m.content:
        fields = lessons.fields(m.kind, m.meta)
        suffix = lessons.search_content("", fields)
        if (m.meta.get("lesson") and not fields) or (suffix and summary.endswith(suffix)):
            return None  # a legacy import might be missing its marker
    body = secrets.redact_secrets(rendering.prompt_text(summary))[0]
    if not body or provenance.wrapper_shaped(body) or threats.first_threat(body, full=True):
        return None
    return replace(m, content=body, tags=[])


def _relevant(query, terms, m):
    # Tags and the lesson search suffix can retrieve a row but cannot justify citing it.
    visible = m.content + " " + (m.key or "")
    words = text.tokens(visible) + text.tokens(re.sub(r"[._/-]", " ", m.key or ""))
    matches = sum(any(evidence.term_covers(q, w) for w in words) for q in terms)
    return matches >= min(2, len(terms)) and not evidence.other_entity(query, visible)


def _links(m):
    raw = m.meta.get("conflicts_with")
    if isinstance(raw, str):
        return (raw,)
    return tuple(mid for mid in raw if isinstance(mid, str)) if isinstance(raw, list) else ()


def _slot(m):
    if m.key:
        return ("key", m.key), m.content.casefold()
    # Only a single positive value in otherwise identical wording. A project may
    # use several databases or hosts, and similar wording alone proves nothing.
    claim = claims.parse_single_slot(m.content)
    if not claim or claim.polarity or claim.attribute in ("database", "host"):
        return None, None
    _, match = claims._slot_match(m.content)
    return (claim.attribute, m.content[:match.start(1)], m.content[match.end(1):]), claim.value


def _peers(store, direct):
    """Find candidates even when the question names just one competing value.

    Conflict links may point either way. A prefix can locate a different value
    of a parsed slot, but only a full slot comparison can admit that record.
    """
    active, active_params = store._active_sql()
    for scope in dict.fromkeys(m.scope for m in direct.values()):
        local = [m for m in direct.values() if m.scope == scope]
        links = [mid for m in local for mid in _links(m)]
        keys = [m.key for m in local if m.key]
        prefixes = {slot[1] for m in local if not m.key and (slot := _slot(m)[0])}
        clauses = ["m.id IN (SELECT value FROM json_each(?))", "m.key IN (SELECT value FROM json_each(?))",
                   """(instr(m.meta,'"conflicts_with"') AND EXISTS (
                       SELECT 1 FROM json_each(CASE WHEN json_valid(m.meta) THEN m.meta END,'$.conflicts_with')
                       WHERE value IN (SELECT value FROM json_each(?))))"""]
        params = [*active_params, json.dumps(links), json.dumps(keys), json.dumps([m.id for m in local])]
        for prefix in sorted(prefixes):
            clauses.append("substr(m.content,1,?)=?")
            params.extend((len(prefix), prefix))
        where = f"{active} AND ({' OR '.join(clauses)})"
        for row in store._ordered_rows(store._conn, [scope], where, params, prompt_only=True):
            if row["id"] not in direct:
                yield Memory.from_row(row)


def _collect(store, query, terms, scopes, profile):
    shadow = store.user_fallback_keys(scopes, profile)
    needle = " ".join(terms)
    hits = store.recall(needle, scope=scopes, inherit=False, k=50, exclude_kinds=("episode", "candidate"),
                        touch=False, expand_entities=False, lexical_only=True, shadowed_user_keys=shadow)
    views = {}
    originals = {}
    visible = {}

    def add(m):
        if m.scope not in scopes or (m.scope == "user" and m.key in shadow) or m.id in originals:
            return
        if m.scope not in views:
            views[m.scope] = ScopeFacts(store, m.scope)
        view = views[m.scope]
        if (shown := _project(view, m)) and not any(
                (fix := view.linked(mid)) and _project(view, fix) for mid in _corrections(m)):
            visible[m.id] = shown
            originals[m.id] = m

    for hit in hits:
        add(hit)
    strong = store.abstain_weak(needle, list(visible.values()), scope=scopes, inherit=False)
    direct = {m.id: m for m in strong if _relevant(query, terms, m)}
    if not direct:
        return [], {}

    for peer in _peers(store, direct):
        add(peer)
        if len(visible) >= 100:
            break

    slots = {m.id: _slot(m) for m in visible.values()}
    links = {m.id: set(_links(m)) for m in visible.values()}
    dismissed = store._dismissed_conflicts()
    conflicts = []
    for a, b in combinations(visible.values(), 2):
        if (a.scope != b.scope or (a.id not in direct and b.id not in direct)
                or _pair(a.id, b.id) in dismissed):
            continue
        slot, value = slots[a.id]
        other, alternative = slots[b.id]
        if b.id in links[a.id] or a.id in links[b.id]:
            reason = "Marked as a possible conflict"
        elif slot and slot == other and value != alternative:
            reason = "Different values for the same slot"
        else:
            continue
        conflicts.append({"ids": [a.id, b.id], "reason": reason})

    involved = {mid for pair in conflicts for mid in pair["ids"]}
    items = {}
    for mid, m in visible.items():
        if mid not in direct and mid not in involved:
            continue
        item = {"id": mid, "revision": originals[mid].revision, "scope": m.scope, "kind": m.kind,
                "key": m.key, "content": m.content, "created_at": m.created_at,
                "origin": provenance.effective_origin(m.meta, m.source, m.kind)}
        # Never re-expand lesson fields or show raw attribution when rendering.
        try:
            line = rendering.recorded_line(replace(m, meta={}))
        except (ValueError, OverflowError, OSError):
            return [], {}  # the platform cannot date this imported record
        items[mid] = (item, line.replace("- ", f"- [{m.scope}] ", 1))
    return conflicts, items


def _groups(conflicts, rows):
    """Keep all competing values for a claim together, even for three-way conflicts."""
    neighbors = {}
    for pair in conflicts:
        a, b = pair["ids"]
        neighbors.setdefault(a, set()).add(b)
        neighbors.setdefault(b, set()).add(a)
    seen = set()
    for start in neighbors:
        if start in seen:
            continue
        related = {start}
        pending = [start]
        while pending:
            fresh = neighbors[pending.pop()] - related
            related.update(fresh)
            pending.extend(fresh)
        seen.update(related)
        yield [mid for mid in rows if mid in related]
    for mid in rows:
        if mid not in seen:
            yield [mid]


def _pack(conflicts, rows, limit, budget):
    def result(status, body="", ids=(), pairs=()):
        return {"status": status, "text": body, "items": [rows[mid][0] for mid in ids],
                "conflicts": list(pairs), "tokens": text.estimate_tokens(body) if body else 0,
                "budget_tokens": budget}

    if not rows:
        return result("no_match")
    # Pack both sides together, including the warning. If a pair will not fit,
    # its IDs and text stay out of every field, including the conflict list.
    by_pair = {_pair(*p["ids"]): p for p in conflicts}
    status = "needs_review" if conflicts else "found"
    best = result("over_budget")
    if conflicts:
        best = result("needs_review", _REVIEW if text.estimate_tokens(_REVIEW) <= budget else "")
    chosen = {}
    for group in _groups(conflicts, rows):
        ids = dict.fromkeys([*chosen, *group])
        if len(ids) > limit:
            continue
        shown = [p for a, b in combinations(ids, 2) if (p := by_pair.get(_pair(a, b)))]
        if conflicts and not shown:
            continue
        warnings = [f"Possible conflict between {a} and {b}." for a, b in (p["ids"] for p in shown)]
        body = "\n".join([rendering.INJECT_LEAD, *warnings, *(rows[mid][1] for mid in ids)])
        if text.estimate_tokens(body) > budget:
            continue
        proposal = result(status, body, ids, shown)
        if len(json.dumps(proposal)) <= 20_000:
            best, chosen = proposal, ids
            if len(chosen) == limit:
                break
    return best


def render(answer: dict) -> str:
    """Give interactive callers a useful status when no complete record fit."""
    if answer["text"]:
        return answer["text"]
    return {"no_match": "No clear match in the current memories.",
            "over_budget": "No complete record fit. Increase the budget or try recall.",
            "needs_review": _REVIEW}[answer["status"]]


def ask(store, query, *, scope="global", inherit=True, limit=5, budget_tokens=800, profile_user_scope=None) -> dict:
    """Return cited evidence. The caller supplies one scope or an exact authorized list.

    Only complete records contribute to the answer. A possible conflict takes
    priority over ordinary matches and needs room for both records to appear.
    """
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("limit must be an integer from 1 to 10")
    if type(budget_tokens) is not int or not 1 <= budget_tokens <= 4000:
        raise ValueError("budget_tokens must be an integer from 1 to 4000")
    if not isinstance(query, str) or len(query) > 4000:
        raise ValueError("query must be text up to 4000 characters")
    if type(inherit) is not bool:
        raise ValueError("inherit must be a boolean")
    if not isinstance(scope, str) and (inherit or not isinstance(scope, (list, tuple))):
        raise ValueError("provide one scope or an exact list with inherit=False")
    if any(not isinstance(s, str) or not s.strip("/") for s in ([scope] if isinstance(scope, str) else scope)):
        raise ValueError("expected a nonempty scope")
    _, scopes = store._scope_filter(scope, inherit)
    terms = _terms(query)
    if not scopes or not terms or evidence.is_trivial(query):
        return _pack([], {}, limit, budget_tokens)
    with store._snapshot():
        try:
            conflicts, rows = _collect(store, query, terms, scopes, profile_user_scope)
        except json.JSONDecodeError:  # corrupt legacy metadata cannot establish provenance
            return _pack([], {}, limit, budget_tokens)
        except AttributeError as exc:
            # Recall reads counters with meta.get before returning its candidates.
            if exc.name != "get" or not isinstance(exc.obj, (str, list, int, float)):
                raise
            return _pack([], {}, limit, budget_tokens)
    return _pack(conflicts, rows, limit, budget_tokens)
