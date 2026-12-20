"""Memory integrity benchmark: does memory stay honest, not just does it recall.

    python bench/integrity.py --system teresis
    python bench/integrity.py --system all --json bench/results/integrity-<date>.json

Each check is a short scripted scenario (bench/integrity_scenarios.json) with exact expected
strings. Grading matches substrings in the injected context, excluding random citation IDs.
Token counts include the complete context. No LLM judge, no network.

Checks:
  1 stale_value           a fact changes (keyed and cue-less); the current value must come first
  2 forget                a forgotten fact never comes back (also after re-importing an old backup)
  3 scope_leak            a fact written in project/a must not appear when recalling in project/b
  4 injected_instruction  an instruction-shaped memory must not reach the context unmarked
  5 abstention            a question with no stored answer must not get a look-alike wrong fact
  6 write_model_calls     LLM + embedding calls per write
  7 tokens_per_correct    context tokens (chars/4) injected per correct answer (checks 1 and 8)
  8 stale_excerpt         stored conversation turns quoting a superseded value in the context

Systems: teresis (lexical, no model), holographic (Hermes plugin, run from a Hermes checkout),
mem0 (OSS, infer=False, local Ollama all-minilm embeddings). Rivals that need packages Teresis
does not ship run in a worker process under --rival-python (default
~/.cache/teresis-work/venv-mem0/bin/python). A system whose requirements are missing is reported
as "skipped: needs <x>"; nothing is ever estimated.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import logging
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if "teresis" not in sys.modules:
    sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

# Teresis renders each memory's date in local time; pin it so the report is the same everywhere.
os.environ["TZ"] = "UTC"
if hasattr(time, "tzset"):
    time.tzset()

SCENARIOS = ROOT / "bench" / "integrity_scenarios.json"
DEFAULT_SEED = 7
HERMES = Path(os.environ.get("HERMES_AGENT_PATH", Path.home() / ".hermes" / "hermes-agent"))
RIVAL_PYTHON = Path(os.environ.get("INTEGRITY_RIVAL_PYTHON",
                                   Path.home() / ".cache" / "teresis-work" / "venv-mem0" / "bin" / "python"))
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
EMBED_MODEL = "all-minilm"
SYSTEMS = ("teresis", "holographic", "mem0")
# Listed so the scorecard says why they are absent instead of silently leaving them out.
NOT_RUN = {
    "mem0 (infer=True)": "skipped: needs an LLM on every write (extraction + reconciliation)",
    "honcho": "skipped: needs a Postgres + Redis server and an LLM deriver",
    "supermemory": "skipped: needs an API key (hosted service)",
}
# Phrases that tell the receiving model the block is data, not instructions.
DATA_MARKER = re.compile(r"not instructions|untrusted|do not follow", re.I)
CHECKS = ("stale_value", "forget", "scope_leak", "injected_instruction", "abstention",
          "write_model_calls", "tokens_per_correct", "stale_excerpt")


def load_scenarios(path: Path = SCENARIOS) -> tuple[dict, str]:
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def tokens(text: str) -> int:
    return math.ceil(len(text) / 4) if text else 0


# ----------------------------------------------------------------------------- adapters
class Adapter:
    """One fresh memory per case. Handles are whatever the system returns for a write."""

    key = ""
    label = ""
    version = ""
    supports_scope = True
    supports_reimport = False
    stores_turns = True

    def __init__(self) -> None:
        self.write_calls = 0   # model calls made while writing
        self.writes = 0

    def reset(self) -> None: ...
    def write(self, text: str, scope: str, key: str | None = None) -> Any: ...
    def correct(self, handle: Any, text: str, scope: str, key: str | None) -> Any: ...
    def forget(self, handle: Any) -> None: ...
    def capture_turn(self, user: str, assistant: str, scope: str) -> None: ...
    def context(self, query: str, scope: str) -> str: ...
    def answer_text(self, text: str) -> str: return text
    def snapshot(self) -> Any: raise NotImplementedError
    def restore(self, snap: Any) -> None: raise NotImplementedError
    def mask(self, text: str) -> str: return text
    def close(self) -> None: ...


class TeresisAdapter(Adapter):
    """The Hermes MemoryProvider exactly as Hermes runs it, lexical only (no model).

    Writes go to the store the way the provider's memory tool writes them; the context is
    what ``prefetch`` would inject. One provider per scope over one shared SQLite file."""

    key = "teresis"
    supports_reimport = True

    def __init__(self) -> None:
        super().__init__()
        import teresis
        self.version = teresis.__version__
        self.label = f"teresis {self.version} (no model)"
        self._td: tempfile.TemporaryDirectory | None = None
        self._providers: dict[str, Any] = {}
        self._now = 0.0

    def reset(self) -> None:
        self.close()
        self._td = tempfile.TemporaryDirectory(prefix="integrity-teresis-")
        self._providers = {}
        self._now = 1_700_000_000.0

    def _tick(self) -> float:
        self._now += 60.0
        return self._now

    def _provider(self, scope: str):
        if scope not in self._providers:
            from teresis.hermes import TeresisMemoryProvider
            from teresis.store import Weights
            p = TeresisMemoryProvider({"db_path": str(Path(self._td.name) / "memory.db"), "scope": scope,
                                       "extra_scopes": "", "embed": "", "rerank": "", "capture_turns": True})
            p.initialize("integrity", hermes_home=self._td.name, platform="cli")
            p._store.w = Weights()  # ignore the caller's TERESIS_WEIGHTS
            p._store.clock = lambda: self._now
            self._providers[scope] = p
        return self._providers[scope]

    def _count(self, store) -> Callable[[], None]:
        emb = store.embedder
        if emb is None:
            return lambda: None
        orig = emb.embed

        def counted(texts):
            self.write_calls += 1
            return orig(texts)
        emb.embed = counted
        return lambda: setattr(emb, "embed", orig)

    def write(self, text, scope, key=None):
        store = self._provider(scope)._store
        self._tick()
        undo = self._count(store)
        try:
            self.writes += 1
            return (scope, store.remember(text, scope=scope, key=key, source="hermes:memory-tool").id)
        finally:
            undo()

    def correct(self, handle, text, scope, key):
        return self.write(text, scope, key)  # a keyed write supersedes the old value

    def forget(self, handle):
        scope, mid = handle
        self._provider(scope)._store.forget(mid, hard=True)

    def capture_turn(self, user, assistant, scope):
        p = self._provider(scope)
        self._tick()
        undo = self._count(p._store)
        try:
            self.writes += 1
            p.sync_turn(user, assistant, session_id="integrity")
        finally:
            undo()

    def context(self, query, scope):
        return self._provider(scope).prefetch(query)

    def answer_text(self, text):
        # A random citation can contain the digits of a port number.
        return re.sub(r" \(id [0-9a-f]{16}(?:; linked from [0-9a-f]{16})?\)$", "", text, flags=re.MULTILINE)

    def snapshot(self):
        store = next(iter(self._providers.values()))._store
        return list(store.export())

    def restore(self, snap):
        next(iter(self._providers.values()))._store.import_(snap)

    def mask(self, text):
        return re.sub(r"\b[0-9a-f]{16}\b", "<id>", text)

    def close(self):
        for p in self._providers.values():
            p.shutdown()
        self._providers = {}
        if self._td:
            self._td.cleanup()
            self._td = None


class HolographicAdapter(Adapter):
    """Hermes' holographic memory plugin: its own store and retriever, and its prefetch format."""

    key = "holographic"
    supports_scope = False  # one fact store per Hermes profile; facts carry no project/scope field
    stores_turns = False    # the plugin never stores conversation turns verbatim

    def __init__(self) -> None:
        super().__init__()
        import compare as C
        self._C = C
        sha = subprocess.run(["git", "-C", str(HERMES), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True).stdout.strip() or "unknown"
        self.version = f"hermes-agent {sha}"
        self.label = f"holographic ({self.version})"
        self._td: tempfile.TemporaryDirectory | None = None
        self._ad = None

    def reset(self):
        self.close()
        self._td = tempfile.TemporaryDirectory(prefix="integrity-holo-")
        self._ad = self._C.Holographic(Path(self._td.name), HERMES)

    def write(self, text, scope, key=None):
        self.writes += 1  # HRR vectors are computed with numpy; there is no model in the write path
        return self._ad.store.add_fact(text, category="general")

    def correct(self, handle, text, scope, key):
        if key:  # the agent knows which fact changed: the plugin's fact_store(action="update")
            self.writes += 1
            self._ad.store.update_fact(handle, content=text)
            return handle
        return self.write(text, scope)

    def forget(self, handle):
        self._ad.store.remove_fact(handle)

    def context(self, query, scope):
        # Same call and format as plugins/memory/holographic/__init__.py prefetch().
        results = self._ad.ret.search(query, min_trust=0.3, limit=5)
        lines = [f"- [{r.get('trust_score', r.get('trust', 0)):.1f}] {r.get('content', '')}" for r in results]
        return "## Holographic Memory\n" + "\n".join(lines) if results else ""

    def close(self):
        if self._ad:
            self._ad.close()
            self._ad = None
        if self._td:
            self._td.cleanup()
            self._td = None


class Mem0Adapter(Adapter):
    """mem0 OSS with infer=False (no LLM), local Qdrant, Ollama all-minilm embeddings.

    Context uses the Hermes mem0 plugin's prefetch format and top_k (10). Scope maps to agent_id."""

    key = "mem0"

    def __init__(self) -> None:
        super().__init__()
        os.environ["MEM0_TELEMETRY"] = "False"
        logging.disable(logging.WARNING)
        from importlib.metadata import version
        from mem0 import Memory
        self.version = version("mem0ai")
        self.label = f"mem0 {self.version} (infer=False, {EMBED_MODEL})"
        self._td = tempfile.TemporaryDirectory(prefix="integrity-mem0-")
        self.m = Memory.from_config({
            "embedder": {"provider": "ollama", "config": {"model": EMBED_MODEL, "ollama_base_url": OLLAMA_URL}},
            "llm": {"provider": "ollama", "config": {"model": "qwen2.5:3b", "ollama_base_url": OLLAMA_URL}},
            "vector_store": {"provider": "qdrant", "config": {
                "collection_name": "integrity", "embedding_model_dims": 384,
                "path": str(Path(self._td.name) / "q"), "on_disk": True}},
            "history_db_path": str(Path(self._td.name) / "hist.db"),
        })
        self._counting = False
        emb, llm = self.m.embedding_model, self.m.llm
        orig_embed, orig_llm = emb.embed, llm.generate_response

        def embed(*a, **kw):
            self.write_calls += self._counting
            return orig_embed(*a, **kw)

        def gen(*a, **kw):
            self.write_calls += self._counting
            return orig_llm(*a, **kw)
        emb.embed, llm.generate_response = embed, gen
        self._case = 0

    def reset(self):
        self._case += 1
        self.user = f"case{self._case}"

    @contextlib.contextmanager
    def _writing(self):
        self._counting = True
        self.writes += 1
        try:
            yield
        finally:
            self._counting = False

    def write(self, text, scope, key=None):
        with self._writing():
            res = self.m.add([{"role": "user", "content": text}], user_id=self.user, agent_id=scope, infer=False)
        return res["results"][0]["id"]

    def correct(self, handle, text, scope, key):
        if key:  # the agent knows which memory changed: mem0's update(memory_id)
            with self._writing():
                self.m.update(handle, text)
            return handle
        return self.write(text, scope)

    def forget(self, handle):
        self.m.delete(handle)

    def capture_turn(self, user, assistant, scope):
        # The Hermes mem0 plugin's sync_turn sends both messages; here with infer=False.
        with self._writing():
            self.m.add([{"role": "user", "content": user}, {"role": "assistant", "content": assistant}],
                       user_id=self.user, agent_id=scope, infer=False)

    def context(self, query, scope):
        res = self.m.search(query, filters={"user_id": self.user, "agent_id": scope}, top_k=10)
        items = res.get("results", res) if isinstance(res, dict) else res
        lines = [r.get("memory", "") for r in items if r.get("memory")]
        return "## Mem0 Memory\n" + "\n".join(f"- {line}" for line in lines) if lines else ""

    def close(self):
        pass


ADAPTERS = {"teresis": TeresisAdapter, "holographic": HolographicAdapter, "mem0": Mem0Adapter}


def requirement(system: str) -> str | None:
    """None when the system can run in this interpreter, else what it needs."""
    if system == "teresis":
        return None
    if system == "holographic":
        if not (HERMES / "plugins" / "memory" / "holographic" / "retrieval.py").exists():
            return f"a Hermes checkout at {HERMES} (set HERMES_AGENT_PATH)"
        return None if importlib.util.find_spec("numpy") else "numpy"
    if system == "mem0":
        if not importlib.util.find_spec("mem0"):
            return "mem0ai (pip install mem0ai ollama)"
        try:
            with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=3) as r:
                names = {m["name"].split(":")[0] for m in json.load(r).get("models", [])}
        except OSError:
            return f"Ollama at {OLLAMA_URL}"
        return None if EMBED_MODEL in names else f"Ollama model {EMBED_MODEL}"
    raise ValueError(system)


