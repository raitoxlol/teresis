# What can an agent still rely on after an edit?

A build agent needs a source release that works for two platforms.
A project can tell Teresis which records on each platform establish
the release and which record gives its source file. Teresis follows
those links at a single revision. It returns the file and the full
list of sources, or shows where the records disagree or run out.
When the agent returns tomorrow it can ask what needs checking again.

**The application supplies the relationships.** The [native operations](../../docs/agent-engine.md)
need no model. They don't infer what a sentence means. We also tested
whether Teresis could answer questions directly from ordinary messages.
[All three attempts missed the target](answers.md). On LongMemEval S
the approach that got four more answers right also got 43 more wrong.
None of those readers is in the installed package. The tests below get
no credit toward a language score.

## A week of updates

We followed all 72,116 binary packages in Debian unstable main on
1 February 2025 through seven daily imports. No sampling. Each package
had to point to the same source release on amd64 and arm64, then to a
single source descriptor. A package that disappeared stayed on the list.
The [protocol](refresh.md) fixed this workload before implementation.

Across 504,812 checks, **3,522 decisions had different evidence**. Of
these, 3,415 gave a different answer or status. The other **107** still
gave the same answer. An agent comparing only answer text and status
would miss those changes. A saved conclusion may still cite a retired ID.

All answers agreed with SQL over the original metadata. We also compared
the full steps, sources, IDs and values returned by individual lookups
at adjacent revisions. Refresh reported every change and no extra ones.
Jumping from the first revision to the last after compaction and reopen
found the same 3,164 changes as comparing those endpoints directly.

**Refreshing took 42.84 ms versus 273.01 ms to rebuild**, a 6.37×
speedup using the medians of 21 trials. Daily medians favored refresh
on all seven dates. Building the first batch took 174.68 ms.

| February 2025 | Evidence changed | Answer or status changed | Rebuild, ms | Refresh, ms |
| --- | ---: | ---: | ---: | ---: |
| 2 | 322 | 320 | 262.38 | 42.84 |
| 3 | 392 | 374 | 307.58 | 48.67 |
| 4 | 558 | 529 | 397.41 | 55.27 |
| 5 | 436 | 399 | 315.03 | 49.92 |
| 6 | 611 | 604 | 267.05 | 34.64 |
| 7 | 587 | 582 | 188.48 | 30.82 |
| 8 | 616 | 607 | 202.07 | 29.55 |
| Rewrite every live record, separate control | 71,980 | 0 | 194.45 | 175.38 |

The baseline is one call to `resolve_many` on the **same optimized
engine**. Both methods use the same open journal and revision, with
normal read locks. Refresh checks all previously live IDs and absent
keys. It follows the relationships again only if the evidence changed.
It still has to scan the previous batch. The [script](refresh.py) alternates
order over three trials per day, after checking the individual proofs.
These are warm reads. The full times include converting all 72,116
outcomes to a Python dictionary on both sides. The separate measurement
of copying `changes` starts after that conversion. No import, SQL or
grading work is inside the lookup timers.

Across the 21 [daily measurements](../results/relations/refresh.json)
the call alone took 230.23 ms to rebuild and 13.63 ms to refresh.
Copying just the changes took another 8.67 ms at the median on the
refresh side. Replacing every live record with identical text and a new
ID erased most of the advantage. A missing declaration can stay absent
even when every live record changes.

Import and checkpoint took 2.62 s across all eight days, including
preparing entries from parsed records. The process peaked at 898.4 MiB.
That includes the Python import, SQL, all expected answers, saved proofs
and the journal. It cannot tell us the engine's memory use in isolation.

## One question with all its sources

