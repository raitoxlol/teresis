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

The weekly and individual lookup results below use the final native
code at `a3f66c0`. The [earlier measurements](../results/relations/packed)
remain available. All builds agreed on every answer and source ID.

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

**Refreshing took 30.30 ms versus 180.90 ms to rebuild**, a 5.97×
speedup using the medians of 21 trials. Daily medians favored refresh
on all seven dates. Building the first batch took 174.25 ms.

| February 2025 | Evidence changed | Answer or status changed | Rebuild, ms | Refresh, ms |
| --- | ---: | ---: | ---: | ---: |
| 2 | 322 | 320 | 260.78 | 57.74 |
| 3 | 392 | 374 | 209.99 | 30.30 |
| 4 | 558 | 529 | 230.64 | 36.96 |
| 5 | 436 | 399 | 179.18 | 36.57 |
| 6 | 611 | 604 | 173.87 | 28.44 |
| 7 | 587 | 582 | 177.85 | 29.87 |
| 8 | 616 | 607 | 179.04 | 29.68 |
| Rewrite every live record, separate control | 71,980 | 0 | 196.43 | 186.52 |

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
the call alone took 162.45 ms to rebuild and 10.13 ms to refresh.
Copying just the changes took another 6.78 ms at the median on the
refresh side. Replacing every live record with identical text and a new
ID erased most of the advantage. A missing declaration can stay absent
even when every live record changes.

Import and checkpoint took 2.44 s across all eight days, including
preparing entries from parsed records. The process peaked at 901.3 MiB.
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
| 1 | Separate reads | 24.45 | 42.46 | 52.76 | 36,251 |
| 1 | One native proof | 19.31 | 33.87 | 41.93 | 47,130 |
| 8 | Separate reads | 21.57 | 35.38 | 46.44 | 43,901 |
| 8 | One native proof | 16.93 | 27.08 | 37.02 | 57,234 |

The first import wrote 293,861 live records in 72 batches. Writes took
2,135 ms and the checkpoint took 221 ms. Reopening took 598 ms. The
second import added 2,329 records, edited 5,974 and erased 2,688.
Three batches took 75 ms plus 17 ms for the checkpoint. The journal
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

The [probe](allocations.cpp) compares `a91eb11` with `a0595f6` after one
warm build on the same input. The validation fix in `a3f66c0` reproduced
the latter counts exactly. The probe counts calls and cumulative
requested bytes for ordinary C++ `operator new` on the calling thread.
It excludes aligned allocations, other direct uses of malloc and Python.
The [counts](../results/relations/allocations.json) are specific to the
compiler and allocator. They do not measure peak memory or latency.

### Was the new layout faster?

An [early weekly run](../results/relations/initial-refresh.json) took
199.03 ms to rebuild and 32.86 ms to refresh. The [first packed build](../results/relations/packed/refresh.json)
took 273.01 and 42.84 ms on a later run under different load. To isolate
the effect of the change, we kept both observations and ran
a [separate comparison](paired.md). We alternated the two builds on one
journal with the same Python version, four trials on each date. The
[answers and changes](../results/relations/packed/paired.json) agreed on every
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

### What did validating Unicode cost?

The final build rejects whitespace-only values and embedded Unicode
line breaks. Without that check, two records containing only a full-width
space could produce a publishable blank answer. We compared `a0595f6`
and `a3f66c0` with the [alternating protocol](paired.md). Each
[time](../results/relations/paired.json) below
includes returning the whole dictionary to Python.

| Edits | Operation | Before, ms | After, ms | Faster after |
| --- | --- | ---: | ---: | ---: |
| Daily | Rebuild | 187.75 | 190.78 | 9/28 |
| Daily | Refresh | 30.32 | 31.15 | 12/28 |
| No edits | Rebuild | 189.67 | 182.95 | 3/4 |
| No edits | Refresh | 34.30 | 38.16 | 1/4 |
| Full rewrite | Rebuild | 207.57 | 189.80 | 4/4 |
| Full rewrite | Refresh | 174.57 | 187.57 | 0/4 |

The stricter build took 0.83 ms longer for the median daily refresh.
Full rewrites took longer to refresh on every paired trial. We kept
the check to prevent publishing blank evidence. The no-edit control
also varied even though it reused all rows. These timings include
run-to-run variation and Python allocation costs.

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

For the [paired timing checks](paired.md), use this checkout's script
on both the earlier builds and the current installation.

```sh
for rev in a91eb11 a0595f6; do
    mkdir "$work/$rev"
    git archive "$rev" | tar -xC "$work/$rev"
    python -m venv "$work/$rev-env"
    TERESIS_BUILD_MMAP=1 "$work/$rev-env/bin/python" -m pip install "$work/$rev"
done
python -m bench.relations.paired .data/relations/debian "$work" \
    "$work/a91eb11-env/bin/python" "$work/a0595f6-env/bin/python" >"$work/packed.json"
python -m bench.relations.paired .data/relations/debian "$work" \
    "$work/a0595f6-env/bin/python" "$(command -v python)" >"$work/validated.json"
python -m bench.relations.paired --report "$work/packed.json"
python -m bench.relations.paired --report "$work/validated.json"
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
