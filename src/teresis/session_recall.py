"""Read-only retrieval of cited exchanges from the owner's past-session index."""

from __future__ import annotations

import json
import re

from . import sessions, text, threats

# A second lookup is justified by an exact work reference, never a common noun
# or an unqualified filename. FTS supplies candidates, not identity.
_REFERENCE = re.compile(
    r"(?<![\w./-])(?:[A-Z][A-Z0-9]{1,15}-[1-9]\d{0,10}|"
    r"(?:[\w.-]{1,64}/){1,6}[\w.-]{1,80}\.[a-zA-Z0-9]{1,10})(?![\w/-]|\.\w)")
_SPEAKER = re.compile(r"^([\w'-]{2,30}):\s")
_HEADER = "Past conversation · quotes only. Check current facts before acting."
_COLUMNS = "m.id, m.session, m.seq, m.at, m.role, m.text, s.harness, s.session_id, s.project"
_CANDIDATES = 48


def _window(conn, seeds, selection):
    """One indexed seek per seed. Never cross a session or a gap in the sequence."""
    where, params = selection
    pairs = [(r["session"], r["seq"]) for r in seeds]
    rows = conn.execute(
        "WITH focus(session, seq) AS (SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?)) "
        f"SELECT {_COLUMNS} FROM focus k CROSS JOIN past_sessions s ON s.id=k.session "
        "CROSS JOIN past_messages m ON m.session=k.session AND m.seq BETWEEN k.seq-1 AND k.seq+1 "
        f"WHERE {where}", (json.dumps(pairs), *params))
    return {(r["session"], r["seq"]): r for r in rows}


def _rank(rows, seeds, words):
    """Accumulate BM25 evidence across the exchange, still charging one slot per turn."""
    scores = {(r["session"], r["seq"]): r["score"] for r in seeds
              if not threats.first_threat(rows[r["session"], r["seq"]]["text"])}
    ranked = []
    for (sid, seq), row in rows.items():
        direct = scores.get((sid, seq), 0)
        prior = scores.get((sid, seq - 1), 0)
        following = scores.get((sid, seq + 1), 0)
        score = direct + .55 * prior + .35 * following
        if not score:
            continue
        # Some imported transcripts carry speaker labels in the message itself.
        speaker = _SPEAKER.match(row["text"])
        if speaker and speaker[1].casefold() in words:
            score *= 1.4
        if row["text"].rstrip().endswith("?"):
            score *= .85
        reason = "match" if direct else "reply" if prior >= following else "before"
        ranked.append((score, row, reason))
    ranked.sort(key=lambda x: (x[0], x[1]["at"] or 0, x[1]["id"]), reverse=True)
    return [(row, reason) for _, row, reason in ranked]


def _follow(conn, source, reference, selection):
    """The latest later mention in another session at exactly the same working directory."""
    where, params = selection
    matches = conn.execute(
        f"SELECT {_COLUMNS} FROM past_messages_fts f JOIN past_messages m ON m.id=f.rowid "
        "JOIN past_sessions s ON s.id=m.session "
        f"WHERE past_messages_fts MATCH ? AND {where} AND s.project=? AND s.id!=? AND m.at>? "
        "ORDER BY m.at DESC, m.id DESC LIMIT 16",
        (sessions._quoted([reference]), *params, source["project"], source["session"], source["at"]))
    for match in matches:
        if reference in _REFERENCE.findall(match["text"]) and not threats.first_threat(match["text"]):
            return match
    return None


