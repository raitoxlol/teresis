"""Receipt-backed sufficient sets. Each inner group is AND, the outer list is OR.

Source changes stage each affected subject once. The outer SQLite transaction
publishes its supported-to-unsupported transitions with the source receipts.
"""
from __future__ import annotations

import json

from .handoff import live_memory

# A number is a whole canonical signed 64-bit decimal, never SQLite's coercion
# of a prefix ('80 seats') or its silent saturation on overflow.
_MATCH = """
    CASE t.rule
        WHEN 'receipt' THEN m.id=t.anchor
        WHEN 'same_text' THEN m.content=anchor.content
        WHEN 'at_least' THEN CAST(CAST(m.content AS INTEGER) AS TEXT)=m.content
                             AND CAST(m.content AS INTEGER)>=t.minimum
    END
"""


def _sufficient_groups(current_id="t.current_id", where=""):
    """The live view and a preview differ only in which receipts the terms point to."""
    return f"""
    SELECT t.subject, t.group_no, MIN(COALESCE(m.expires_at,1e999)) AS valid_until FROM decision_terms t
    JOIN memories s ON s.id=t.subject
    LEFT JOIN memories m ON m.id={current_id} AND m.scope=s.scope AND m.deleted_at IS NULL
        AND m.superseded_by IS NULL
    LEFT JOIN memories anchor ON anchor.id=t.anchor AND anchor.scope=s.scope
    {where}
    GROUP BY t.subject,t.group_no HAVING MIN(COALESCE(({_MATCH}),0))=1"""


SCHEMA = f"""
CREATE TABLE IF NOT EXISTS decision_terms (
    subject TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    group_no INTEGER NOT NULL, position INTEGER NOT NULL, anchor TEXT NOT NULL,
    current_id TEXT, rule TEXT NOT NULL, minimum INTEGER,
    PRIMARY KEY(subject,group_no,position)
);
CREATE INDEX IF NOT EXISTS decision_current ON decision_terms(current_id);
CREATE INDEX IF NOT EXISTS decision_anchor ON decision_terms(anchor);
CREATE TABLE IF NOT EXISTS decision_impacts (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    previous_id TEXT NOT NULL, replacement_id TEXT, pending INTEGER NOT NULL, supported_until REAL
);
CREATE INDEX IF NOT EXISTS decision_pending ON decision_impacts(subject,seq) WHERE pending=1;
CREATE VIEW IF NOT EXISTS decision_support AS {_sufficient_groups()};
"""


# Restrict each aggregate to its caller's subject before grouping. Consulting
# the whole view here can rescan every basis once per affected decision.
_CURRENT = _sufficient_groups(where="WHERE t.subject=d.subject")


def _change(name, event, when, affected, previous, successor, move=""):
    # Capture the pre-change support horizon without copying source text or consulting a wall clock.
    row = "NEW" if event == "INSERT" else "OLD"
    return f"""
    CREATE TRIGGER IF NOT EXISTS decision_{name} BEFORE {event} ON memories
    WHEN ({when}) AND EXISTS (SELECT 1 FROM decision_terms WHERE {affected})
    BEGIN
        INSERT INTO decision_impacts(subject,previous_id,replacement_id,pending,supported_until)
            SELECT DISTINCT d.subject, {previous}, {successor}, 1,
                (SELECT MAX(valid_until) FROM ({_CURRENT}))
            FROM decision_terms d JOIN memories s ON s.id=d.subject
            WHERE ({affected}) AND s.scope={row}.scope;
        {move}
    END;
    """


_OWN = "EXISTS (SELECT 1 FROM memories WHERE id=decision_terms.subject AND scope=OLD.scope)"
_NEXT = "CASE WHEN NEW.deleted_at IS NULL THEN NEW.superseded_by END"
_WITHDRAWN = "current_id=OLD.id OR (anchor=OLD.id AND rule='same_text' AND current_id IS NOT NULL)"
SCHEMA += _change("change_v2", "UPDATE OF superseded_by,deleted_at",
                  "OLD.deleted_at IS NULL AND OLD.superseded_by IS NULL "
                  "AND (NEW.superseded_by IS NOT NULL OR NEW.deleted_at IS NOT NULL)",
                  "current_id=OLD.id", "OLD.id", _NEXT,
                  f"UPDATE decision_terms SET current_id={_NEXT} WHERE current_id=OLD.id AND {_OWN};")
