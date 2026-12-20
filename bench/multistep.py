"""Historical two-turn repair evaluation. Run from a full checkout on Linux."""
import json
from pathlib import Path
import re
import sys
import tempfile
import time
import urllib.request

from agent_repair import git, run
from teresis.agent_store import AgentStore, Entry
from teresis.embed import OllamaEmbedder

TASKS = Path(__file__).with_name("multistep_tasks.txt")
encoder = OllamaEmbedder("all-minilm", "http://127.0.0.1:11434", no_redirect=True)


def emit(**row):
    print(json.dumps(row), flush=True)


def index(source, db, request, cache):
    lines = source.splitlines()
    blocks = ["\n".join(lines[i:i+24]) for i in range(0, len(lines), 24)]
    missing = list(dict.fromkeys(b for b in blocks if b.strip() and b not in cache))
    for i in range(0, len(missing), 32):
        batch = missing[i:i+32]
        cache.update(zip(batch, encoder.embed(batch), strict=True))
    entries = [Entry(str(i*24+1), b, vector=cache[b]) for i, b in enumerate(blocks) if b.strip()]
    db.write(request, entries)


def retrieve(db, query, mode):
    vec = () if mode == "text" else encoder.embed([query])[0]
    return db.search("" if mode == "vector" else query, vector=vec, expanded=True, k=5)


def numbered(hits):
    return "\n".join(f"{i} {line}" for hit in hits
                     for i, line in enumerate(hit.text.splitlines(), int(hit.key)))[:3000]


def model(prompt):
    payload = dict(model="qwen2.5:3b", prompt=prompt, format="json", stream=False,
                   options=dict(seed=7, temperature=0, num_ctx=4096, num_predict=160))
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate",
                                 data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as response:
        return json.load(response)


def repair(root, module, test, expected, problem, arm, first, cache):
    file = root / module
    feedback = ""
    hits = first
    for turn in (1, 2):
        context = numbered(hits)
        prompt = ("Fix " + module + ". Return JSON with integer start and end (inclusive line numbers), "
                  "string replacement (no line numbers, preserve indentation) and string search "
                  "(follow-up query if the edit fails). Only edit displayed lines. Do not disable checks.\n"
                  + problem + feedback + "\nSource excerpts:\n" + context)
        start = time.monotonic()
        stats = dict(arm=arm, turn=turn, windows=[int(h.key) for h in hits])
        try:
            raw = model(prompt)
        except (TimeoutError, OSError) as exc:
            yield dict(stats, outcome=type(exc).__name__, seconds=round(time.monotonic()-start, 3))
            return
        stats.update(prompt=raw["prompt_eval_count"], generated=raw["eval_count"])
        search = problem
        lines = file.read_text().splitlines()
        shown = {int(n) for n in re.findall(r"^(\d+) ", context, re.M)}
        try:
            edit = json.loads(raw["response"])
            if isinstance(edit.get("search"), str) and edit["search"].strip():
                search = edit["search"][:500]
            a, b, change = edit["start"], edit["end"], edit["replacement"]
            if (type(a) is not int or type(b) is not int or not isinstance(change, str)
                    or not 1 <= a <= b <= len(lines) or not set(range(a, b+1)) <= shown
                    or change.splitlines() == lines[a-1:b]):
                raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError):
            outcome = "invalid edit"
            feedback = "\nThe previous edit was invalid. Choose a displayed range and supply changed code."
        else:
            lines[a-1:b] = change.splitlines()
            file.write_text("\n".join(lines) + "\n")
            count, log = run(root, test)
            outcome = "passed" if count == expected else "failed tests"
            feedback = f"\nEdited lines {a} through {b}. New test output:\n" + log[-900:]
        yield dict(stats, outcome=outcome, seconds=round(time.monotonic()-start, 3))
        if outcome == "passed" or turn == 2:
            return
        with AgentStore(root.parent / (arm + ".agent")) as db:
            index(file.read_text(), db, "edited", cache)
            hits = retrieve(db, search, arm)


def task(commit, module, test, root, order, check):
    for path in git("ls-tree", "-r", "--name-only", commit+"^", "src/teresis").decode().splitlines():
        if path.endswith(".py"):
            (root / path).parent.mkdir(exist_ok=True, parents=True)
            (root / path).write_bytes(git("show", commit+"^:"+path))
    (root / "tests").mkdir()
    (root / test).write_bytes(git("show", commit+":"+test))
    source = (root / module).read_bytes()
    parent, failure = run(root, test)
    (root / module).write_bytes(git("show", commit+":"+module))
    reference, _ = run(root, test)
    (root / module).write_bytes(source)
    valid = not parent and "FAILED (" in failure and bool(reference)
    emit(commit=commit, valid=valid, parent=parent, reference=reference)
    if not valid or check:
        return
    problem = git("show", "-s", "--format=%s", commit).decode() + failure[-900:]
    cache = {}
    with AgentStore(root.parent / "parent.agent") as db:
        index(source.decode(), db, "parent", cache)
        db.checkpoint()
    with AgentStore(root.parent / "parent.agent") as db:
        ranks = {mode: retrieve(db, problem, mode) for mode in ("text", "vector", "hybrid")}
    # Only the grader sees changed ranges.
    diff = git("diff", "-U0", commit+"^", commit, "--", module).decode()
    gold = set()
    for start, count in re.findall(r"^@@ -(\d+)(?:,(\d+))? ", diff, re.M):
        a = max(1, int(start))
        gold.update(range(a, a + max(1, int(count or 1))))
    for mode, hits in ranks.items():
        starts = [int(hit.key) for hit in hits]
        emit(commit=commit, ranking=mode, windows=starts,
             overlap=[bool(gold.intersection(range(i, i+24))) for i in starts])
    if "--rank-only" in sys.argv:
        return
    for arm in order:
        (root / module).write_bytes(source)
        for row in repair(root, module, test, reference, problem, arm, ranks[arm], cache):
            emit(commit=commit, **row)


if __name__ == "__main__":
    for i, line in enumerate(TASKS.read_text().splitlines()):
        with tempfile.TemporaryDirectory() as work:
            arms = ["text", "hybrid"]
            task(*line.split(), Path(work)/"project", arms[::-1] if i % 2 else arms, "--check" in sys.argv)
