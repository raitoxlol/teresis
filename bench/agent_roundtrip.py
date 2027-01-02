"""Time standalone servers on the same disposable journal. See agent_roundtrip.md."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from teresis.agent_store import AgentStore, Entry

clock = time.perf_counter_ns


def seed(path, count):
    with AgentStore(path) as store:
        for start in range(0, count, 256):
            entries = [Entry(f"site/{i}", f"Inspection at station {i} for the monthly maintenance report. "
                             f"Team {i % 31} reviewed the platform checklist in Tokyo.")
                       for i in range(start, min(count, start + 256))]
            store.write(f"seed-{start}", entries)
        store.write("seed-atlas", [Entry("atlas", "Cobalt launch on Friday in Osaka.")])
        if not store.index():
            raise RuntimeError("failed to build fixture index")
        store.write("edit", [Entry("atlas", "Cobalt launch on Saturday in 東京.")])
    return path, Path(str(path) + "-index")


def session(program, db, turns):
    samples = {}
    replies = []
    start = clock()
    with subprocess.Popen([program, "--db", db, "--session", "planner"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, env={"PATH": ""}) as server:
        def call(metric, tool, **args):
            packet = dict(jsonrpc="2.0", id=len(replies) + 1, method="tools/call",
                          params=dict(name="memory_" + tool, arguments=args))
            encoded = (json.dumps(packet) + "\n").encode()
            before = clock()
            server.stdin.write(encoded)
            server.stdin.flush()
            line = server.stdout.readline()
            after = clock()
            samples.setdefault(metric, []).append((after - before) / 1e6)
            reply = json.loads(line)
            assert reply["id"] == packet["id"] and not reply["result"]["isError"], reply
            replies.append(line)
            return reply["result"]["structuredContent"]

        state = call("sync", "sync")
        samples["startup"] = [(clock() - start) / 1e6]
        for i in range(turns):
            found = call("selective", "find", query=f"cobalt launch schedule {i}")
            assert "atlas" in found["keys"]
            assert call("broad", "find", query="monthly maintenance")["keys"]
            assert call("context", "context", query="platform checklist")["records"]
            assert not call("miss", "find", query="wisteria submarine")["keys"]
        read = call("read", "read", version=state["version"], request="read",
                    keys=["atlas", "plan"] + [f"site/{i}" for i in range(18)])
        source = read["records"][0]
        assert "Saturday" in source["text"] and len(read["records"]) == 20
        plan = "Travel to Osaka for the Saturday launch. " * 12
        call("publish", "publish", request="publish", receipt=read["receipt"],
             key="plan", text=plan, inputs=[source["id"]])
        server.stdin.close()
        # Drain to EOF first. A timed wait polls with exponential backoff,
        # adding milliseconds of scheduler delay to short sessions.
        assert not server.stdout.read() and server.wait(timeout=30) == 0
    samples["session"] = [(clock() - start) / 1e6]
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    with AgentStore(db) as store:
        item = store.get("plan")
        assert item.text == plan and list(item.inputs) == [source["id"]]
    return samples, (hashlib.sha256(b"".join(replies)).hexdigest(), digest)


def terminal(program, db, python_src):
    samples, output = {}, []
    cmd, env = [program], {"PATH": ""}
    if python_src:
        cmd = [sys.executable, "-m", "teresis"]
        env["PYTHONPATH"] = str(python_src)
    for metric, args in [("key", ["atlas", "-n", "1"]), ("text", ["monthly maintenance"]), ("recent", [])]:
        start = clock()
        reply = subprocess.check_output([*cmd, "recall", "--db", db, "--json", *args], env=env, timeout=30)
        samples[metric] = [(clock() - start) / 1e6]
        rows = json.loads(reply)
        assert len(rows) == (1 if metric == "key" else 8)
        if metric != "text":
            assert "Saturday" in rows[0]["content"]
        output.append(reply)
    return samples, hashlib.sha256(b"".join(output)).hexdigest()


def compare(args, folder, n):
    files = seed(folder / "seed.agent", n)
    for case in ["replay", "indexed"] + (["terminal"] if args.python_src else []):
        results, expected = {}, None
        for round_id in range(-1, args.rounds):
            for side in ([0, 1] if round_id % 2 == 0 else [1, 0]):
                with tempfile.TemporaryDirectory(dir=folder) as tmp:
                    db = Path(tmp) / "copy.agent"
                    for source in files[:1 if case == "replay" else 2]:
                        copy = Path(tmp) / source.name.replace("seed.", "copy.")
                        shutil.copyfile(source, copy)
                        copy.chmod(0o600)
                        with copy.open("rb") as f:
                            os.fsync(f.fileno())
                    program = args.programs[side]
                    if case == "terminal":
                        samples, result = terminal(program, db, None if side else args.python_src)
                    else:
                        samples, result = session(program, db, args.turns)
                    if expected is None:
                        expected = result
                    assert result == expected, (n, case, round_id, side, result, expected)
                    if round_id >= 0:
                        for metric, values in samples.items():
                            results.setdefault((metric, side), []).extend(values)
        for (metric, side), values in results.items():
            print(json.dumps(dict(rows=n, case=case, side=side, metric=metric, count=len(values),
                                  p50=statistics.median(values), p95=sorted(values)[math.ceil(.95 * len(values)) - 1],
                                  sd=statistics.pstdev(values), ms=values, digest=expected)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("programs", nargs=2, type=Path)
    parser.add_argument("--python-src", type=Path, help="also compare old Python recall to the second executable")
    parser.add_argument("--sizes", nargs="+", type=int, default=[1000, 10000])
    parser.add_argument("--turns", type=int, default=5)
    parser.add_argument("--rounds", type=int, default=21)
    args = parser.parse_args()
    if not __debug__ or min(args.rounds, args.turns) < 1 or min(args.sizes) < 18:
        parser.error("enable assertions, use positive rounds and turns and at least 18 rows")
    args.programs = [p.resolve(strict=True) for p in args.programs]
    with tempfile.TemporaryDirectory() as tmp:
        print(f"scratch={tmp} load={os.getloadavg()} programs={args.programs}", file=sys.stderr)
        for n in args.sizes:
            with tempfile.TemporaryDirectory(dir=tmp) as folder:
                compare(args, Path(folder), n)


if __name__ == "__main__":
    main()