SCHEMA += _change("expire", "UPDATE OF expires_at",
                  "OLD.deleted_at IS NULL AND OLD.superseded_by IS NULL "
                  "AND OLD.expires_at IS NOT NEW.expires_at",
                  "current_id=OLD.id", "OLD.id", "NULL")
SCHEMA += _change("forget", "DELETE", "1", _WITHDRAWN, "OLD.id", "NULL",
                  f"UPDATE decision_terms SET current_id=NULL WHERE ({_WITHDRAWN}) AND {_OWN};")
SCHEMA += _change("withdraw_anchor", "UPDATE OF deleted_at",
                  "OLD.superseded_by IS NOT NULL AND OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL",
                  "anchor=OLD.id AND rule='same_text'", "OLD.id", "NULL",
                  f"UPDATE decision_terms SET current_id=NULL WHERE anchor=OLD.id AND rule='same_text' AND {_OWN};")
SCHEMA += _change("edit", "UPDATE OF content,source", "OLD.content<>NEW.content OR OLD.source IS NOT NEW.source",
                  "current_id=OLD.id OR (anchor=OLD.id AND rule='same_text')", "OLD.id", "OLD.id",
                  f"""UPDATE decision_terms SET current_id=NULL WHERE anchor=OLD.id AND {_OWN}
                      AND (rule='receipt' OR (rule='same_text' AND OLD.content<>NEW.content));""")
SCHEMA += _change("arrival", "INSERT", "1", "current_id=NEW.id", "NEW.id", "NEW.id")
SCHEMA += """
CREATE TRIGGER IF NOT EXISTS decision_subject_edit AFTER UPDATE OF content ON memories
WHEN OLD.content<>NEW.content AND EXISTS (SELECT 1 FROM decision_terms WHERE subject=OLD.id)
BEGIN
    DELETE FROM decision_terms WHERE subject=OLD.id;
    DELETE FROM decision_impacts WHERE subject=OLD.id;
END;
"""


def install(conn):
    """Install workflow receipts or replace the first generation of source triggers in place."""
    from . import handoff
    from .schema import _execute_schema

    if conn.execute("SELECT count(*) FROM sqlite_master WHERE type='trigger' AND "
                    "name IN ('decision_change_v2','decision_expire','handoff_subject_edit')").fetchone()[0] == 3:
        return
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='decision_change'").fetchone():
        for event in ("change", "expire", "forget", "withdraw_anchor", "edit", "arrival"):
            conn.execute(f"DROP TRIGGER IF EXISTS decision_{event}")
    _execute_schema(conn, handoff.SCHEMA + SCHEMA)


# One event per subject per transaction. The first mutation supplies the baseline.
# The last mutation with a still-sufficient group supplies the causal receipt.
_LOSSES = f"""
    SELECT MAX(d.seq) FROM decision_impacts d WHERE d.pending=1 AND d.supported_until>:now
        AND (SELECT first.supported_until FROM decision_impacts first
             WHERE first.pending=1 AND first.subject=d.subject ORDER BY first.seq LIMIT 1)>:now
        AND NOT EXISTS (SELECT 1 FROM ({_CURRENT}) WHERE valid_until>:now)
    GROUP BY d.subject
"""


