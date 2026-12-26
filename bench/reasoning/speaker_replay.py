"""Replay a speaker-only change on the two frozen LongMemEval retrieval orders.

Run python -m bench.reasoning.speaker_replay DIR with the pinned DIR/lme file.
S and M use the same questions. No search, timing or answer grading is rerun.
"""
import argparse
import gzip
import json
from pathlib import Path
import subprocess
import tempfile

from .data import checked
from .retrieval import speaker

ROOT = Path(__file__).resolve().parents[2]
CLASSIFY = """
#include "native/agent/conversation.h"
#include <iostream>
int main() {
    using namespace teresis::agent::conversation;
    std::string q;
    while (std::getline(std::cin, q)) {
        const auto role = speaker(q);
        std::cout << (role == Role::user ? "user" : role == Role::assistant ? "assistant" : "") << '\\n';
    }
}
"""


def routes(root):
    questions = {r["question_id"]: r["question"] for r in json.loads(checked(root, "lme").read_bytes())}
    with tempfile.TemporaryDirectory() as folder:
        program = Path(folder) / "classify"
        subprocess.run(["c++", "-std=c++20", "-I", ROOT, "-x", "c++", "-", "-o", program],
                       text=True, input=CLASSIFY, check=True)
        lines = "".join(q.replace("\n", " ") + "\n" for q in questions.values())
        output = subprocess.check_output([program], text=True, input=lines)
    order = {}
    for (qid, query), role in zip(questions.items(), output.splitlines(), strict=True):
        if role and role != speaker(query):
            raise ValueError("new role has no frozen result")
        order[qid] = "both" if role else "pair"
    return order


def report(root):
    order = routes(root)
    for name in ("lme", "lme-m"):
        with gzip.open(ROOT / "bench/results/reasoning/retrieval" / f"{name}.jsonl.gz") as stream:
            rows = [r for r in map(json.loads, stream) if not r["absent"]]
        for k, budget in sorted({(r["k"], r["budget"]) for r in rows}):
            cases = [r for r in rows if (r["k"], r["budget"]) == (k, budget)]
            if len(cases) != 470 or len({r["id"] for r in cases}) != 470:
                raise ValueError("expected one row per answerable question")
            for metric in ("all", "intact", "any", "hit"):
                pairs = [(r["methods"]["both"][metric], r["methods"][order[r["id"]]][metric]) for r in cases]
                print(name, k, budget, metric, sum(a for a, _ in pairs), "->", sum(b for _, b in pairs),
                      "gains", sum(b and not a for a, b in pairs), "losses", sum(a and not b for a, b in pairs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    report(parser.parse_args().root)
