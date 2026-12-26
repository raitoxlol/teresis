"""Local, read-only answers made of complete, cited records in caller-authorized scopes."""

from __future__ import annotations

import heapq
import json
import re
import unicodedata
from dataclasses import dataclass, replace
from itertools import combinations

from . import claims, evidence, hermes_capture, lessons, provenance, rendering, secrets, text, threats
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
    if (m.retired or not view.allows(m)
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


def _words(m):
    # Tags and the lesson search suffix can retrieve a row but cannot justify citing it.
    visible = m.content + " " + (m.key or "")
    return text.tokens(visible) + text.tokens(re.sub(r"[._/-]", " ", m.key or ""))


def _has_version(m, terms):
    for field in (m.content, re.sub(r"[._/-]", " ", m.key or "")):
        words = text.tokens(field, keep_stopwords=True)
        if "version" in words or any(before in terms and re.fullmatch(r"v?\d+(?:\.\d+)*", value)
                                     for before, value in zip(words, words[1:])):
            return True
    return False


def _coverage(names, terms, m, version):
    words = _words(m)
    if names and names.isdisjoint(words):
        return 0
    if version and not _has_version(m, terms):
        return 0
    matches = sum(any(evidence.term_covers(q, w) for w in words) for q in terms)
    return matches if matches >= min(2, len(terms)) else 0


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


@dataclass(frozen=True)
class _Record:
    memory: Memory
    revision: str
    slot: tuple | None
    value: str | None
    links: frozenset[str]


def _record(view, m):
    if (shown := _project(view, m)) and not any(
            (fix := view.linked(mid)) and _project(view, fix) for mid in _corrections(m)):
        return _Record(shown, m.revision, *_slot(shown), frozenset(_links(shown)))
    return None


def _edge(a, b, dismissed):
    left, right = a.memory, b.memory
    if left.scope != right.scope:
        return None
    if right.id in a.links or left.id in b.links:
        reason = "Marked as a possible conflict"
    elif a.slot and a.slot == b.slot and a.value != b.value:
        reason = "Different values for the same slot"
    else:
        return None
    return None if dismissed(left.id, right.id) else reason


def still_competing(store, left, right):
    """Recheck one previously displayed pair, including time-dependent decision support."""
    if left.scope != right.scope:
        return False
    with store._snapshot():
        view = ScopeFacts(store, left.scope)
        if any(m.expires_at is not None and m.expires_at <= view.now for m in (left, right)):
            return False
        a, b = _record(view, left), _record(view, right)
        return bool(a and b and _edge(a, b, store._dismissal_reader()))


def _peers(store, frontier):
    """Look up links in both directions and potential alternatives to each value.

    Each branch can use its own index. The last words before a parsed value
    locate candidates despite whitespace differences. Only _edge can admit one.
    """
    active, active_params = store._active_sql()
    for scope in dict.fromkeys(r.memory.scope for r in frontier.values()):
        local = [r for r in frontier.values() if r.memory.scope == scope]
        branches = ["""SELECT rowid FROM memories WHERE scope=? AND instr(meta,'"conflicts_with"')
            AND EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(meta) THEN meta END, '$.conflicts_with')
                        WHERE value IN (SELECT value FROM json_each(?)))"""]
        params = [scope, json.dumps([r.memory.id for r in local])]
        links = [mid for r in local for mid in r.links]
        if links:
            branches.append("SELECT rowid FROM memories WHERE id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(links))
        keys = [r.memory.key for r in local if r.memory.key]
        if keys:
            branches.append("SELECT rowid FROM memories WHERE scope=? AND key IN (SELECT value FROM json_each(?))")
            params.extend((scope, json.dumps(keys)))
        phrases = {" ".join(re.findall(r"[^\W_]+", r.slot[1])[-4:])
                   for r in local if r.slot and not r.memory.key}
        if phrases:
            branches.append("SELECT rowid FROM memories_fts WHERE memories_fts MATCH ?")
            params.append(" OR ".join(f'content:"{phrase}"' for phrase in sorted(phrases)))

        sql = f"SELECT m.* FROM memories m WHERE m.rowid IN ({' UNION ALL '.join(branches)}) AND m.scope=? AND {active}"
        for row in store._conn.execute(sql, [*params, scope, *active_params]):
            if row["id"] not in frontier:
                yield Memory.from_row(row)


def _match_term(term, spellings):
    # Porter folds many, but not all, of the inflections that term_covers accepts.
    forms = {text.porter_stem(term): term}
    if len(term) >= 4:
        for suffix in evidence.INFLECTIONS:
            forms.setdefault(text.porter_stem(term + suffix), term + suffix)
    if term in spellings:
        forms[spellings[term]] = spellings[term]
    return "{content key}:(" + " OR ".join(text._quote(word) for word in forms.values()) + ")"


def _candidates(store, query, terms, scopes, shadow):
    """Yield a coverage upper bound, stable tie-breakers and a candidate in descending rank."""
    if len(terms) > 12:
        hits = store.recall(" ".join(terms), scope=scopes, inherit=False, k=50, exclude_kinds=("episode", "candidate"),
                            touch=False, expand_entities=False, lexical_only=True, shadowed_user_keys=shadow)
        for index, hit in enumerate(hits):
            yield len(terms), (-index,), hit
        return

    # Short questions require every term. Longer ones need at least two and
    # favor records that match more. Never use corpus-wide BM25 across grants.
    # Unicode61 and Python do not fold every character the same way (Straße).
    spellings = {}
    if not query.isascii():
        for word in text._WORD.findall(query):
            if word.lower().endswith(("'s", "’s")):
                word = word[:-2]
            folded = unicodedata.normalize("NFKC", word).casefold()
            if folded != word.lower():
                spellings[folded] = word
    probes = [_match_term(t, spellings) for t in terms]
    # Bound every FTS scan when the requested scopes are small. The range can
    # contain unrelated rows, so keep the full visibility check after the join.
    scope_sql, scope_params = store._scope_filter(scopes, False)
    count, first, last = store._conn.execute(f"""
        SELECT count(*), min(rid), max(rid) FROM (
            SELECT m.rowid AS rid FROM memories m WHERE {scope_sql} LIMIT 65
        )""", scope_params).fetchone()
    if not count:
        return
    match = "FROM memories_fts WHERE memories_fts MATCH ?"
    bounds = ()
    if count <= 64:
        match += " AND rowid BETWEEN ? AND ?"
        bounds = (first, last)
    if len(probes) <= 2:
        hits = f"SELECT rowid AS rid, {len(probes)} AS coverage {match}"
        probes = [" AND ".join(probes)]
    else:
        rows = " UNION ALL ".join(f"SELECT rowid AS rid {match}" for _ in probes)
        hits = f"SELECT rid, count(*) AS coverage FROM ({rows}) GROUP BY rid HAVING count(*)>=2"
    match_params = [value for probe in probes for value in (probe, *bounds)]
    active, times = store._active_sql()
    allowed, params = store._scope_filter(scopes, False, shadowed_user_keys=shadow)
    # Sort row addresses, not the entire contents of a large project.
    rows = store._conn.execute(f"""
        SELECT m.rowid, f.coverage FROM ({hits}) f CROSS JOIN memories m ON m.rowid=f.rid
        WHERE {active} AND {allowed} AND m.kind NOT IN ('episode','candidate','capture') AND m.source IS NOT ?
        ORDER BY f.coverage DESC, m.pinned DESC, m.importance DESC, m.created_at DESC, m.rowid""",
        [*match_params, *times, *params, hermes_capture.NATIVE])
    while page := rows.fetchmany(50):
        ids = json.dumps([rid for rid, _ in page])
        loaded = {r["rowid"]: r for r in store._conn.execute(
            "SELECT rowid,* FROM memories WHERE rowid IN (SELECT value FROM json_each(?))", (ids,))}
        for rid, coverage in page:
            hit = Memory.from_row(loaded[rid])
            yield coverage, (hit.pinned, hit.importance, hit.created_at, -rid), hit


def _collect(store, query, terms, scopes, profile):
    shadow = store.user_fallback_keys(scopes, profile)
    version = "version" in terms and len(terms) > 1
    if version:
        terms = [t for t in terms if t != "version"]
    needle = " ".join(terms)
    hits = _candidates(store, query, terms, scopes, shadow)
    views = {}

    def project(m):
        if m.scope not in scopes or (m.scope == "user" and m.key in shadow):
            return None
        if m.scope not in views:
            views[m.scope] = ScopeFacts(store, m.scope)
        return _record(views[m.scope], m)

    names = evidence.named_terms(query, include_initial=len(terms) > 2).intersection(terms)
    # A hidden lesson suffix can inflate the index score. Only displayed
    # words earn coverage, and excluded rows never fill the candidate limit.
    best = []
    for upper, tie, hit in hits:
        if len(best) == 50 and (upper, tie) <= best[0][0]:
            break
        record = project(hit)
        if record and (score := _coverage(names, terms, record.memory, version)):
            heapq.heappush(best, ((score, tie), record))
            if len(best) > 50:
                heapq.heappop(best)
    visible = {r.memory.id: r for _, r in sorted(best, reverse=True)}
    strong = store.abstain_weak(needle, [r.memory for r in visible.values()], scope=scopes,
                                inherit=False, lexical_only=True)
    records = {m.id: visible[m.id] for m in strong}
    if not records:
        return [], {}

    dismissed = store._dismissal_reader()
    frontier = records.copy()
    while frontier:
        following = {}
        for peer in _peers(store, frontier):
            if peer.id in records:
                continue
            other = visible.get(peer.id) or project(peer)
            if not other or not any(_edge(other, r, dismissed) for r in frontier.values()):
                continue
            if len(records) >= 100:
                return None, {}  # cannot certify that any component is complete
            following[peer.id] = records[peer.id] = other
        frontier = following

    conflicts = []
    for a, b in combinations(records.values(), 2):
        if reason := _edge(a, b, dismissed):
            conflicts.append({"ids": [a.memory.id, b.memory.id], "reason": reason})

    if len(names) > 1:
        # "Is my editor Vim or Helix?" can name one value from each side.
        keep = set()
        for group in _groups(conflicts, records):
            if names.issubset(word for mid in group for word in _words(records[mid].memory)):
                keep.update(group)
        records = {mid: r for mid, r in records.items() if mid in keep}
        conflicts = [pair for pair in conflicts if pair["ids"][0] in keep]

    items = {}
    for mid, record in records.items():
        m = record.memory
        item = {"id": mid, "revision": record.revision, "scope": m.scope, "kind": m.kind,
                "key": m.key, "content": m.content, "created_at": m.created_at,
                "origin": provenance.effective_origin(m.meta, m.source, m.kind)}
        # Never re-expand lesson fields or show raw attribution when rendering.
        try:
            line = rendering.recorded_line(replace(m, meta={}))
        except (ValueError, OverflowError, OSError):
            return [], {}  # the platform cannot date this imported record
        scope = m.scope.replace("\\", "\\\\").replace("]", "\\]")
        cited = line.replace("- ", f"- [{scope}] ", 1)
        items[mid] = (item, f"{cited} · revision {record.revision}")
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

    if conflicts is None:
        return result("needs_review", _REVIEW if text.estimate_tokens(_REVIEW) <= budget else "")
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