def settle(conn, now):
    """Compare the committed states, even when an import inserts successors last."""
    if not conn.execute("SELECT 1 FROM decision_impacts WHERE pending=1 LIMIT 1").fetchone():
        return
    # Bulk imports can deliver a whole version chain in any order. Follow only
    # same-scope receipts. UNION terminates malformed cycles; no live end fails closed.
    conn.execute("""
        UPDATE decision_terms AS t SET current_id=(
            WITH RECURSIVE chain(id) AS (
                SELECT t.current_id UNION SELECT m.superseded_by FROM chain
                JOIN memories m ON m.id=chain.id JOIN memories s ON s.id=t.subject AND s.scope=m.scope
                WHERE m.deleted_at IS NULL AND m.superseded_by IS NOT NULL
            ) SELECT chain.id FROM chain
              JOIN memories s ON s.id=t.subject
              LEFT JOIN memories m ON m.id=chain.id AND m.scope=s.scope
              WHERE (m.id IS NOT NULL AND m.superseded_by IS NULL AND m.deleted_at IS NULL)
                 OR (m.id IS NULL AND NOT EXISTS (SELECT 1 FROM memories x WHERE x.id=chain.id))
              LIMIT 1
        ) WHERE subject IN (SELECT subject FROM decision_impacts WHERE pending=1)
          AND EXISTS (SELECT 1 FROM memories WHERE id=t.current_id AND superseded_by IS NOT NULL)
    """)
    conn.execute("UPDATE decision_impacts SET pending=0,supported_until=NULL, "
                 "replacement_id=(SELECT m.id FROM memories m JOIN memories s ON s.id=subject AND s.scope=m.scope "
                 "WHERE m.id=replacement_id) WHERE seq IN (" + _LOSSES + ")", {"now": now})
    conn.execute("DELETE FROM decision_impacts WHERE pending=1")


def installed(store):
    return bool(store._q("SELECT 1 FROM sqlite_master WHERE type='table' AND name='decision_terms'"))


def live_states(store, scopes, *, now=None, subjects=None) -> dict[str, bool]:
    """Current support of active subjects in exact scopes. Absent IDs have no declared basis.

    Recompute the support horizon at read time. An expiring source needs no write
    to invalidate its decision, and another alternative can make it valid again.
    """
    if not scopes or not installed(store):
        return {}
    now = store._read_time() if now is None else now
    # Start with declared subjects. The opposite join order scans every ordinary
    # fact in a project even when it has only one decision.
    selected = "SELECT DISTINCT subject FROM decision_terms"
    params = []
    if subjects is not None:
        selected += " WHERE subject IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(subjects))
    rows = store._q(
        f"SELECT s.id, EXISTS (SELECT 1 FROM ({_CURRENT}) WHERE valid_until>?) "
        f"FROM ({selected}) d CROSS JOIN memories s ON s.id=d.subject "
        f"WHERE s.scope IN ({','.join('?' * len(scopes))}) AND s.deleted_at IS NULL "
        "AND s.superseded_by IS NULL AND (s.expires_at IS NULL OR s.expires_at>?)",
        (now, *params, *scopes, now))
    return {mid: bool(ok) for mid, ok in rows}


def mark_results(store, rows):
    """Flag fresh direct lookup results before rendering. Never store today's verdict in a record."""
    states = live_states(store, {m.scope for m in rows}, subjects=[m.id for m in rows])
    for m in rows:
        if states.get(m.id) is False:
            m._needs_recheck = True


_ONE = f"""SELECT EXISTS (SELECT 1 FROM ({_CURRENT}) WHERE valid_until>?)
           FROM decision_terms d WHERE d.subject=? LIMIT 1"""


def support_reader(store, now):
    """Check individual authorized rows in the caller's snapshot, including retained predecessors."""
    if not installed(store):
        return lambda mid: None

    def lookup(mid):
        row = store._conn.execute(_ONE, (now, mid)).fetchone()
        return bool(row[0]) if row else None

    return lookup


def support(store, subject):
    """None for no declared basis, otherwise the live support status."""
    with store._snapshot():
        return support_reader(store, store._read_time())(subject)