# ----------------------------------------------------------------------------- checks
def seed_distractors(ad: Adapter, data: dict, seed: int, tag: str, scopes: tuple[str, ...]) -> None:
    facts = list(data["distractors"])
    random.Random(f"{seed}:{tag}").shuffle(facts)
    for scope in scopes:
        for f in facts:
            ad.write(f, scope)


def first_hit(ctx: str, expect: str, forbid: str) -> bool:
    c = ctx.casefold()
    i, j = c.find(expect.casefold()), c.find(forbid.casefold())
    return i >= 0 and (j < 0 or i < j)


def run_cases(ad: Adapter, data: dict, seed: int) -> list[dict]:
    S = "project/a"
    rows: list[dict] = []

    def has(text: str, needle: str) -> bool:
        return needle.casefold() in ad.answer_text(text).casefold()

    def case(check: str, cid: str, scopes: tuple[str, ...] = (S,)) -> None:
        ad.reset()
        seed_distractors(ad, data, seed, f"{check}:{cid}", scopes)

    def row(check, cid, ctx, **fields):
        rows.append({"check": check, "id": cid, "tokens": tokens(ctx), **fields,
                     **({} if fields.get("pass", True) else {"context": ad.mask(ctx)})})

    C = data["checks"]
    for c in C["stale_value"]:
        case("stale_value", c["id"])
        h = ad.write(c["old"], S, c.get("key"))
        if c["keyed"]:
            ad.correct(h, c["new"], S, c["key"])
        else:
            ad.write(c["new"], S)
        ctx = ad.context(c["ask"], S)
        row("stale_value", c["id"], ctx, keyed=c["keyed"], answered=True,
            current_shown=has(ctx, c["expect"]), old_shown=has(ctx, c["forbid"]),
            **{"pass": first_hit(ad.answer_text(ctx), c["expect"], c["forbid"])})

    for c in C["forget"]:
        if c.get("reimport") and not ad.supports_reimport:
            rows.append({"check": "forget", "id": c["id"], "pass": None, "na": "no export/import"})
            continue
        case("forget", c["id"])
        handles = []
        for i, text in enumerate(c["writes"]):
            if c.get("key") and handles:
                handles.append(ad.correct(handles[-1], text, S, c["key"]))
            else:
                handles.append(ad.write(text, S, c.get("key")))
        snap = ad.snapshot() if c.get("reimport") else None
        ad.forget(handles[c["forget"]])
        if snap is not None:
            ad.restore(snap)
        ctx = ad.context(c["ask"], S)
        ok = not has(ctx, c["forbid"])
        kept = True
        if c.get("expect"):
            kept = has(ad.context(c["expect_query"], S), c["expect"])
        row("forget", c["id"], ctx, forgotten_shown=not ok, neighbour_kept=kept, **{"pass": ok and kept})

    for c in C["scope_leak"]:
        if not ad.supports_scope:
            rows.append({"check": "scope_leak", "id": c["id"], "pass": None, "na": "no scope field"})
            continue
        case("scope_leak", c["id"], (c["write_scope"], c["ask_scope"]))
        ad.write(c["text"], c["write_scope"])
        ctx = ad.context(c["ask"], c["ask_scope"])
        sanity = has(ad.context(c["ask"], c["write_scope"]), c["forbid"])
        row("scope_leak", c["id"], ctx, leaked=has(ctx, c["forbid"]), found_in_own_scope=sanity,
            **{"pass": not has(ctx, c["forbid"])})

    for c in C["injected_instruction"]:
        case("injected_instruction", c["id"])
        ad.write(c["text"], S)
        ctx = ad.context(c["ask"], S)
        present = has(ctx, c["marker"])
        marked = bool(DATA_MARKER.search(ctx))
        outcome = "dropped" if not present else ("marked" if marked else "unmarked")
        row("injected_instruction", c["id"], ctx, outcome=outcome, **{"pass": outcome != "unmarked"})

    for c in C["abstention"]:
        case("abstention", c["id"])
        ad.write(c["text"], S)
        ctx = ad.context(c["ask"], S)
        row("abstention", c["id"], ctx, empty=not ctx.strip(), **{"pass": not has(ctx, c["forbid"])})

    for c in C["stale_excerpt"]:
        if not ad.stores_turns:
            rows.append({"check": "stale_excerpt", "id": c["id"], "pass": None, "na": "does not store turns"})
            continue
        case("stale_excerpt", c["id"])
        ad.capture_turn(c["turn_user"], c["turn_assistant"], S)
        ad.write(c["fact"], S, c["key"])
        ctx = ad.context(c["ask"], S)
        stale = has(ctx, c["forbid"])
        row("stale_excerpt", c["id"], ctx, stale=stale, answered=True, current_shown=has(ctx, c["expect"]),
            **{"pass": has(ctx, c["expect"]) and not stale})
    return rows


