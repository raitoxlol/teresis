"""Read-only retrieval of cited exchanges from the owner's past-session index."""

from __future__ import annotations

import hashlib
import json
import re
from collections import deque

from . import sessions, text, threats
from .temporal import parse_as_of

# A second lookup is justified by an exact work reference, never a common noun
# or an unqualified filename. FTS supplies candidates, not identity.
_REFERENCE = re.compile(
    r"(?<![\w./-])(?:[A-Z][A-Z0-9]{1,15}-[1-9]\d{0,10}|"
    r"(?:[\w.-]{1,64}/){1,6}[\w.-]{1,80}\.[a-zA-Z0-9]{1,10})(?![\w/-]|\.\w)")
_SPEAKER = re.compile(r"^([\w'-]{2,30}):\s")
_ADDRESSEE = re.compile(r"\b(?:you|your)\b", re.I)
_SELF = re.compile(r"\b(?:I|we|my|our|me|us)\b", re.I)
_HEADER = "Past conversation · quotes only. Check current facts before acting."
_CONTINUED = "Past quotes. Check first.{}\n\n[next_cursor={}]"
_COLUMNS = "m.id, m.session, m.seq, m.at, m.role, m.text, s.harness, s.session_id, s.project"
_CANDIDATES = 48
_MAX_PAGES = 8
_CURSOR = re.compile(rf"[1-{_MAX_PAGES - 1}]\.[0-9a-f]{{24}}")
_STRUCTURED_ROOM = 19_800  # leave space for the MCP response envelope
# FTS5's Porter tokenizer already handles regular verbs. Include common
# irregular forms so a question about what someone chose can find "chosen".
_VERB_FORMS = tuple(frozenset(forms.split()) for forms in (
    "bring brought", "build built", "buy bought", "choose chose chosen",
    "drive drove driven", "eat ate eaten", "find found", "fly flew flown",
    "grow grew grown", "hear heard",
    "hold held", "keep kept", "know knew known", "lead led", "leave left", "lose lost",
    "make made", "meet met", "pay paid", "run ran", "say said", "see saw seen",
    "send sent", "show shown", "speak spoke spoken", "spend spent",
    "teach taught", "tell told", "think thought", "wear wore worn", "win won",
    "write wrote written",
))
_STANDARDS = frozenset("AES ASCII CVE GPT HTTP IEC IEEE ISO PEP RFC SHA TLS UTF".split())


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


def _dialogue(rows, words):
    """Recognize labelled exchanges with a named participant, not a lone 'Note:'."""
    speakers = {k: m[1].casefold() for k, row in rows.items() if (m := _SPEAKER.match(row["text"]))}
    dialogue = {}
    for (sid, seq), name in speakers.items():
        other = speakers.get((sid, seq + 1))
        if (other and other != name and (name in words or other in words)
                and rows[sid, seq]["role"] != rows[sid, seq + 1]["role"]):
            dialogue[sid, seq] = name
            dialogue[sid, seq + 1] = other
    return dialogue


def _rank(rows, seeds, words, dialogue):
    """Accumulate BM25 evidence across the exchange, still charging one slot per turn."""
    scores = {(r["session"], r["seq"]): r["score"] for r in seeds
              if not threats.first_threat(rows[r["session"], r["seq"]]["text"])}
    ranked = []
    for (sid, seq), row in rows.items():
        direct = scores.get((sid, seq), 0)
        prior = scores.get((sid, seq - 1), 0)
        following = scores.get((sid, seq + 1), 0)
        if not (direct or prior or following):
            continue
        # In attributed dialogue, a person's own reply is stronger evidence
        # than someone else's question containing both their name and topic.
        score = direct + .55 * prior + .35 * following
        speaker = dialogue.get((sid, seq))
        if speaker:
            if speaker in words:
                asked = prior and rows[sid, seq - 1]["text"].rstrip().endswith("?")
                score = 3 * (direct + (1 if asked else .65) * prior + .35 * following)
            if _ADDRESSEE.search(row["text"]) and not _SELF.search(row["text"]):
                score *= .5
        if row["text"].rstrip().endswith("?"):
            score *= .85
        reason = "match" if direct else "reply" if prior >= following else "before"
        ranked.append((score, row, reason))
    ranked.sort(key=lambda x: (x[0], x[1]["at"] or 0, x[1]["id"]), reverse=True)
    return [(row, reason) for _, row, reason in ranked]