In a [separate replay](paths.md) we used every binary name present at
each endpoint, so the second list can include new names. Of **144,186**
questions, 141,663 resolved, 2,339 lacked at least one required record
and 184 had conflicting reports. The importer and SQL derive source
versions independently from the same fields. Both rely on the same
parser for package stanzas. These are generated questions over real
[archive metadata](https://snapshot.debian.org/). No packages were built
or inspected.

| Day in February | Method | p50 µs | p95 µs | p99 µs | Lookups/s |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | Separate reads | 20.45 | 35.56 | 51.97 | 46,731 |
| 1 | One native proof | 14.75 | 26.55 | 41.48 | 65,671 |
| 8 | Separate reads | 20.84 | 41.16 | 59.36 | 42,952 |
| 8 | One native proof | 15.21 | 30.91 | 45.42 | 60,170 |

The first import wrote 293,861 live records in 72 batches. Writes took
1,477 ms and the checkpoint took 183 ms. Reopening took 537 ms. The
second import added 2,329 records, edited 5,974 and erased 2,688.
Three batches took 72 ms plus 15 ms for the checkpoint. The journal
grew from 57,157,901 to 58,685,616 bytes. These [write times](../results/relations/packages.json)
exclude downloading, parsing and preparing the entries in Python.

[Separate reads](packages.py) use Python to follow the same keys with
`get` at a pinned revision. That baseline knows the schema and skips
malformed-input checks. Both sides return the complete steps and source
IDs. Every proof matched before and after compaction, including the
retained first revision. Three passes shuffle the names with seeds
314159, 314160 and 314161, alternating which method goes first per
question. Each timing column shows the median of the three pass results.
Throughput uses the sum of measured call times, excluding validation
of the result against SQL. This measures the two ways a Python agent
can use the native journal. It doesn't compare database products.

## What the memory profile changed

On the first day's records a sampled C++ profile with GNU gprofng
showed time in the branch lookup, appending individual characters to
keys and allocating and freeing small objects. We kept the same branch
checks, copied runs of ordinary key bytes together, reused lookup space
across subjects and packed the IDs, missing keys and answer text into
buffers owned by each batch.

| Native operation on 72,116 subjects | Calls before | Calls after | Bytes before | Bytes after |
| --- | ---: | ---: | ---: | ---: |
| Build the batch again | 917,151 | 112,401 | 52,790,473 | 22,500,590 |
| Refresh with no edits | 71,952 | 6 | 10,067,174 | 7,558,966 |

The [probe](allocations.cpp) compares commits `a91eb11` and `a0595f6`
after one warm build on the same input. It counts calls and cumulative
requested bytes for ordinary C++ `operator new` on the calling thread.
It excludes aligned allocations, other direct uses of malloc and Python.
The [counts](../results/relations/allocations.json) are specific to the
compiler and allocator. They do not measure peak memory or latency.

### Was the new layout faster?

An [early weekly run](../results/relations/initial-refresh.json) took
199.03 ms to rebuild and 32.86 ms to refresh. The later release run
above took longer for both, with high variability. We kept both and ran
a [separate comparison](paired.md). We alternated the two builds on one
journal with the same Python version, four trials on each date. The
[answers and changes](../results/relations/paired.json) agreed on every
trial. The two controls are separate from the daily medians.

| Operation | Before, ms | After, ms | Faster after |
| --- | ---: | ---: | ---: |
| Daily rebuild, call only | 192.73 | 161.12 | 28/28 |
| Daily rebuild with all answers | 211.41 | 181.56 | 28/28 |
| Daily refresh, call only | 11.60 | 10.13 | 25/28 |
| Daily refresh with all answers | 30.02 | 29.33 | 17/28 |
| Refresh with all answers, no edits | 35.36 | 35.86 | 2/4 |
| Refresh with all answers, all records replaced | 205.09 | 179.12 | 4/4 |

Rebuilding improved consistently. After copying all answers, refresh
was slower on two of the seven daily medians and on the unchanged
control. The large daily speedup comes from reusing evidence across
revisions. We would not promise a noticeable improvement in Python
refresh time from the new layout alone.

## Can an edit silently move a quote?

We gave the engine 5,882 spoken lines from [LoCoMo10](citations.md).
The importer supplied the speaker and the last word where present.
One line had no last word. The [replay](citations.py) checked the original
byte locations, changed every line in 23 groups and checked all decisions
after each group. **All 11,763 citations retired when their source
changed**, even when the same words were still present. All 11,763
resolved again after explicit reissue. The [saved check](../results/relations/citations.json)
includes 270,572 decisions during edits. Restart and compaction preserved
the original, retired and reissued views. This tests attribution given
a location. The importer still has to choose the right words and sources.

## Can Hermes correct a plan after restart?

Two [Hermes MCP clients](hermes_stdio.py) ran the installed server against
one disposable journal. The planner cited two notes to choose a contact.
The editor changed the rotation. The old answer disappeared, retrying a
committed request returned its original receipt, and a new write with
the stale inputs failed. The planner restarted, received the outstanding
correction, cited the replacement and saved the new contact. A fresh
client verified the new plan and all four supporting IDs. The calls and
choice of words were scripted. This checks the real transport and memory
workflow without evaluating the judgment of a language model.

## Reproduce

The measurements used Linux 7.2.15 (Omarchy), x86-64, Intel Core
i5-8259U at 2.30 GHz, four cores and eight threads, 32 GiB RAM,
Btrfs for the package journals, GCC 16.2.1, CPython 3.12.14 and
pybind11 3.1.0. These are local observations with normal durability,
no cache flushes and no concurrent writer in the timed tests. Timing
and RSS vary with the machine and other activity.

Run from a checkout with a C++20 compiler. For the offline tests and
audits of the committed numbers, no datasets or fitting are needed.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install pybind11==3.1.0 ijson==3.4.0.post0
TERESIS_BUILD_MMAP=1 python -m pip install .
mkdir -p .data
work=$(mktemp -d .data/check-XXXXXXXX)
work=$(cd "$work" && pwd)
bash bench/relations/check.sh "$work/reader"
python -m bench.relations.audit_packages
```

For the optional Hermes check, set `HERMES_PYTHON` to the interpreter
that has Hermes Agent and its MCP extra installed. We used Hermes Agent
1.0.6, MCP 2.3.0 and Python 3.14.9 for the client. The script uses the
Hermes connection API, which can change between versions. The server
runs in the Teresis environment above.

```sh
"$HERMES_PYTHON" -W error::ResourceWarning bench/relations/hermes_stdio.py "$(command -v teresis)"
```

The [fetcher](fetch.py) checks every input against a pinned SHA-256
digest and requires curl. Allow about 3.5 GiB for public data plus
scratch space. Use `--only packages` for the Debian archives or
`--only answers` for the other inputs including LoCoMo10. Keep all
downloaded data local and follow each publisher's terms.

```sh
python -m bench.relations.fetch .data
python -m bench.relations.packages .data/relations/debian "$work" >"$work/packages.json"
python -m bench.relations.refresh .data/relations/debian "$work" >"$work/refresh.json"
python -m bench.relations.audit_packages --replay "$work"
python -m bench.relations.citations .data/relations "$work" >"$work/citations.json"
cmp bench/results/relations/citations.json "$work/citations.json"
```

To repeat the allocation comparison, use a clone containing the earlier
commit and the same compiler for both binaries. The probe runs outside
the installed package.

```sh
mkdir "$work/before"
git archive a91eb11 native | tar -xC "$work/before"
for version in before after; do
    tree="$work/before"
    if [ "$version" = after ]; then tree="$PWD"; fi
    c++ -std=c++20 -O3 -Wall -Wextra -Werror -pthread -I "$tree/native/agent" \
        bench/relations/allocations.cpp "$tree/native/agent/store.cpp" \
        "$tree/native/engine.cpp" -o "$work/probe-$version"
done
python -m bench.relations.allocations .data/relations/debian "$work" \
    "$work/probe-before" "$work/probe-after"
```

For the [paired timing check](paired.md), use this checkout's interpreter
and a second installation from the earlier commit. Both run the benchmark
script from this checkout.

```sh
mkdir "$work/earlier"
git archive a91eb11 | tar -xC "$work/earlier"
python -m venv "$work/earlier-env"
TERESIS_BUILD_MMAP=1 "$work/earlier-env/bin/python" -m pip install "$work/earlier"
python -m bench.relations.paired .data/relations/debian "$work" \
    "$work/earlier-env/bin/python" "$(command -v python)" >"$work/paired.json"
python -m bench.relations.paired --report "$work/paired.json"
```

The last [answer experiment](../transfer/protocol.md) runs all readers,
checks the earlier results on ten sets and evaluates two more. It rebuilds
the statistical comparisons locally. These steps can take several minutes.
They compare all non-timing decisions against the stored traces.

```sh
export PYTHONPATH="$work/reader:$PWD"
python -m bench.relations.dictionary .data/relations/words.tar.gz >"$work/tags"
python -m bench.transfer.evaluate .data "$work/tags" "$work/new"
python -m bench.transfer.report --replay "$work/new"
python -m bench.transfer.eligibility .data "$work/new" >"$work/eligibility.json"
cmp bench/results/transfer/eligibility.json "$work/eligibility.json"
python -m bench.transfer.overlap .data >"$work/overlap.json"
cmp bench/results/transfer/overlap.json "$work/overlap.json"
```
