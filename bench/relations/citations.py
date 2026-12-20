"""Prove exact locations, invalidation and re-attribution on real messages."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile

from teresis.agent_store import AgentStore, Entry
from .development import load

SCOPE = "transcript"
ROLES = ("speaker", "last-word")


def transcript(root):
    items = load(root/"locomo10.json")
    lines, expected = {}, {r: {} for r in ROLES}
    for i, sample in enumerate(items):
        conversation = sample["conversation"]
        for session, turns in conversation.items():
            if not re.fullmatch(r"session_\d+", session):
                continue
            for j, turn in enumerate(turns):
                key = f"{i}/{session}/{j}"
                speaker, msg = turn["speaker"], turn.get("text", "")
                prefix = speaker + ": "
                lines[key] = prefix+msg
                expected["speaker"][key] = (speaker, 0)
                words = list(re.finditer(r"\w+", msg))
                if words:
                    last = words[-1]
                    offset = len((prefix+msg[:last.start()]).encode())
                    expected["last-word"][key] = (last.group(), offset)
    if len(items) != 10 or len(lines) != 5882:
        raise ValueError("missing messages")
    return lines, expected


def attribute(db, request, expected):
    rules, labels = [], []
    for role, records in expected.items():
        for key, (value, offset) in records.items():
            quote = db.get(key).quote(value, offset)
            rules.append(Entry.quoted_relation(SCOPE, key, role, [quote]))
            labels.append((role, key))
    saved = db.write(request, rules)
    return saved.revision, dict(zip(labels, saved.ids, strict=True))


def verify(db, lines, expected, at, sources, rules):
    digest = hashlib.sha256()
    for role in ROLES:
        every = db.resolve_many(SCOPE, sorted(lines), [role], at=at).answers
        for key in sorted(lines):
            proof = db.resolve(SCOPE, key, [role], at=at)
            if every[key] != (proof.status, proof.value):
                raise ValueError("single and batch disagree")
            if key not in expected[role] or not rules:
                if (proof.status, proof.value, proof.inputs) != ("missing", None, None):
                    raise ValueError("unexpected answer")
                continue
            value, offset = expected[role][key]
            ids = [rules[role, key], sources[key]]
            if (proof.status, proof.value, proof.inputs) != ("resolved", value, ids):
                raise ValueError("incorrect attribution")
            step, = proof.steps
            report, = step.reports
            if (report.key, report.id, report.text, report.offset) != (key, sources[key], value, offset):
                raise ValueError("invalid source")
            if not lines[key].encode().startswith(report.text.encode(), report.offset):
                raise ValueError("quote outside message")
            digest.update(json.dumps([role, key, ids, value, offset]).encode())
    return digest.hexdigest()


def run(root, path):
    lines, expected = transcript(root)
    names = sorted(lines)
    with AgentStore(path) as db:
        saved = db.write("import", [Entry(k, lines[k]) for k in names])
        originals = dict(zip(names, saved.ids, strict=True))
        first, rules = attribute(db, "declarations", expected)
        proof = db.resolve(SCOPE, names[0], ["speaker"])
        receipt = db.observe("read", "agent", proof.keys+["credit"], version=first)
        db.publish("save", "agent", [Entry("credit", proof.value, proof.inputs)], receipt=receipt.revision)
        db.checkpoint()
    with AgentStore(path) as db:
        before = verify(db, lines, expected, first, originals, rules)
        states = {r: db.resolve_many(SCOPE, names, [r]) for r in ROLES}
        updated = {k: s+"\nEdited." for k, s in lines.items()}
        replacements = {}
        steps = changes = checks = 0
        for i in range(0, len(names), 256):
            part = names[i:i+256]
            result = db.write(f"edit/{i}", [Entry(k, updated[k]) for k in part])
            replacements.update(zip(part, result.ids, strict=True))
            for role in ROLES:
                states[role] = db.refresh(states[role])
                changed = {k: ("missing", None) for k in part if k in expected[role]}
                if states[role].changes != changed:
                    raise ValueError("incorrect invalidations")
                answers = states[role].answers
                for k in names:
                    wanted = (("missing", None) if k in replacements or k not in expected[role]
                              else ("resolved", expected[role][k][0]))
                    if answers[k] != wanted:
                        raise ValueError("incorrect answer after edit")
                changes += len(changed)
                checks += len(names)
            steps += 1
        if db.get("credit").id or "credit" not in {p.key for p in db.sync("agent").pending}:
            raise ValueError("dependent conclusion survived an edit or did not notify its reader")
        middle = result.revision
        last, renewed = attribute(db, "renew", expected)
        for role in ROLES:
            if set(db.refresh(states[role]).changes) != set(expected[role]):
                raise ValueError("missed re-attribution")
        after = verify(db, updated, expected, last, replacements, renewed)
        db.compact(keep_revisions=last-first+1)
    with AgentStore(path) as db:
        verify(db, updated, expected, middle, replacements, {})
        if (before != verify(db, lines, expected, first, originals, rules) or
                after != verify(db, updated, expected, last, replacements, renewed)):
            raise ValueError("replay changed evidence")
    return dict(messages=len(names), quotes={role: len(expected[role]) for role in ROLES},
                edit_groups=steps, checked=checks, invalidated=changes, reissued=len(renewed),
                original_sha256=before, renewed_sha256=after)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("scratch", type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch) as tmp:
        print(json.dumps(run(args.root, Path(tmp)/"quotes.agent"), indent=2))