def _excerpt(body, words, width, reference=None):
    """Keep a visible ellipsis at each omitted edge, including on single long lines."""
    body = " ".join(body.split())
    if len(body) <= width:
        return body
    if reference:
        focus = body.find(reference)
    else:
        focus = next((m.start() for m in re.finditer(r"\w+", body) if m[0].casefold() in words), 0)
    start = max(0, min(focus - width // 4, len(body) - width + 1))
    stop = start + width - int(start > 0)
    if stop < len(body):
        stop -= 1
    return ("…" if start else "") + body[start:stop] + ("…" if stop < len(body) else "")


def _recent(conn, selection, limit):
    """Keep both ends of an exchange even after dozens of progress messages.

    Seek to the tail of each matching session by (session, seq). Take one
    exchange per session before filling with earlier work. A new session
    containing only "continue" should not hide the task that preceded it.
    """
    where, params = selection
    tails = conn.execute(
        f"SELECT {_COLUMNS} FROM past_sessions s JOIN past_messages m ON m.id=("
        f"SELECT m.id FROM past_messages m WHERE m.session=s.id AND {where} ORDER BY m.seq DESC LIMIT 1) "
        "ORDER BY m.at IS NULL, m.at DESC, m.id DESC LIMIT ?", (*params, limit)).fetchall()
    ranked = []
    for depth in range(2):
        previous = []
        for last in tails:
            if last["role"] == "user":
                request = last
            else:
                request = conn.execute(
                    f"SELECT {_COLUMNS} FROM past_messages m JOIN past_sessions s ON m.session=s.id "
                    f"WHERE m.session=? AND m.seq<? AND m.role='user' AND {where} ORDER BY m.seq DESC LIMIT 1",
                    (last["session"], last["seq"], *params)).fetchone()
            if request:
                ranked.append((request, "request"))
            if last is not request:
                ranked.append((last, "response"))
            if depth == 0 and request and request["seq"] and len(ranked) < limit:
                older = conn.execute(
                    f"SELECT {_COLUMNS} FROM past_messages m JOIN past_sessions s ON m.session=s.id "
                    f"WHERE m.session=? AND m.seq<? AND {where} ORDER BY m.seq DESC LIMIT 1",
                    (request["session"], request["seq"], *params)).fetchone()
                if older:
                    previous.append(older)
        tails = previous
    return ranked


def recall(store, query=None, *, harness=None, project=None, since=None, until=None,
           limit=8, budget_tokens=1200, can_read=None):
    """Rank exchanges and follow up to three explicit work references in a single snapshot."""
    if query is None and (not isinstance(project, str) or not project.strip()):
        raise ValueError("provide a query or the exact project directory to resume")
    if query is not None and (not isinstance(query, str) or not query.strip() or len(query) > 4000):
        raise ValueError("recall requires a query of 1 to 4000 characters")
    if not 1 <= limit <= 20 or not 1 <= budget_tokens <= 4000:
        raise ValueError("expected limit 1–20 and budget 1–4000")
    with store._snapshot() as conn:
        selection = sessions._selection(harness, project, since, until, can_read, exact=True)
        if not selection or not sessions._installed(conn):
            return _empty(budget_tokens)
        if query is None:
            return _pack(conn, selection, {}, _recent(conn, selection, limit), set(), limit, budget_tokens)
        words = set(text.tokens(query))
        if not words:
            return _empty(budget_tokens)
        seeds = sessions._ranked_rows(conn, text.fts_query(query), selection, _CANDIDATES)
        if not seeds:
            return _empty(budget_tokens)
        window = _window(conn, seeds, selection)
        ranked = _rank(window, seeds, words)
        return _pack(conn, selection, window, ranked, words, limit, budget_tokens)


def _empty(budget, *, too_small=False):
    note = "No quote fits this budget." if too_small else "No matching past conversation."
    return (note if text.estimate_tokens(note) <= budget else "",
            {"sessions": [], "status": "over_budget" if too_small else "no_match"})


def _pack(conn, selection, window, ranked, words, limit, budget):
    """Reserve space for complete citations. Only a displayed quote can open a linked exchange."""
    hits, seen, followed = [], set(), set()
    rendered = _HEADER
    room = budget * 4
    too_small = False
    structured_room = 19_800  # leave space for the MCP response envelope

    def add(row, reason, reference=None, via=None):
        nonlocal rendered, too_small, structured_room
        if row is None or row["id"] in seen or len(hits) >= limit:
            return None
        ref = f"{sessions._ref(row)}#{row['seq']}"
        when = sessions._iso(row["at"])
        label = f"later mention of {reference}" if reference else reason
        prefix = f"\n\n{ref} · {when or '?'} · {row['role']} · {label}\n> "
        available = room - len(rendered) - len(prefix)
        if available < min(48, len(row["text"])):
            too_small = True
            return None
        if threats.first_threat(row["text"]):
            return None
        snippet = _excerpt(row["text"], words, min(available, 600), reference)
        if reference and reference not in snippet:
            return None
        hit = dict(ref=ref, at=when, role=row["role"], project=row["project"],
                   harness=row["harness"], reason=reason, snippet=snippet)
        if reference:
            hit.update(reference=reference, via=via)
        size = len(json.dumps(hit, ensure_ascii=False)) + 2
        if size > structured_room:
            too_small = True
            return None
        structured_room -= size
        hits.append(hit)
        seen.add(row["id"])
        rendered += prefix + snippet
        return snippet

    for row, reason in ranked:
        if len(hits) >= limit or (hits and room - len(rendered) < 32):
            break
        excerpt = add(row, reason)
        if not excerpt or not words:
            continue
        sources = [(row, excerpt)]
        if row["text"].rstrip().endswith("?"):
            reply = window.get((row["session"], row["seq"] + 1))
            shown = add(reply, "reply")
            if shown:
                sources.append((reply, shown))
        for source, shown in sources:
            if not source["project"] or source["at"] is None:
                continue
            for reference in _REFERENCE.findall(shown):
                # Do not turn the cut edge of a long excerpt into a shorter ticket ID.
                if reference not in _REFERENCE.findall(source["text"]):
                    continue
                key = source["project"], reference
                if len(followed) >= 3 or len(hits) >= limit:
                    break
                if key in followed:
                    continue
                followed.add(key)
                later = _follow(conn, source, reference, selection)
                via = f"{sessions._ref(source)}#{source['seq']}"
                if add(later, "linked", reference, via):
                    context = _window(conn, [later], selection)
                    if later["role"] == "user":
                        add(context.get((later["session"], later["seq"] + 1)), "reply")
                    else:
                        before = context.get((later["session"], later["seq"] - 1))
                        if before and before["role"] == "user":
                            add(before, "request")
    if not hits:
        return _empty(budget, too_small=too_small)
    return rendered, {"sessions": hits, "status": "quoted", "tokens": text.estimate_tokens(rendered)}
