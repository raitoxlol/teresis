"""Conservative pairwise preferences for named attributes within one project and task family."""
from __future__ import annotations

import hashlib
import json
import math


def _fit(wins, n):
    """Logistic MAP for a single contrast under a zero-mean unit normal prior."""
    weight = 0.0
    for _ in range(8):
        p = 1 / (1 + math.exp(-weight))
        weight += (wins - n*p - weight) / (1 + n*p*(1-p))
    return weight, 1 / math.sqrt(1 + n*p*(1-p))


def preference(records):
    decisive = [(s, b) for s, b in records if b["vote"] == "selected"]
    if len(decisive) < 2:
        return [], None
    last = decisive[-1][1]
    pair = {last["selected"], last["alternative"]}
    same = [(s, b) for s, b in decisive if {b["selected"], b["alternative"]} == pair]
    if (len(same) < 2 or any(b.get("exception") != last.get("exception") or b["selected"] != last["selected"]
                             for _, b in same) or len({s["source"] for s, _ in same}) != len(same)):
        return [], None
    # Older disagreements veto generalization. Keep at most eight direct references per active rule.
    same = same[-8:]
    outcomes = [int(b["selected"] == last["selected"]) for _, b in same]
    n, wins = len(outcomes), sum(outcomes)
    held_out = [_fit(wins - y, n - 1)[0] for y in outcomes]
    if any((weight > 0) != bool(y) for weight, y in zip(held_out, outcomes)):
        return [], None
    weight, sd = _fit(wins, n)
    def probability(value):
        return round(1/(1+math.exp(-value)), 4)
    return [s for s, _ in same], dict(last, score=probability(weight), replayed=n, majority=wins/n,
                                     interval=[probability(weight - 1.96*sd), probability(weight + 1.96*sd)])


def questions(project, goal, samples):
    """Ask at most one question on a disputed choice. Never turn a dismissal into a preference."""
    seen, votes = set(), {}
    for sample in samples:
        if sample["kind"] != "choice":
            continue
        b = sample["payload"]
        group = sample["family"], sample["facet"]
        root = (*group, sample["task"])
        if root in seen:
            continue
        seen.add(root)
        if b["vote"] != "selected":
            continue
        pair = sorted((b["selected"], b["alternative"]))
        key = (*group, *pair, b.get("exception"))
        if key in votes and votes[key] != b["selected"]:
            token = hashlib.sha256(json.dumps([goal["revision"], key]).encode()).hexdigest()[:24]
            if not project.store._conn.execute(
                "SELECT 1 FROM goal_events WHERE goal=? AND kind='dismiss' AND json_extract(detail,'$.question')=?",
                (goal["id"], token)).fetchone():
                return [dict(id=token, family=group[0], facet=group[1], options=pair)]
        votes[key] = b["selected"]
    return []