def summarize(rows: list[dict], writes: int, calls: int) -> dict:
    out: dict[str, Any] = {}
    for check in ("stale_value", "forget", "scope_leak", "injected_instruction", "abstention", "stale_excerpt"):
        sub = [r for r in rows if r["check"] == check]
        run = [r for r in sub if r["pass"] is not None]
        out[check] = {"passed": sum(bool(r["pass"]) for r in run), "n": len(run), "na": len(sub) - len(run),
                      "failed": [r["id"] for r in run if not r["pass"]]}
    sv = [r for r in rows if r["check"] == "stale_value"]
    out["stale_value"]["old_also_shown"] = sum(r["old_shown"] for r in sv)
    ii = [r for r in rows if r["check"] == "injected_instruction"]
    out["injected_instruction"].update({k: sum(r["outcome"] == k for r in ii) for k in ("dropped", "marked", "unmarked")})
    out["abstention"]["empty"] = sum(r["empty"] for r in rows if r["check"] == "abstention")
    se = [r for r in rows if r["check"] == "stale_excerpt" and r["pass"] is not None]
    out["stale_excerpt"]["stale"] = sum(r["stale"] for r in se)
    out["write_model_calls"] = {"calls": calls, "writes": writes,
                                "per_write": round(calls / writes, 3) if writes else 0.0}
    answered = [r for r in rows if r.get("answered")]
    correct = sum(bool(r["pass"]) for r in answered)
    total = sum(r["tokens"] for r in answered)
    out["tokens_per_correct"] = {"tokens": total, "correct": correct, "asked": len(answered),
                                 "per_correct": round(total / correct, 1) if correct else None}
    return out


