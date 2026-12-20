"""Reconstruct a build agent's cross-architecture source lookup from Debian indexes."""
from collections import Counter, defaultdict
from contextlib import closing
import argparse
import hashlib
import json
import lzma
import math
from pathlib import Path
import random
import re
import sqlite3
import tempfile
from time import perf_counter_ns

from teresis.agent_store import AgentStore, Entry

DATES = ("20250201", "20250208")
ARCHES = ("amd64", "arm64")
RELATIONS = ("built-from", "descriptor")
SCOPE = "sid/main"
CHECKS = {name: checksum for checksum, name in
          (line.split() for line in Path(__file__).with_name("checksums.txt").read_text().splitlines())}


def stanzas(root, name):
    path = root / name
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != CHECKS[name]:
            raise ValueError("unexpected package archive")
    with lzma.open(path) as f:
        fields = {}
        for line in f:
            if line == b"\n":
                if fields:
                    yield fields
                fields = {}
            elif line.startswith((b" ", b"\t")):
                if key == b"Files":
                    fields[key] += line.decode("ascii")
            else:
                key, sep, value = line.partition(b":")
                if not sep:
                    raise ValueError("broken control field")
                if key in (b"Package", b"Version", b"Source", b"Files", b"Directory"):
                    fields[key] = value.strip().decode("ascii")
        if fields:
            yield fields