def record(store, scope, subject, groups):
    row = live_memory(store, scope, subject)
    if row.kind != "decision" and not store._q("SELECT 1 FROM handoffs WHERE task_id=?", (subject,)):
        raise ValueError("id must identify a decision memory or an offered handoff")
    if not isinstance(groups, list) or not 1 <= len(groups) <= 16:
        raise ValueError("basis must contain 1 to 16 alternatives")
    terms = []
    for group_no, group in enumerate(groups):
        if not isinstance(group, list) or not 1 <= len(group) <= 16:
            raise ValueError("each alternative needs 1 to 16 source checks")
        for pos, term in enumerate(group):
            if not isinstance(term, dict) or set(term) - {"source_id", "rule", "minimum"}:
                raise ValueError("invalid source check")
            anchor = term.get("source_id")
            rule = term.get("rule", "receipt")
            minimum = term.get("minimum")
            if not isinstance(anchor, str) or anchor == subject:
                raise ValueError("expected a separate source memory ID")
            if rule == "at_least":
                if type(minimum) is not int or not -(2**63) <= minimum < 2**63:
                    raise ValueError("at_least needs a signed 64-bit integer minimum")
            elif rule not in ("receipt", "same_text") or "minimum" in term:
                raise ValueError("unknown source check or unexpected minimum")
            terms.append((subject, group_no, pos, anchor, rule, minimum))

    existing = store._q("SELECT subject,group_no,position,anchor,rule,minimum FROM decision_terms "
                        "WHERE subject=? ORDER BY group_no,position", (subject,))
    if existing:
        if terms != list(map(tuple, existing)):
            raise ValueError("this memory already has a different basis; create a revised decision")
    else:
        for anchor in {t[3] for t in terms}:
            live_memory(store, scope, anchor)
        store._conn.executemany("INSERT INTO decision_terms(subject,group_no,position,anchor,rule,minimum,current_id) "
                                "VALUES (?,?,?,?,?,?,?4)", terms)
        if not support(store, subject):
            raise ValueError("recording requires at least one sufficient group")
    return inspect(store, scope, subject)


def _checks(store, scope, subjects, now):
    """Explain the predicates in decision_support without returning any source text."""
    if not subjects:
        return {}
    rows = store._q(f"""
        SELECT t.subject, t.group_no, t.anchor AS source_id, m.id AS current_id, t.rule, t.minimum,
            CASE
                WHEN m.id IS NULL OR m.deleted_at IS NOT NULL OR m.superseded_by IS NOT NULL THEN 'unavailable'
                WHEN m.expires_at<=:now THEN 'expired'
                WHEN ({_MATCH}) THEN 'met'
                WHEN t.rule='receipt' THEN 'replaced'
                WHEN t.rule='same_text' THEN 'different_text'
                WHEN CAST(CAST(m.content AS INTEGER) AS TEXT)<>m.content THEN 'not_integer'
                ELSE 'below_minimum'
            END AS status
        FROM decision_terms t JOIN memories s ON s.id=t.subject AND s.scope=:scope
        LEFT JOIN memories m ON m.id=t.current_id AND m.scope=s.scope
        LEFT JOIN memories anchor ON anchor.id=t.anchor AND anchor.scope=s.scope
        WHERE t.subject IN (SELECT value FROM json_each(:subjects))
        ORDER BY t.subject,t.group_no,t.position
    """, {"scope": scope, "subjects": json.dumps(subjects), "now": now})
    by_subject = {}
    for row in rows:
        term = dict(row)
        by_subject.setdefault(term.pop("subject"), []).append(term)
    return by_subject


def inspect(store, scope, subject):
    with store._snapshot():
        live_memory(store, scope, subject)
        terms = _checks(store, scope, [subject], store._read_time()).get(subject, [])
        return {"id": subject, "supported": support(store, subject), "terms": terms}


def _validate_page(limit, offset):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")
    if type(offset) is not int or not 0 <= offset < 2**63:
        raise ValueError("offset must be a nonnegative integer")


_EFFECTS = {(True, False): "would_block", (False, True): "would_recover",
            (True, True): "still_supported", (False, False): "still_blocked"}
_PROJECTED = _sufficient_groups("CASE WHEN t.current_id=:id THEN :replacement ELSE t.current_id END",
                                "WHERE t.subject=d.subject")
_IMPACT = f"""
    WITH direct AS (
        SELECT d.subject,
            EXISTS (SELECT 1 FROM ({_CURRENT}) WHERE valid_until>:now) AS supported,
            EXISTS (SELECT 1 FROM ({_PROJECTED}) WHERE valid_until>:now) AS would_support
        FROM decision_terms d INDEXED BY decision_current
        CROSS JOIN memories s ON s.id=d.subject
        WHERE d.current_id=:id AND d.subject<>:id AND s.scope=:scope
            AND s.deleted_at IS NULL AND s.superseded_by IS NULL
            AND (s.expires_at IS NULL OR s.expires_at>:now)
        GROUP BY d.subject
    )
    SELECT subject, supported, would_support FROM direct
    ORDER BY (supported<>would_support) DESC, supported DESC, subject
"""