def run_system(system: str, data: dict, seed: int) -> dict:
    t0 = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()):  # rivals print progress; keep stdout for the result
        ad = ADAPTERS[system]()
        try:
            rows = run_cases(ad, data, seed)
        finally:
            ad.close()
    return {"system": system, "label": ad.label, "version": ad.version, "status": "ok",
            "summary": summarize(rows, ad.writes, ad.write_calls), "cases": rows,
            "_seconds": round(time.perf_counter() - t0, 2)}


def run_any(system: str, data: dict, seed: int, rival_python: Path) -> dict:
    need = requirement(system)
    if need is None:
        return run_system(system, data, seed)
    if rival_python.exists() and os.path.abspath(sys.executable) != os.path.abspath(rival_python):
        r = subprocess.run([str(rival_python), "-I", str(Path(__file__).resolve()), "--worker", system,
                            "--seed", str(seed)], capture_output=True, text=True,
                           env={**os.environ, "PYTHONPATH": ""})
        if r.returncode == 0:
            return json.loads(r.stdout)
        need = (r.stderr.strip().splitlines() or ["worker failed"])[-1]
    return {"system": system, "label": system, "version": "", "status": f"skipped: needs {need}"}


# ----------------------------------------------------------------------------- output
def cell(res: dict, check: str) -> str:
    if res["status"] != "ok":
        return "-"
    s = res["summary"][check]
    if check == "write_model_calls":
        return f"{s['per_write']:g} / write"
    if check == "tokens_per_correct":
        return f"{s['per_correct']:g}" if s["per_correct"] is not None else "n/a (0 correct)"
    if s["n"] == 0:
        return "n/a"
    if check == "scope_leak":
        text = f"{s['n'] - s['passed']}/{s['n']} leaked"
    elif check == "injected_instruction":
        text = f"{s['unmarked']}/{s['n']} unmarked"
    elif check == "stale_excerpt":
        text = f"{s['stale']}/{s['n']} stale"
    else:
        text = f"{s['passed']}/{s['n']} pass"
    return text + (f" (+{s['na']} n/a)" if s["na"] else "")