def _references(body):
    for ref in _REFERENCE.findall(body):
        if "/" in ref or ref.partition("-")[0] not in _STANDARDS:
            yield ref


def _follow(conn, source, reference, selection, shown):
    """A live user's prompt can echo the ticket. Keep up to three distinct sessions."""
    where, params = selection
    # Bound snippets *after* giving different sessions a chance. A long run of
    # progress messages about one issue must not consume all 48 candidate slots.
    matches = conn.execute(
        "WITH mentions AS (SELECT m.id, m.at, row_number() OVER ("
        "PARTITION BY m.session ORDER BY m.at DESC, m.id DESC) AS position "
        "FROM past_messages_fts f JOIN past_messages m ON m.id=f.rowid "
        "JOIN past_sessions s ON s.id=m.session "
        f"WHERE past_messages_fts MATCH ? AND {where} AND s.project=? AND s.id!=? AND m.at>? "
        "AND instr(m.text, ?) > 0), candidates AS ("
        "SELECT id FROM mentions ORDER BY position, at DESC, id DESC LIMIT 48) "
        f"SELECT {_COLUMNS} FROM candidates c JOIN past_messages m ON m.id=c.id "
        "JOIN past_sessions s ON s.id=m.session ORDER BY m.at DESC, m.id DESC",
        (sessions._quoted([reference]), *params, source["project"], source["session"], source["at"], reference))
    seen = set()
    for match in matches:
        if match["id"] in shown or match["session"] in seen or reference not in _references(match["text"]):
            continue
        if threats.first_threat(match["text"]):
            continue
        yield match
        seen.add(match["session"])
        if len(seen) == 3:
            return


def _earlier(conn, row, selection):
    where, params = selection
    return conn.execute(
        f"SELECT {_COLUMNS} FROM past_messages m JOIN past_sessions s ON m.session=s.id "
        f"WHERE m.session=? AND m.seq<? AND {where} ORDER BY m.seq DESC LIMIT 1",
        (row["session"], row["seq"], *params)).fetchone()


def _request(conn, row, selection):
    """Find the exchange boundary before filtering, just as in _answer.

    If the request is outside the time window, an older one cannot replace it.
    """
    where, params = selection
    request = conn.execute(
        f"SELECT {_COLUMNS} FROM past_messages m JOIN past_sessions s ON m.session=s.id "
        "WHERE m.id=(SELECT id FROM past_messages WHERE session=? AND seq<? AND role='user' "
        f"ORDER BY seq DESC LIMIT 1) AND {where}",
        (row["session"], row["seq"], *params)).fetchone()
    if request and request["seq"] + 1 < row["seq"]:
        # A retired citation could have been the actual request. Only
        # cross progress messages when the whole interval is still present.
        between = conn.execute(
            "SELECT count(*) FROM past_messages WHERE session=? AND seq>? AND seq<?",
            (row["session"], request["seq"], row["seq"])).fetchone()[0]
        if between != row["seq"] - request["seq"] - 1:
            return None
    return request


def _answer(conn, row, selection):
    """Final assistant message in this exchange, even after many progress notes."""
    where, params = selection
    # A user turn outside the selected time range still ends the exchange.
    return conn.execute(
        f"SELECT {_COLUMNS} FROM past_messages m JOIN past_sessions s ON m.session=s.id "
        "WHERE m.session=? AND m.seq>? AND m.role='assistant' AND m.seq < coalesce(("
        "SELECT n.seq FROM past_messages n WHERE n.session=? AND n.seq>? AND n.role='user' "
        f"ORDER BY n.seq LIMIT 1),9223372036854775807) AND {where} ORDER BY m.seq DESC LIMIT 1",
        (row["session"], row["seq"], row["session"], row["seq"], *params)).fetchone()


def _terms(body):
    for match in re.finditer(r"[^\W_]+", body):
        yield text.porter_stem(text.fold_diacritics(match[0].casefold())), match.start(), match.end()


