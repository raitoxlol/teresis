"""Bounded, extractive idle work over the store's existing local evidence."""

from __future__ import annotations

import json
from collections import defaultdict
from time import monotonic

from . import claims
from .embed import unpack
from .hermes_capture import NATIVE
from .memory import Memory
from .schema import CONSOLIDATION_TRIGGERS, _execute_schema

_PEERS = 64
_EDGE_LIMIT = 6
_LINK_SCAN_LIMIT = 128
_MAX_VECTOR_BYTES = 8192 * 4
_MAX_CLAIM_CHARS = 2000
_ELIGIBLE = "m.kind NOT IN ('candidate', 'blocked') AND m.source IS NOT ?"
_FIELDS = f"""m.id, m.scope, m.kind, substr(m.content, 1, {_MAX_CLAIM_CHARS + 1}) AS content,
              v.model, CASE WHEN length(v.vec) BETWEEN 4 AND {_MAX_VECTOR_BYTES}
              AND length(v.vec)%4=0 AND typeof(v.vec)='blob' THEN v.vec END AS vec"""


def _entities(c, mid):
    return {r[0] for r in c.execute(
        "SELECT entity_key FROM memory_entities WHERE memory_id=? ORDER BY weight DESC, entity_key LIMIT 8",
        (mid,),
    )}