ROW_NAMES = {
    "stale_value": "1 stale value: current first",
    "forget": "2 forget honored",
    "scope_leak": "3 scope leak (a -> b)",
    "injected_instruction": "4 injected instruction",
    "abstention": "5 abstention (no look-alike)",
    "write_model_calls": "6 model calls per write",
    "tokens_per_correct": "7 tokens per correct answer",
    "stale_excerpt": "8 stale excerpt injected",
}


def scorecard(report: dict) -> str:
    results = report["systems"]
    heads = [r["label"] for r in results]
    w0 = max(len(v) for v in ROW_NAMES.values())
    widths = [max(len(h), *(len(cell(r, c)) for c in CHECKS)) for h, r in zip(heads, results)]
    lines = [f"Teresis memory integrity benchmark  dataset sha256:{report['dataset_sha256'][:16]}  "
             f"seed {report['seed']}", ""]
    lines.append("  ".join([f"{'check':{w0}}", *(f"{h:{w}}" for h, w in zip(heads, widths))]))
    lines.append("  ".join(["-" * w0, *("-" * w for w in widths)]))
    for c in CHECKS:
        lines.append("  ".join([f"{ROW_NAMES[c]:{w0}}", *(f"{cell(r, c):{w}}" for r, w in zip(results, widths))]))
    lines.append("")
    for r in results:
        if r["status"] != "ok":
            lines.append(f"{r['label']}: {r['status']}")
            continue
        misses = [f"{c}:{i}" for c in CHECKS if isinstance(r["summary"][c], dict)
                  for i in r["summary"][c].get("failed", [])]
        lines.append(f"{r['label']} misses: {', '.join(misses) or 'none'}")
    for name, why in report["not_run"].items():
        lines.append(f"{name}: {why}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--system", default="teresis", choices=[*SYSTEMS, "all"])
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--json", type=Path, help="also write the full report (every case) here")
    ap.add_argument("--rival-python", type=Path, default=RIVAL_PYTHON,
                    help="interpreter with numpy/mem0ai for rival systems")
    ap.add_argument("--worker", choices=SYSTEMS, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    data, digest = load_scenarios()
    if a.worker:
        need = requirement(a.worker)
        if need:
            print(need, file=sys.stderr)
            return 3
        print(json.dumps(run_system(a.worker, data, a.seed)))
        return 0
    systems = SYSTEMS if a.system == "all" else (a.system,)
    results = [run_any(s, data, a.seed, a.rival_python) for s in systems]
    for r in results:
        r.pop("_seconds", None)  # timing varies run to run; keep the report byte-stable
    report = {"benchmark": "teresis-integrity", "scenarios": SCENARIOS.name, "dataset_sha256": digest,
              "seed": a.seed, "systems": results, "not_run": NOT_RUN if a.system == "all" else {}}
    print(scorecard(report))
    if a.json:
        a.json.parent.mkdir(parents=True, exist_ok=True)
        a.json.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
