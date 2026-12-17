"""Experimental, read-only evidence retrieval for small project handoffs."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, replace

from . import answers, entities, rendering, text
from .facts import ScopeFacts
from .memory import Memory
from .project import Project
from .store import MemoryStore

_EXCLUDED = ("episode", "candidate", "capture")


def _terms(s: str) -> set[str]:
    return {text.porter_stem(t) for t in text.tokens(s)}


def _title(row: Memory) -> str:
    heading, sep, _ = row.content.partition("\n")
    title = row.meta.get("title") or (heading if sep and len(heading.split()) <= 12 else "")
    if not isinstance(title, str):
        return ""
    return text.normalize(re.sub(r"\s*\([^()]*\)$", "", title))


def _subject(row: Memory) -> str:
    subject = row.meta.get("subject")
    if isinstance(subject, str) and subject.strip():
        return text.normalize(subject)
    # A leading name in a short assertion, not every name mentioned in it.
    if len(row.content.split()) <= 24:
        for entity in entities.extract(row.content):
            if row.content.startswith(entity.name):
                return entity.key
    return ""


@dataclass(frozen=True)
class Plan:
    ranked: tuple[str, ...]
    operator: str
    witnesses: tuple[str, ...] = ()


def recall_evidence(project: Project, query: str, *, k: int = 5) -> dict:
    """Return candidate evidence, not verified facts. Recheck citations before acting."""
    if not query.strip() or type(k) is not int or not 1 <= k <= 50:
        raise ValueError("provide a question and a limit between 1 and 50")
    with project._access():
        store, scope = project.store, project.scope
        view = ScopeFacts(store, scope, bulk=True)
        index = _WitnessIndex(store, scope, view=view)
        rest = []
        base = store.recall(query, scope=scope, inherit=False, k=k, touch=False,
                            lexical_only=True, exclude_kinds=_EXCLUDED, rest=rest)
        # A tag or a private search suffix alone cannot justify quoting a hit.
        terms = _terms(query)
        anchors = [m for m in base + rest if m.id in index.rows
                   and terms & (index.terms[m.id] | _terms(m.key or ""))]
        plan = index.plan(query, anchors, k=k)
        items = [{"scope": scope, "id": i, "revision": index.revisions[i],
                  "content": rendering.prompt_text(index.rows[i].content)}
                 for i in plan.ranked]
        return {"operator": plan.operator, "witnesses": list(plan.witnesses), "items": items}


class _WitnessIndex:
    """One immutable snapshot. Only the offline benchmark uses unprojected rows."""

    def __init__(self, store: MemoryStore, scope: str, *, as_of: float | None = None, view: ScopeFacts | None = None):
        rows = store.recall(scope=scope, inherit=False, as_of=as_of, k=10_001, touch=False,
                            exclude_kinds=_EXCLUDED if view is not None else None)
        if len(rows) > 10_000:
            raise ValueError("snapshot exceeds prototype capacity")
        self.revisions = {}
        if view is not None:
            visible = []
            for m in rows:
                if m.scope == scope and (record := answers._record(view, m)):
                    self.revisions[m.id] = record.revision
                    shown = record.memory
                    # Restore only the heading boundary, never unprojected text.
                    first, sep, _ = m.content.partition("\n")
                    heading = rendering.prompt_text(first)
                    if sep and heading and shown.content.startswith(heading + " "):
                        split = len(heading)
                        shown = replace(shown, content=shown.content[:split] + "\n" + shown.content[split + 1:])
                    visible.append(shown)
            rows = visible
        self.rows = {m.id: m for m in rows}
        self.terms = {m.id: _terms(m.content) for m in rows}
        self.postings = defaultdict(list)
        self.timelines = defaultdict(list)
        self.subjects = {}
        self.links = defaultdict(dict)
        titles = defaultdict(list)
        for m in sorted(rows, key=lambda m: (m.created_at, m.content, m.id)):
            for term in self.terms[m.id]:
                self.postings[term].append(m.id)
            title = _title(m)
            if title and _terms(title):
                titles[title].append(m.id)
            if (not title or m.meta.get("subject")) and (subject := _subject(m)):
                self.subjects[m.id] = subject
                self.timelines[subject].append(m.id)

        # Invert exact, whole title mentions in either direction. A candidate
        # with *zero* query overlap may be the row that resolves a reference.
        unique = defaultdict(list)
        for title, ids in titles.items():
            if len(ids) == 1:
                unique[title.split()[0]].append((title, ids[0]))
        links = 0
        if unique:
            for m in rows:
                content = m.content
                if not m.meta.get("title") and _title(m):
                    content = content.partition("\n")[2]
                body = f" {text.normalize(content)} "
                for word in set(body.split()) & unique.keys():
                    for title, other in unique[word]:
                        if m.id != other and f" {title} " in body:
                            prior = self.links[m.id].get(other, "")
                            if not prior:
                                links += 1
                                if links > 100_000:
                                    raise ValueError("too many references for a project snapshot")
                            if len(title.split()) > len(prior.split()):
                                self.links[m.id][other] = self.links[other][m.id] = title

    def _time_join(self, query, seeds):
        # Bind the latest observation of the focus, not the newest mention
        # of the actor. Bracket it even when the downstream state is implicit.
        parts = re.split(r"\b(before|after)\b", query.casefold(), maxsplit=1)
        focus = _terms(parts[0])
        landmark = _terms(parts[2]) if len(parts) == 3 else set()
        if not focus or not focus <= self.postings.keys():
            return ()
        # Either endpoint can be the easier one to retrieve.
        if not any(focus <= self.terms[i] or (landmark and landmark <= self.terms[i]) for i in seeds):
            return ()
        events = min((self.postings[t] for t in sorted(focus)), key=len)

        def time(i):
            return self.rows[i].created_at

        mentions = [i for i in events if focus <= self.terms[i]]
        if not mentions:
            return ()
        head = mentions[-1]
        if len(mentions) > 1 and time(head) == time(mentions[-2]):
            return ()
        actor = self.subjects.get(head)
        if not actor or focus <= _terms(actor):
            return ()
        history = self.timelines[actor]
        if len({time(i) for i in history}) != len(history):
            return ()
        if len(parts) == 3:
            matches = [i for i in history if landmark and landmark <= self.terms[i]]
            if not matches:
                return ()
            pivot = matches[-1]
            if parts[1] == "before":
                neighbor = next((i for i in reversed(history) if time(i) < time(pivot)), None)
            else:
                neighbor = next((i for i in history if time(i) > time(pivot)), None)
            return tuple(dict.fromkeys((head, pivot, neighbor) if neighbor else (head, pivot)))
        states = [i for i in history if not focus <= self.terms[i]]
        before = [i for i in states if time(i) < time(head)]
        after = [i for i in states if time(i) > time(head)]
        if before or after:
            return (head, *after[-1:], *before[-1:])
        return ()

    def _joins(self, query, seeds):
        """Score a pair by what the second row supplies *given* the first."""
        n = len(self.rows)
        terms = _terms(query)
        covered = set().union(*(self.terms[i] for i in seeds))
        idf = {t: math.log1p(n / len(self.postings[t])) for t in sorted(terms) if t in self.postings}
        for rank, seed in enumerate(seeds):
            seen = self.terms[seed]
            if not terms & seen and not (seed in self.revisions and terms & _terms(self.rows[seed].key or "")):
                continue
            # A direct reference is stronger than incidental word overlap.
            # For the latter demand a rare bridge AND new query evidence.
            bridges = {}
            for term in seen - terms:
                ids = self.postings[term]
                if 2 <= len(ids) <= math.sqrt(n):
                    for i in ids:
                        bridges[i] = min(bridges.get(i, n), len(ids))
            for i in bridges.keys() | self.links.get(seed, {}).keys():
                if i in seeds:
                    continue
                gain = sum(w for t, w in idf.items() if t not in seen and t in self.terms[i])
                title = self.links.get(seed, {}).get(i)
                if title:
                    strength = math.log1p(n) * min(2, len(title.split()))
                    op = "reference"
                elif gain and (terms - covered) & self.terms[i]:
                    strength = math.log1p(n / bridges[i])
                    op = "residual"
                else:
                    continue
                yield (strength + gain) / (rank + 1), seed, i, op

    def plan(self, query: str, baseline: list[Memory], k: int = 5) -> Plan:
        if k < 1:
            raise ValueError("k must be positive")
        ids = tuple(m.id for m in baseline[:k])
        if any(i not in self.rows for i in ids):
            raise ValueError("baseline and snapshot disagree")
        if not ids or k < 3 or not _terms(query):
            return Plan(ids, "identity")
        keep = k // 2 + 1
        seeds = ids[:keep]
        chain = self._time_join(query, seeds)
        if len(chain) > 1:
            ranked = tuple(dict.fromkeys((*chain, *ids)))[:k]
            return Plan(ranked, "timeline", chain)

        # Preserve a strict majority of the first-stage ranking. A weak
        # lexical bridge may spend one slot, but never two.
        pairs = sorted(self._joins(query, seeds),
                       key=lambda p: (-p[0], self.rows[p[2]].content, p[2]))
        if not pairs:
            return Plan(ids, "identity")
        _, seed, target, op = pairs[0]
        extra = [target]
        if op == "reference":
            extra.extend(i for _, parent, i, kind in pairs if kind == op and parent == seed)
        chosen = tuple(dict.fromkeys(extra))[:k - len(seeds)]
        ranked = tuple(dict.fromkeys((*seeds, *chosen, *ids)))[:k]
        return Plan(ranked, op, (seed, *chosen))