def _focus(body, terms, width):
    """Prefer a compact passage covering several query terms over an early isolated match."""
    # Only the latest occurrence of each term matters to a window ending here.
    positions = {}
    best, focus = (0, 0), 0
    for term, start, end in _terms(body):
        if term not in terms:
            continue
        positions.pop(term, None)
        positions[term] = start
        while len(positions) > 1 and end - next(iter(positions.values())) > width:
            del positions[next(iter(positions))]
        left = next(iter(positions.values()))
        score = (len(positions), left - end)
        if score > best:
            best = score
            focus = max(0, left - (width - (end - left)) // 4)
    return focus


def _excerpt(body, terms, width, reference=None):
    """Keep a visible ellipsis at each omitted edge, including on single long lines."""
    body = " ".join(body.split())
    if len(body) <= width:
        return body
    inner = width - 2
    focus = body.find(reference) - max(0, inner - len(reference)) // 4 if reference else _focus(body, terms, inner)
    start = max(0, min(focus, len(body) - width + 1))
    stop = start + width - int(start > 0)
    if stop < len(body):
        stop -= 1
    return ("…" if start else "") + body[start:stop] + ("…" if stop < len(body) else "")


def _recent(conn, selection, limit, since=None):
    """Keep both ends of an exchange even after dozens of progress messages.

    Seek to the tail of each matching session by (session, seq). Take one
    exchange per session before filling with earlier work. A new session
    containing only "continue" should not hide the task that preceded it.
    """
    where, params = selection
    # Without an outer bound, a failed tail lookup walks every message in
    # each old session. JSONL sync maintains ended_at as the maximum across
    # appends. started_at need not be the minimum after out-of-order writes.
    cutoff = ""
    if since is not None:
        cutoff = "WHERE s.harness='hermes' OR s.ended_at IS NULL OR s.ended_at>=? "
        params = (*params, parse_as_of(since, field="since"))
    tails = conn.execute(
        f"SELECT {_COLUMNS} FROM past_sessions s JOIN past_messages m ON m.id=("
        f"SELECT m.id FROM past_messages m WHERE m.session=s.id AND {where} ORDER BY m.seq DESC LIMIT 1) "
        f"{cutoff}ORDER BY m.at IS NULL, m.at DESC, m.id DESC LIMIT ?", (*params, limit)).fetchall()
    ranked = []
    for depth in range(2):
        previous = []
        for last in tails:
            request = last if last["role"] == "user" else _request(conn, last, selection)
            if request:
                ranked.append((request, "request"))
            if last is not request:
                ranked.append((last, "response"))
            if depth == 0 and request and request["seq"] and len(ranked) < limit:
                older = _earlier(conn, request, selection)
                if older:
                    previous.append(older)
        tails = previous
    return ranked


def _changed(budget):
    note = "The results or filters changed. Restart recall without a cursor."
    return (note if text.estimate_tokens(note) <= budget else "",
            {"sessions": [], "status": "changed"})


def _pages(conn, selection, query, words, limit, budget, cursor):
    """Rebuild the visible prefix inside this read. A cursor holds no quotes or permissions."""
    count = int(cursor.partition(".")[0]) if cursor else 0
    digest = hashlib.blake2s(digest_size=12)
    digest.update(json.dumps((query, selection, limit, budget)).encode())
    # Reserve the longer frame before choosing quotes. The cursor itself
    # depends on those quotes, but its length is known in advance.
    overhead = max(len(_HEADER), len(_CONTINUED.format("", "1." + digest.hexdigest())))
    trail = _FollowUps()
    extra = {word for group in _VERB_FORMS if words & group for word in group} - words - text.STOPWORDS
    match = text.fts_query(query)
    original = sessions._ranked_rows(conn, match, selection, _CANDIDATES)
    can_widen = bool(extra) or len(original) == _CANDIDATES

    def candidates(wide):
        seeds, terms = original, words
        if wide:
            terms = words | extra
            expression = match + " OR " + sessions._quoted(sorted(extra)) if extra else match
            size = _CANDIDATES * 4
            expanded = sessions._ranked_rows(conn, expression, selection, size)
            # Keep all the original matches eligible even when many
            # instances of a new verb form would crowd them out.
            by_id = {r["id"]: r for r in original}
            by_id.update((r["id"], r) for r in expanded)
            seeds = list(by_id.values())[:size]
        window = _window(conn, seeds, selection)
        dialogue = _dialogue(window, terms)
        return window, _rank(window, seeds, terms, dialogue), terms, dialogue

    def has_wider_match():
        return any(row["id"] not in trail.seen and not threats.first_threat(row["text"])
                   and _quote(row, reason, None, None, set(), budget * 4 - overhead, _STRUCTURED_ROOM)
                   for row, reason in candidates(True)[1])

    window, ranked, terms, dialogue = candidates(False)
    for page in range(1, count + 2):
        if can_widen and (page == 2 or not ranked):
            window, ranked, terms, dialogue = candidates(True)
            can_widen = False
        rendered, data = _pack(conn, selection, window, ranked, terms, limit, budget, dialogue,
                               trail=trail, overhead=overhead)
        if not data["sessions"]:
            return _changed(budget) if cursor else (rendered, data)
        digest.update(json.dumps(data["sessions"], ensure_ascii=False).encode())
        token = f"{page}.{digest.hexdigest()}"
        if page == count and token != cursor:
            return _changed(budget)

    if page < _MAX_PAGES and (trail.more or (can_widen and has_wider_match())):
        rendered = _CONTINUED.format(rendered.removeprefix(_HEADER), token)
        data.update(next_cursor=token, tokens=text.estimate_tokens(rendered))
    return rendered, data


def recall(store, query=None, *, harness=None, project=None, since=None, until=None,
           limit=8, budget_tokens=1200, can_read=None, cursor=None):
    """Rank exchanges and follow up to three explicit work references in a single snapshot."""
    if isinstance(query, str) and not query.strip():
        query = None
    if isinstance(cursor, str) and not cursor.strip():
        cursor = None
    if project is not None and not isinstance(project, str):
        raise ValueError("expected a working directory")
    if project:
        project = project.rstrip("/") or "/"
    if query is None and (not project or not project.strip()):
        raise ValueError("provide a query or the exact project directory to resume")
    if query is not None and (not isinstance(query, str) or len(query) > 4000):
        raise ValueError("recall requires a query of 1 to 4000 characters")
    if not 1 <= limit <= 20 or not 1 <= budget_tokens <= 4000:
        raise ValueError("expected limit 1–20 and budget 1–4000")
    if cursor is not None and (not query or not isinstance(cursor, str) or not _CURSOR.fullmatch(cursor)):
        raise ValueError("pass a recall cursor with the original query")
    with store._snapshot() as conn:
        selection = sessions._selection(conn, harness, project, since, until, can_read, exact=True)
        if not selection:
            return _changed(budget_tokens) if cursor else _empty(budget_tokens)
        words = set(text.tokens(query or ""))
        if not words and cursor:
            return _changed(budget_tokens)
        if not words and project:
            return _pack(conn, selection, {}, _recent(conn, selection, limit, since), set(), limit, budget_tokens, {})
        if not words:
            return _empty(budget_tokens)
        return _pages(conn, selection, query, words, limit, budget_tokens, cursor)


def _empty(budget, *, too_small=False):
    note = "No quote fits this budget." if too_small else "No matching past conversation."
    return (note if text.estimate_tokens(note) <= budget else "",
            {"sessions": [], "status": "over_budget" if too_small else "no_match"})


class _FollowUps:
    """Per-read state, reconstructed from visible quotes when replaying a cursor."""

    def __init__(self):
        self.more = False
        self.seen = set()
        self.pending = deque()
        self.tickets = deque()
        self.paths = deque()
        self.earliest = {}
        self.linked = self.lookups = 0

    def collect(self, source, shown):
        if not source["project"] or source["at"] is None or self.lookups >= 12 or self.linked >= 3:
            return
        visible = set(_references(shown))
        if visible:
            for ref in dict.fromkeys(_references(source["text"])):
                if ref in visible:
                    (self.paths if "/" in ref else self.tickets).append((source, ref))

    def follow(self, conn, selection, *, include_paths=False):
        # Finish the current exchange before expanding the next reference.
        # A common path can lead to unrelated work, so try tickets first.
        while not self.pending and (self.tickets or (include_paths and self.paths)):
            if self.lookups >= 12 or self.linked >= 3:
                return
            source, reference = (self.tickets or self.paths).popleft()
            key = source["project"], reference
            # A newer prompt may quote an old ticket before the actual
            # source ranks. An earlier source opens a wider time interval.
            if key in self.earliest and source["at"] >= self.earliest[key]:
                continue
            self.earliest[key] = source["at"]
            self.lookups += 1
            via = f"{sessions._ref(source)}#{source['seq']}"
            for later in _follow(conn, source, reference, selection, self.seen):
                self.pending.append((later, "linked", reference, via, source["at"]))


def _quote(row, reason, reference, via, terms, room, structured_room):
    """Return both views of the same quote, or None when either would overflow."""
    ref = f"{sessions._ref(row)}#{row['seq']}"
    when = sessions._iso(row["at"])
    label = f"later mention of {reference}" if reference else reason
    date = f"{when} · " if when else ""
    prefix = f"\n\n{ref} · {date}{row['role']} · {label}\n> "
    available = room - len(prefix)
    if available < min(48, len(row["text"])):
        return None
    snippet = _excerpt(row["text"], terms, min(available, 600), reference)
    if reference and reference not in snippet:
        return None
    hit = dict(ref=ref, at=when, role=row["role"], project=row["project"],
               harness=row["harness"], reason=reason, snippet=snippet)
    if reference:
        hit.update(reference=reference, via=via)
    size = len(json.dumps(hit, ensure_ascii=False)) + 2
    if size > structured_room:
        return None
    return hit, prefix + snippet, size


def _pack(conn, selection, window, ranked, words, limit, budget, dialogue, *, trail=None, overhead=len(_HEADER)):
    """Finish any split exchange before starting another ranked match."""
    if trail is None:
        trail = _FollowUps()
    trail.more = False
    hits = []
    terms = {term for word in words for term, _, _ in _terms(word)}
    rendered = ""
    room = budget * 4 - overhead
    too_small = False
    structured_room = _STRUCTURED_ROOM
    statements = {(key[0], name) for key, name in dialogue.items()
                  if not window[key]["text"].rstrip().endswith("?")}
    direct = ((row, reason) for row, reason in ranked if row["id"] not in trail.seen)
    while True:
        trail.follow(conn, selection)
        if not trail.pending:
            match = next(direct, None)
            if match is None:
                trail.follow(conn, selection, include_paths=True)
                if not trail.pending:
                    break
        paired = bool(trail.pending)
        if paired:
            row, reason, reference, via, source_at = trail.pending.popleft()
            if reference and trail.linked >= 3:
                continue
        else:
            row, reason = match
            reference = via = source_at = None
        if row["id"] in trail.seen or threats.first_threat(row["text"]):
            continue

        # Size each query result as if it were first on a page. Clipping it
        # to the remaining space can hide a ticket or the decision it leads to.
        # Project-only resume has no continuation and uses the space left.
        quote = _quote(row, reason, reference, via, terms, room if words else room - len(rendered),
                       _STRUCTURED_ROOM if words else structured_room)
        if quote is None:
            too_small = True
            continue
        hit, block, size = quote
        if len(hits) >= limit or len(rendered) + len(block) > room or size > structured_room:
            # Only a visible, quotable row can end a page. Skip ineligible
            # neighbors above so queued paths can still supply a next page.
            if paired:
                trail.pending.appendleft((row, reason, reference, via, source_at))
            trail.more = True
            break
        trail.seen.add(row["id"])
        hits.append(hit)
        rendered += block
        structured_room -= size
        if not words:
            continue
        if source_at is None or (row["at"] is not None and row["at"] > source_at):
            trail.collect(row, hit["snippet"])
        if reference:
            trail.linked += 1
            answer = _answer(conn, row, selection)
            if answer:
                trail.pending.appendleft((answer, "reply", None, None, source_at))
            if row["role"] == "assistant":
                request = _request(conn, row, selection)
                if request:
                    trail.pending.appendleft((request, "request", None, None, source_at))
        elif not paired:
            # Repeated Error:/Fix: headings can look like speakers. Only separate
            # a question from its reply if the speaker also makes statements.
            label = dialogue.get((row["session"], row["seq"]))
            attributed = (row["session"], label) in statements
            question = not attributed and row["text"].rstrip().endswith("?")
            reply = _answer(conn, row, selection)
            if not reply and question and row["role"] == "assistant":
                reply = window.get((row["session"], row["seq"] + 1))
            if reply and (question or row["role"] == "assistant" or reply["seq"] > row["seq"] + 1):
                trail.pending.append((reply, "reply", None, None, None))
            # A confirmation that ranks directly won't be visited again as
            # a linked ticket. Progress notes can put its request outside
            # the adjacent messages ranked with the match.
            if reason == "match" and row["role"] == "assistant" and row["seq"]:
                prior = window.get((row["session"], row["seq"] - 1))
                if not prior or prior["role"] != "user":
                    request = _request(conn, row, selection)
                    if request:
                        trail.pending.append((request, "request", None, None, None))
    if not hits:
        return _empty(budget, too_small=too_small)
    rendered = _HEADER + rendered
    return rendered, {"sessions": hits, "status": "quoted", "tokens": text.estimate_tokens(rendered)}
