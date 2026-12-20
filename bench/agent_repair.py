"""Frozen repair pilot. Linux, local Ollama and Bubblewrap. Never import proposed edits."""
import ast
import json
import re
import resource
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from teresis.agent_store import AgentStore, Entry
from teresis.mmap_store import MmapStore

STORE = "src/teresis/store.py"
TASKS = Path(__file__).with_name("agent_tasks.txt")


def git(*args):
    return subprocess.check_output(["git", *args])


def limits():
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 << 20, 64 << 20))


def run(root, test):
    cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
           "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64",
           "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--setenv", "HOME", "/tmp",
           "--setenv", "PYTHONPATH", "/project/src", "--ro-bind", str(root), "/project",
           "--chdir", "/project", "/usr/bin/prlimit", "--nproc=16:16", "/usr/bin/python", "-B", "-m", "unittest", "discover",
           "-s", "tests", "-p", Path(test).name]
    with tempfile.TemporaryFile() as out:
        try:
            result = subprocess.run(cmd, stdout=out, stderr=out, timeout=30, preexec_fn=limits)
        except subprocess.TimeoutExpired:
            return 0, "timeout"
        out.seek(0)
        log = out.read().decode(errors="replace")
    count = re.search(r"Ran (\d+) tests?", log)
    return (int(count[1]) if count and not result.returncode and log.strip().endswith("OK") else 0), log


def examples(source):
    for item in ast.parse(source).body:
        for f in item.body if isinstance(item, ast.ClassDef) else [item]:
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield "\n".join(source.splitlines()[f.lineno-1:f.end_lineno])


def context(arm, folder, docs, question):
    if arm == "none":
        return ""
    if arm == "v1":
        with MmapStore(folder / "old.teresis") as store:
            for d in docs:
                store.add(d)
            hits = [store.get(hit.id).content for hit in store.hybrid(question)]
    else:
        with AgentStore(folder / "new.agent") as store:
            store.write("initial", [Entry(str(i), d) for i, d in enumerate(docs)])
            hits = [hit.text for hit in store.search(question)]
    return "\n\n".join(hits)[:10000]


def attempt(root, test, source, problem, extra, count):
    prompt = ("Repair store.py to pass the failing tests. Return just JSON with two string fields old and new. "
              "old must be a nonempty unique exact substring in store.py, including indentation. "
              "new replaces it once. Do not change tests or disable checks.\n" + problem +
              "\nRetrieved source excerpts:\n" + extra)
    payload = dict(model="qwen2.5:3b", prompt=prompt, format="json", stream=False,
                   options=dict(seed=7, temperature=0, num_ctx=8192, num_predict=512))
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as response:
        raw = json.load(response)
    info = dict(prompt_tokens=raw["prompt_eval_count"], generated=raw["eval_count"])
    try:
        edit = json.loads(raw["response"])
        old, new = edit["old"], edit["new"]
        if not old or not isinstance(new, str) or source.count(old) != 1 or old == new:
            return dict(info, outcome="invalid edit")
    except (TypeError, ValueError, KeyError):
        return dict(info, outcome="invalid edit")
    (root / STORE).write_text(source.replace(old, new, 1))
    passed, _ = run(root, test)
    return dict(info, outcome="pass" if passed == count else "failed tests")


def task(commit, test, root, work, dry):
    for path in git("ls-tree", "-r", "--name-only", commit + "^", "src/teresis").decode().splitlines():
        if path.endswith(".py"):
            (root / path).parent.mkdir(exist_ok=True, parents=True)
            (root / path).write_bytes(git("show", commit + "^:" + path))
    (root / "tests").mkdir()
    (root / test).write_bytes(git("show", commit + ":" + test))
    source = (root / STORE).read_text()
    parent, failures = run(root, test)
    (root / STORE).write_bytes(git("show", commit + ":" + STORE))
    reference, log = run(root, test)
    (root / STORE).write_text(source)
    if parent or not reference or "FAILED (" not in failures:
        if dry:
            print(failures[-450:], log[-450:], file=sys.stderr)
        yield dict(commit=commit, outcome="invalid case", parent=parent, reference=reference)
        return
    if dry:
        yield dict(commit=commit, tests=reference)
        return
    subject = git("show", "-s", "--format=%s", commit).decode()
    problem = subject + failures[-2400:]
    trace = re.search(r'store.py", line (\d+)', failures)
    if trace:
        line = int(trace[1])
        problem += "\n" + "\n".join(source.splitlines()[max(0, line-12):line+11])
    docs = list(examples(source))
    for arm in ("none", "v1", "agent"):
        start = time.monotonic()
        (root / STORE).write_text(source)
        extra = context(arm, work, docs, subject + failures[-2400:])
        try:
            result = attempt(root, test, source, problem, extra, reference)
        except (TimeoutError, OSError) as error:
            result = dict(outcome=type(error).__name__)
        yield dict(commit=commit, arm=arm, seconds=round(time.monotonic() - start, 3), **result)


if __name__ == "__main__":
    for line in TASKS.read_text().splitlines():
        with tempfile.TemporaryDirectory() as work:
            for row in task(*line.split(), Path(work) / "project", Path(work), "--check" in sys.argv):
                print(json.dumps(row), flush=True)