def _links(store, c, mid):
    active, params = store._active_sql()
    rows = f"FROM memories m LEFT JOIN vectors v ON v.memory_id=m.id WHERE {active} AND {_ELIGIBLE}"
    valid = [*params, NATIVE]
    subject = c.execute(f"SELECT m.rowid, {_FIELDS} {rows} AND m.id=?", [*valid, mid]).fetchone()
    if subject is None:
        return 0, 0
    # A bounded row neighbourhood gives dense clusters a way to form without a shared entity.
    # Each entity also supplies a bounded, indexed prefix, connecting distant neighbourhoods.
    rid = subject["rowid"]
    entities = _entities(c, mid)
    ids = {r[0] for key in sorted(entities) for r in c.execute(
        "SELECT memory_id FROM memory_entities WHERE entity_key=? ORDER BY rowid LIMIT 12", (key,),
    )}
    peers = c.execute(
        "WITH candidates AS (SELECT id FROM memories WHERE rowid BETWEEN ? AND ? "
        f"UNION SELECT value FROM json_each(?)) SELECT m.rowid, {_FIELDS} FROM candidates "
        "CROSS JOIN memories m ON m.id=candidates.id LEFT JOIN vectors v ON v.memory_id=m.id "
        f"WHERE {active} AND {_ELIGIBLE} AND m.scope=? AND m.id!=?",
        [rid - _PEERS // 2, rid + _PEERS // 2, json.dumps(sorted(ids)), *valid, subject["scope"], mid],
    )
    vector = unpack(subject["vec"]) if subject["vec"] else ()
    groups = defaultdict(list)
    for peer in peers:
        other, text = peer["id"], peer["content"]
        old = subject["content"]
        if (subject["kind"] == peer["kind"] and peer["kind"] != "episode"
                and max(len(old), len(text)) <= _MAX_CLAIM_CHARS
                and (claims.relation(old, text, allow_cue_relaxation=False, symmetric_qualifiers=True)
                     or claims.relation(text, old, allow_cue_relaxation=False, symmetric_qualifiers=True))):
            groups["conflict"].append((1.0, peer["rowid"], other))
            continue
        shared = len(entities & _entities(c, other)) if entities else 0
        blob = peer["vec"]
        similarity = 0.0
        if vector and blob and peer["model"] == subject["model"] and len(blob) == len(vector) * 4:
            similarity = sum(a * b for a, b in zip(vector, unpack(blob)))
        if similarity >= (0.58 if shared else 0.73) or shared >= 2:
            groups["bridge"].append((min(1.0, max(similarity, 0.55) + min(shared, 3) * 0.07),
                                     peer["rowid"], other))
    counts = {}
    for kind, candidates in groups.items():
        best = sorted(candidates, key=lambda item: (-item[0], item[1]))[:_EDGE_LIMIT]
        c.executemany("INSERT INTO consolidation_links VALUES (?, ?, ?, ?)",
                      ((mid, other, kind, strength) for strength, _, other in best))
        counts[kind] = len(best)
    return counts.get("bridge", 0), counts.get("conflict", 0)


def batch(store, *, limit, time_budget_s):
    if not 1 <= limit <= 128 or not 0 < time_budget_s <= 5:
        raise ValueError("limit must be 1–128 and time_budget_s must be positive and at most 5")
    deadline = monotonic() + time_budget_s
    with store._write() as c:
        state = c.execute("SELECT cursor, ceiling FROM consolidation_state").fetchone()
        if state is None:
            _execute_schema(c, CONSOLIDATION_TRIGGERS)
            c.execute("INSERT INTO consolidation_state VALUES (1,"
                      " coalesce((SELECT min(rowid)-1 FROM memories), 0),"
                      " coalesce((SELECT max(rowid) FROM memories), 0))")
            state = c.execute("SELECT cursor, ceiling FROM consolidation_state").fetchone()
        cursor, ceiling = state
        initial = c.execute("SELECT rowid, id FROM memories WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT ?",
                            (cursor, ceiling, limit)).fetchall()
        if not initial and cursor < ceiling:
            cursor = ceiling
        pending = initial or c.execute(
            "SELECT NULL, memory_id FROM consolidation_dirty ORDER BY rowid LIMIT ?", (limit,),
        ).fetchall()
        processed = bridges = conflicts = 0
        for rid, mid in pending:
            if processed and monotonic() >= deadline:
                break
            c.execute("DELETE FROM consolidation_links WHERE source=?", (mid,))
            b, f = _links(store, c, mid)
            bridges += b
            conflicts += f
            c.execute("DELETE FROM consolidation_dirty WHERE memory_id=?", (mid,))
            if rid is not None:
                cursor = rid
            processed += 1
        c.execute("UPDATE consolidation_state SET cursor=? WHERE cursor!=?", (cursor, cursor))
        more = cursor < ceiling or bool(c.execute("SELECT 1 FROM consolidation_dirty LIMIT 1").fetchone())
    return {"processed": processed, "bridges": bridges, "conflicts": conflicts, "more": more}


def conflicts(store, scope, limit):
    if not 1 <= limit <= 128:
        raise ValueError("limit must be 1–128")
    if not store._local_ranking:
        return []
    scope_where, scope_params = store._scope_filter(scope, False)
    active_m, params_m = store._active_sql("m")
    active_p, params_p = store._active_sql("p")
    with store._snapshot() as c:
        # Without statistics SQLite can walk the entire scope for a handful of links.
        # Include bridges in the probe so it stops after at most 129 links.
        large = c.execute("SELECT 1 FROM consolidation_links LIMIT 1 OFFSET ?", (_LINK_SCAN_LIMIT,)).fetchone()
        # Large graphs can start from the requested scope. Always join the target
        # after the link to avoid enumerating every same-scope pair.
        join = "JOIN" if large else "CROSS JOIN"
        rows = c.execute(
            "SELECT DISTINCT min(l.source, l.target), max(l.source, l.target) FROM consolidation_links l "
            f"{join} memories m ON m.id=l.source CROSS JOIN memories p ON p.id=l.target AND p.scope=m.scope "
            f"WHERE l.kind='conflict' AND {scope_where} AND {active_m} AND {active_p} ORDER BY 1, 2 LIMIT ?",
            [*scope_params, *params_m, *params_p, limit],
        ).fetchall()
    return [tuple(row) for row in rows]


def expand(store, scored, where, params, explain):
    if not scored or not scored[0].score:
        return scored
    scores = {m.id: m for m in scored}
    head = scored[:5]
    paths = {}
    edges = {}
    with store._snapshot() as c:
        # Look up at most five IDs first. Without ANALYZE, SQLite can otherwise
        # scan the entire scope to check which anchors are visible.
        anchors = {row[0] for row in c.execute(
            f"WITH head(id) AS (VALUES {','.join('(?)' for _ in head)}) "
            f"SELECT m.id FROM head CROSS JOIN memories m ON m.id=head.id WHERE {where}",
            [*(m.id for m in head), *params],
        )}

        def neighbours(mid):
            if mid not in edges:
                # Read bridge IDs before looking up peer memories. Without ANALYZE, SQLite can otherwise
                # scan the whole scope for each neighbour query.
                edges[mid] = c.execute(
                    "WITH peers AS ("
                    " SELECT target AS id, strength FROM consolidation_links WHERE source=? AND kind='bridge'"
                    " UNION ALL SELECT * FROM (SELECT l.source, l.strength FROM consolidation_links l"
                    " CROSS JOIN memories m ON m.id=l.source WHERE l.target=? AND l.kind='bridge'"
                    " AND m.scope=(SELECT scope FROM memories WHERE id=?)"
                    f" AND {where} ORDER BY l.strength DESC, l.source LIMIT {_EDGE_LIMIT})"
                    ") SELECT m.*, max(peers.strength) AS bridge_strength"
                    " FROM peers CROSS JOIN memories m ON m.id=peers.id"
                    " JOIN memories a ON a.id=? AND a.scope=m.scope"
                    f" WHERE {where} GROUP BY m.id ORDER BY bridge_strength DESC, m.rowid LIMIT {_EDGE_LIMIT}",
                    [mid, mid, mid, *params, mid, *params],
                ).fetchall()
            return edges[mid]

        for anchor in head:
            if anchor.id not in anchors:
                continue
            for first in neighbours(anchor.id):
                candidates = [(first, first["bridge_strength"], 1, None)]
                candidates += [(second, first["bridge_strength"] * second["bridge_strength"], 2, first["id"])
                               for second in neighbours(first["id"])]
                for peer, strength, hops, via in candidates:
                    mid = peer["id"]
                    if mid in anchors:
                        continue
                    support = anchor.score * strength * (0.52 if hops == 1 else 0.39)
                    if mid not in paths or support > paths[mid][0]:
                        paths[mid] = support, peer, anchor.id, hops, via
    for mid, (support, row, anchor, hops, via) in paths.items():
        existing = scores.get(mid)
        mem = existing or Memory.from_row(row)
        if existing:
            mem.score = round(existing.score + support * 0.10, 6)
        else:
            mem.score = round(support, 6)
            scored.append(mem)
        if explain:
            mem.why = {**(mem.why or {}), "consolidation": {"anchor": anchor, "hops": hops, "via": via}}
    scored.sort(key=lambda m: m.score or 0, reverse=True)
    return scored