def impact(store, scope, source_id, *, replace_with=None, limit=20, offset=0):
    """Preview a withdrawal or supersession of one live source in an exact scope."""
    _validate_page(limit, offset)
    counts = dict.fromkeys(_EFFECTS.values(), 0)
    items = []
    with store._snapshot() as conn:
        live_memory(store, scope, source_id)
        if replace_with is not None:
            if replace_with == source_id:
                raise ValueError("replace_with must be a different memory ID")
            live_memory(store, scope, replace_with)
        if installed(store):
            params = {"id": source_id, "replacement": replace_with, "scope": scope, "now": store._read_time()}
            for index, (mid, before, after) in enumerate(conn.execute(_IMPACT, params)):
                effect = _EFFECTS[before, after]
                counts[effect] += 1
                if offset <= index < offset + limit:
                    items.append({"id": mid, "effect": effect, "supported": bool(before), "would_support": bool(after)})
    total = sum(counts.values())
    end = offset + len(items)
    return {"id": source_id, "replace_with": replace_with, "counts": counts, "total": total, "items": items,
            "more": end < total, "next_offset": end if end < total else None}


def review_queue(store, scope, *, state="blocked", limit=20, offset=0, states=None):
    """Current obligations in one scope, including losses caused only by elapsed time."""
    if state not in ("blocked", "supported", "all"):
        raise ValueError("state must be blocked, supported or all")
    _validate_page(limit, offset)
    now = store._read_time()
    if states is None:
        states = live_states(store, [scope], now=now)
    subjects = sorted((mid for mid, ok in states.items() if state == "all" or ok == (state == "supported")),
                      key=lambda mid: (states[mid], mid))
    page = subjects[offset:offset + limit]
    checks = _checks(store, scope, [mid for mid in page if not states[mid]], now)
    items = []
    for mid in page:
        failures = (t["status"] for t in checks.get(mid, ()) if t["status"] != "met")
        items.append({"id": mid, "supported": states[mid], "reasons": list(dict.fromkeys(failures))})
    end = offset + len(page)
    more = end < len(subjects)
    return {"items": items, "total": len(subjects), "more": more, "next_offset": end if more else None}


def recheck(store, scope, changed_id=None, after=0):
    if type(after) is not int or not 0 <= after < 2**63:
        raise ValueError("after must be a nonnegative integer cursor")
    if changed_id is not None and not isinstance(changed_id, str):
        raise ValueError("changed_id must be a receipt ID")
    if not store._q("SELECT 1 FROM sqlite_master WHERE name='decision_impacts' AND type='table'"):
        return {"rechecks": [], "cursor": after, "more": False}
    rows = store._q(
        "SELECT i.seq,i.subject AS id,i.previous_id,CASE WHEN i.pending=0 THEN i.replacement_id ELSE successor.id "
        "END AS replacement_id FROM decision_impacts i "
        "JOIN memories m ON i.subject=m.id LEFT JOIN memories successor ON successor.id=i.replacement_id "
        "AND successor.scope=m.scope WHERE (i.pending=0 OR i.seq IN (" + _LOSSES + ")) "
        "AND m.scope=:scope AND m.deleted_at IS NULL AND m.superseded_by IS NULL "
        "AND (m.expires_at IS NULL OR m.expires_at>:now) AND i.seq>:after "
        "AND (:changed IS NULL OR i.previous_id=:changed OR (i.replacement_id=:changed "
        "AND (i.pending=0 OR successor.id IS NOT NULL))) ORDER BY i.seq LIMIT 101",
        {"scope": scope, "now": store._read_time(), "after": after, "changed": changed_id})
    page = rows[:100]
    return {"rechecks": [dict(r) for r in page], "cursor": page[-1]["seq"] if page else after,
            "more": len(rows) > len(page)}
