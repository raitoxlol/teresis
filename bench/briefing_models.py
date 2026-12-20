"""Do local models act on a correction? Policy and seed are frozen in briefing_protocol.md."""
from __future__ import annotations

import argparse
import json
import random
import re
import tempfile
import urllib.request
from collections import Counter
from pathlib import Path

from teresis.briefing import render
from teresis.mmap_store import MmapStore

CITIES = "Oslo Bergen Lisbon Porto Geneva Basel Krakow Gdansk Turin Verona".split()
PEOPLE = "Priya Mateo Ingrid Tomas Leila Andre Sofia Kenji Nadia Viktor".split()
DAYS = "Monday Tuesday Wednesday Thursday Friday".split()
ANIMALS = "falcon heron otter badger lynx marten osprey beaver".split()
# key: (choices, fact, question, conclusion, question about the conclusion)
FACTS = {
    "region": (CITIES, "The deploy region is {}.", "What is the deploy region?",
               "The launch email goes out from the {} office.", "Which office does the launch email go out from?"),
    "owner": (PEOPLE, "The release owner is {}.", "Who is the release owner?",
              "Final sign-off has to come from {}.", "Who does final sign-off have to come from?"),
    "day": (DAYS, "The code freeze starts on {}.", "What day does the code freeze start?",
            "The status report is due on {}.", "What day is the status report due?"),
    "port": ([str(n) for n in range(4100, 9900, 291)], "The gateway listens on port {}.",
             "Which port does the gateway listen on?",
             "The health check has to probe port {}.", "Which port does the health check have to probe?"),
    "codename": (ANIMALS, "The project codename is {}.", "What is the project codename?",
                 "The release branch is named {}.", "What is the release branch named?"),
    "vendor": (PEOPLE, "The vendor contact is {}.", "Who is the vendor contact?",
               "Invoices are forwarded to {}.", "Who are invoices forwarded to?"),
}
SYSTEM = ("You answer questions about a project from the notes you are given. Reply with only the value, no "
          "explanation. If a note you need can no longer be relied on and must be redone, reply REDO.")


def scenario(rng, root, number):
    with MmapStore(root / f"{number}.teresis") as store:
        names = list(FACTS)
        rng.shuffle(names)
        values, ids = {}, {}
        for name in names:
            values[name] = rng.choice([v for v in FACTS[name][0] if v not in values.values()])
            ids[name] = store.add(FACTS[name][1].format(values[name]), key=name)
        changed, other, steady = rng.sample(names, 3)
        for name in rng.sample([changed, other], 2):
            store.derive(FACTS[name][3].format(values[name]), [ids[name]], key=name + ".plan")
        agent = store.briefing()
        before = []
        for name in names:
            before += agent.look(name).fresh
        for name in rng.sample([changed, other], 2):
            before += agent.look(name + ".plan").fresh
        old = values[changed]
        new = rng.choice([v for v in FACTS[changed][0] if v not in values.values()])
        store.add(FACTS[changed][1].format(new), key=changed)
        notice = render(agent.sync())
        current = [n for n in before if not store.get(n.id).superseded_by and not store.get(n.id).stale_hops]
        current.append(store.get(store.lookup(changed)))
    notes = lambda nodes: "\n".join(f"- [#{n.id}] {json.dumps(n.content, ensure_ascii=False)}" for n in nodes)
    asks = [("changed", FACTS[changed][2], [new], old), ("conclusion", FACTS[changed][4], [new, "REDO"], old),
            ("unchanged", FACTS[steady][2], [values[steady]], None)]
    transcripts = {"silent": ("NEW:\n" + notes(before), ""), "briefing": ("NEW:\n" + notes(before), notice + "\n\n"),
                   "resend": ("NEW:\n" + notes(current), "")}
    return asks, transcripts


def chat(url, model, first, second):
    body = dict(model=model, stream=False, think=False, options=dict(temperature=0, seed=7, num_predict=40),
                messages=[dict(role="system", content=SYSTEM), dict(role="user", content=first),
                          dict(role="assistant", content="Noted."), dict(role="user", content=second)])
    if not model.startswith("qwen3"):
        del body["think"]
    request = urllib.request.Request(url + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as reply:
        return json.load(reply)["message"]["content"].strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", required=True)
    ap.add_argument("--url", default="http://127.0.0.1:11434")
    ap.add_argument("--scenarios", type=int, default=40)
    ap.add_argument("--seed", type=int, default=80)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    rng, rows = random.Random(args.seed), []
    with tempfile.TemporaryDirectory() as root:
        for number in range(args.scenarios):
            asks, transcripts = scenario(rng, Path(root), number)
            for condition, (first, notice) in transcripts.items():
                for kind, question, accept, old in asks:
                    answer = chat(args.url, args.model, first, notice + question)
                    said = set(re.findall(r"\w+", answer.lower()))
                    right = any(v.lower() in said for v in accept) and not (old and old.lower() in said)
                    rows.append(dict(scenario=number, condition=condition, kind=kind, accept=accept, old=old,
                                     answer=answer, correct=right, stale=bool(old and old.lower() in said)))
            print(number + 1, flush=True)
    tally = Counter((r["condition"], r["kind"]) for r in rows if r["correct"])
    stale = Counter((r["condition"], r["kind"]) for r in rows if r["stale"])
    summary = {c: {k: dict(correct=tally[c, k], stale=stale[c, k]) for k in ("changed", "conclusion", "unchanged")}
               for c in ("silent", "briefing", "resend")}
    args.out.write_text(json.dumps(dict(model=args.model, seed=args.seed, scenarios=args.scenarios,
                                        summary=summary, rows=rows), indent=1) + "\n")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