def oracle(binaries, sources):
    # Derive source names independently of the importer. Check *all*
    # distinct versions, not just the first stanza of each package.
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE binaries(pkg, arch, version, source);
            CREATE TABLE sources(release, descriptor);
        """)
        db.executemany("INSERT INTO binaries VALUES (?,?,?,?)", binaries)
        db.executemany("INSERT INTO sources VALUES (?,?)", sources)
        result = {}
        for name, arches, versions, descriptors, path in db.execute("""
            WITH targets AS (
                SELECT pkg, arch,
                    CASE WHEN source = '' THEN pkg || '@' || version
                         WHEN instr(source, ' (') = 0 THEN source || '@' || version
                         ELSE replace(rtrim(source, ')'), ' (', '@') END AS release
                FROM binaries
            )
            SELECT pkg, count(DISTINCT arch), count(DISTINCT t.release),
                   count(DISTINCT descriptor), min(descriptor)
            FROM targets t LEFT JOIN sources s ON t.release = s.release GROUP BY pkg
        """):
            if versions > 1:
                result[name] = "conflict", None
            elif arches != len(ARCHES) or not descriptors:
                result[name] = "missing", None
            elif descriptors > 1:
                result[name] = "conflict", None
            else:
                result[name] = "resolved", path
        return result


def snapshot(root, day):
    entries = {}
    binaries, sources = [], []
    releases = defaultdict(lambda: defaultdict(set))
    descriptors = defaultdict(set)
    for arch in ARCHES:
        for row in stanzas(root, f"{day}/binary-{arch}/Packages.xz"):
            name, version, source = row[b"Package"], row[b"Version"], row.get(b"Source", "")
            binaries.append((name, arch, version, source))
            match = re.fullmatch(r"([^ ]+)(?: \(([^)]+)\))?", source or name)
            if not match:
                raise ValueError("malformed Source")
            releases[name][arch].add(match[1] + "@" + (match[2] or version))
    for row in stanzas(root, f"{day}/source/Sources.xz"):
        release = row[b"Package"] + "@" + row[b"Version"]
        files = [line.split()[-1] for line in row[b"Files"].splitlines() if line.endswith(".dsc")]
        if len(files) != 1:
            raise ValueError("expected one descriptor per source record")
        path = row[b"Directory"] + "/" + files[0]
        sources.append((release, path))
        descriptors[release].add(path)

    def declare(name, relation, records):
        keys = []
        for label, reports in records:
            # Declare a required key even when an architecture has no build.
            for i, value in enumerate(sorted(reports) or [None]):
                key = f"{label}/{name}/{i}"
                if value is not None:
                    entries[key] = value
                keys.append(key)
        rule = Entry.relation(SCOPE, name, relation, keys)
        entries[rule.key] = rule.text

    for name, platforms in releases.items():
        declare(name, RELATIONS[0], [(arch, platforms[arch]) for arch in ARCHES])
    for release, names in descriptors.items():
        declare(release, RELATIONS[1], [("source", names)])
    return entries, oracle(binaries, sources), dict(binary_rows=len(binaries), source_rows=len(sources))


def native(db, name, at):
    result = db.resolve(SCOPE, name, RELATIONS, at=at)
    return (result.status, result.value, result.keys, result.inputs,
            [(s.id, s.key, s.subject, s.relation, [(r.id, r.key, r.text) for r in s.reports]) for s in result.steps])


def separate(db, name, at):
    # Same keys, same revision, same answer and full proof in Python.
    # The baseline knows the schema and skips corruption and input checks.
    steps, keys, ids = [], [], []
    for relation in RELATIONS:
        address = "@relation/1/sid%2Fmain/" + name.replace("%", "%25").replace("/", "%2F") + "/" + relation
        rule = db.get(address, at=at)
        keys.append(address)
        ids.append(rule.id)
        reports = []
        steps.append((rule.id, address, name, relation, reports))
        if not rule.id:
            return "missing", None, keys, None, steps
        values = set()
        for key in rule.text.splitlines()[1:]:
            record = db.get(key, at=at)
            reports.append((record.id, key, record.text))
            keys.append(key)
            ids.append(record.id)
            if record.id:
                values.add(record.text)
        if len(values) > 1:
            return "conflict", None, keys, None, steps
        if not all(ids):
            return "missing", None, keys, None, steps
        name, = values
    return "resolved", name, keys, ids, steps


def latency(times):
    ordered = sorted(times)
    return dict(ns=[ordered[math.ceil(p * len(times))-1] for p in (0.50, 0.95, 0.99)],
                per_second=round(1e9 * len(times) / sum(times)))


def compare(db, view, expected, repeat):
    order = sorted(expected)
    random.Random(314159 + repeat).shuffle(order)
    times = defaultdict(list)
    digest = hashlib.sha256()
    for position, name in enumerate(order):
        methods = (native, separate) if (position+repeat) % 2 else (separate, native)
        observations = []
        for method in methods:
            start = perf_counter_ns()
            result = method(db, name, view)
            times[method.__name__].append(perf_counter_ns()-start)
            observations.append(result)
        if observations[0] != observations[1] or result[:2] != expected[name]:
            raise ValueError(f"proof or SQL mismatch at {position}")
        digest.update(json.dumps((name, result), separators=(",", ":")).encode())
    return dict(queries=len(order), sha256=digest.hexdigest(),
                **{name: latency(values) for name, values in times.items()})


def run(root, path):
    views, previous, stats = [], {}, {}
    for day in DATES:
        records, answers, totals = snapshot(root, day)
        totals.update(live=len(records), outcomes=Counter(status for status, value in answers.values()))
        writes = sorted(k for k in records.keys() | previous.keys() if records.get(k) != previous.get(k))
        totals.update(added=len(records.keys()-previous.keys()), deleted=len(previous.keys()-records.keys()),
                      edited=len(writes)-len(records.keys() ^ previous.keys()))
        started = perf_counter_ns()
        with AgentStore(path) as db:
            totals["open_ns"] = perf_counter_ns() - started
            costs = []
            for i in range(0, len(writes), 4096):
                block = [Entry(k, records.get(k, ""), erase=k not in records) for k in writes[i:i+4096]]
                started = perf_counter_ns()
                revision = db.write(f"{day}/{i}", block).revision
                costs.append(perf_counter_ns() - started)
            totals.update(batches=len(costs), write_ns=sum(costs))
            started = perf_counter_ns()
            db.checkpoint()
            totals.update(checkpoint_ns=perf_counter_ns()-started, bytes=path.stat().st_size)
        previous = records
        views.append((day, revision, answers))
        stats[day] = totals
    with AgentStore(path) as db:
        for day, at, answers in views:
            stats[day]["passes"] = [compare(db, at, answers, i) for i in range(3)]
        _, _, latest = views[-1]
        last = db.resolve(SCOPE, next(iter(latest)), RELATIONS).revision
        first = views[0][1]
        if db.compact(keep_revisions=last-first+1) != first:
            raise ValueError("unexpected retention boundary")
    with AgentStore(path) as db:
        for day, at, answers in views:
            replay = compare(db, at, answers, 0)
            if replay["sha256"] != stats[day]["passes"][0]["sha256"]:
                raise ValueError("compaction changed evidence")
            stats[day]["reread"] = replay
    return stats


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path)
    cli.add_argument("scratch", type=Path, help="on-disk directory for a fresh journal")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch) as tmp:
        print(json.dumps(run(args.inputs, Path(tmp)/"packages.agent"), indent=2))
