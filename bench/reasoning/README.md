# What can Teresis work out from memory?

**Counting saved events works. Answering open questions remains unreliable.**
Teresis agreed with SQLite on every tested month and every parent-to-child
date difference in three public projects. On LongMemEval S the more willing
of two experimental readers got only **26 of 470** answerable questions
right. It also made false claims when the answer was missing. Neither
reader ships in the wheel or the agent server.

For chat, an agent can now find a reply using words that appeared only in
the prompt. Ordinary search is unchanged. See the
[agent examples](../../docs/agent-engine.md#when-the-answer-is-in-a-reply)
and the [per-question results](../results/reasoning).

## Did we find the messages people needed?

Each method could read **ten excerpts sharing 4,096 UTF-8 bytes**. A
reference message counts as found if any part of it appears. “All in full”
requires every labeled message from first byte to last. Neither one means
the reader answered correctly. A single long message can exceed the entire
budget. Keys, offsets and JSON encoding cost extra.

| How Teresis chose messages | S, all found | S, all in full | M, all found | M, all in full |
| --- | ---: | ---: | ---: | ---: |
| Usual search | 324 | 239 | 268 | 191 |
| Replace clipped notes with whole notes when possible | 329 | 245 | 286 | 216 |
| Follow replies | **331** | **255** | **272** | **202** |
| Put the inferred speaker first, without following replies | 336 | 319 | 305 | 280 |
| Follow replies and put that speaker first | 332 | 320 | 281 | 275 |

Each column is out of 470. [LongMemEval S and M](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned)
use the same questions with different amounts of history. They are two
tests of the same questions. The other 30 questions in each set have no
answer. All 500 ran separately on each set. Previous retrieval studies
already exposed these sets.

**What changed for individual questions?** Following replies recovered
every needed message on 16 S questions and lost at least one on 9.
On M it gained 19 and lost 15. For all messages in full the corresponding
gains and losses were 25 and 9 on S, 24 and 13 on M. On the primary
combined experiment with speaker priority, all in full gained 85 and
lost 4 on S, gained 89 and lost 5 on M. Large gains in one measure can
sit alongside losses in another.

| At the same limit | S, any message | M, any message | S, answer words | M, answer words |
| --- | ---: | ---: | ---: | ---: |
| Usual search | 417 | 379 | 192 | 170 |
| Replace clipped notes | 422 | 393 | 194 | 178 |
| Follow replies | 425 | 382 | 202 | 177 |
| Speaker first only | 391 | 387 | 160 | 163 |
| Follow replies and put the speaker first | 392 | 365 | 161 | 150 |

“Answer words” repeats the [earlier literal check](../coverage.md). It
looks for the reference words inside one excerpt in a labeled session.
Requiring whole words in the body of a labeled message gave 146, 154
and 140 on S for usual search, following replies and combining the two
ideas. On M that was 132, 137 and 128. Matching words can be accidental.

### Why speaker priority is optional

The [plan](protocol.md) tested the combined option first. It cleared the
announced thresholds. Breaking down the results **afterward** exposed
a serious failure. “What was I advised to do?” mentions the user first
even though the assistant supplied the advice. Pushing all user messages
ahead of replies can bury the answer. This table counts questions where
every labeled message appeared, including clipped messages.

| Question type | Questions | S usual | S follow replies | S both | M usual | M follow replies | M both |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Assistant's statements | 56 | 52 | 54 | 7 | 52 | 54 | 7 |
| User's statements | 64 | 60 | 62 | 61 | 52 | 54 | 59 |
| Preferences | 30 | 12 | 15 | 18 | 5 | 7 | 13 |
| Changed facts | 72 | 59 | 59 | 68 | 52 | 52 | 63 |
| Multiple sessions | 121 | 54 | 54 | 80 | 37 | 39 | 58 |
| Time | 127 | 87 | 87 | 98 | 70 | 66 | 81 |

The new `conversation` call follows replies. Callers can set
`speaker_first=True` when their own wording identifies the desired speaker.
The [follow-up log](followup.md) records the decision and its timing. The
engine never sees the question type. The speaker-only variant stays in
the benchmark. For the other two limits, here are the changes in the
number of questions with every message present. Each cell shows S / M.

| Limit | Usual | Replace clipped notes | Follow replies | Speaker first | Both |
| --- | ---: | ---: | ---: | ---: | ---: |
| 5 in 4,096 bytes | 265 / 212 | 271 / 214 | 252 / 211 | 288 / 241 | 277 / 222 |
| 3 in 960 bytes | 208 / 169 | 213 / 172 | 183 / 151 | 229 / 182 | 219 / 167 |

The new tool can spend a scarce slot on the other half of the same
exchange. At three excerpts that hurt coverage on both sets.

### Does it transfer to coding conversations?

We used all 576 questions from five [recall-eval](https://huggingface.co/datasets/huggingface/recall-eval)
sets, including tool messages and untranslated questions. Each search
got eight excerpts in 4,096 bytes. A hit here means **at least one**
labeled message. These sets have no reference short answers. The
independent test was fresh when the policies were fixed.

| History | Questions | Usual | Replace clipped notes | Follow replies | Speaker first | Both |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| funes-memory | 240 | 108 | 107 | 108 | 108 | 108 |
| ShareGPT English | 100 | 95 | 95 | 95 | 95 | 95 |
| ShareGPT Chinese | 100 | 30 | 30 | 36 | 30 | 36 |
| SWE-chat Portuguese | 36 | 24 | 24 | 24 | 24 | 24 |
| SWE-chat Chinese | 100 | 21 | 20 | 20 | 21 | 20 |
| Total | 576 | 278 | 276 | 283 | 278 | 283 |

The net gain of five came from six more hits in ShareGPT Chinese and one
fewer in SWE-chat Chinese. The first result got worse. A labeled message
ranked first on 99 questions with usual search and 88 with reply linking.
An intact labeled message appeared somewhere on 34 and 37 respectively.
The report command below prints each set's first-place count, mean
reciprocal rank, and paired gains and losses.

## Did Teresis give a correct answer?

Both benchmark readers see only the question, its reference day when
available, and the exact excerpts. Neither sees other text, labels or
categories. No LLM, smaller language model, encoder or judge was used.

The first reader searches intact statements for all subject words. It
can normalize a date, calculate elapsed time and resolve an explicit
dated correction. The second starts from possible names, quantities
and dates, requires a majority of the distinct subject words in the
same statement and prefers more matches, then closer matches. It
declines equally supported conflicting values. Neither counts search
hits as events. Each answer cites source IDs. A citation by itself
does not prove the answer.

The table counts whole answers. “Correct” includes exact matches after
case and word normalization plus equivalent date or number forms. Units
must agree. An abstention on an answerable question earns zero. False
answers to unknowns are separate. These are strict local checks. They
can reject a valid paraphrase or accept a coincidental guess. We did
not run the [official LongMemEval judge](https://github.com/xiaowu0162/LongMemEval/blob/main/src/evaluation/evaluate_qa.py).

| Questions and search | Reader | Correct | Of those, equivalent | Wrong | Declined | False answers on unknowns |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| S usual | Statements | 4 | 0 | 7 | 459 | 0 / 30 |
| S follow replies | Statements | 4 | 0 | 8 | 458 | 0 / 30 |
| S both | Statements | 4 | 0 | 8 | 458 | 0 / 30 |
| S usual | Values | 26 | 4 | 64 | 380 | 3 / 30 |
| S follow replies | Values | 26 | 4 | 63 | 381 | 3 / 30 |
| S both | Values | 26 | 4 | 65 | 379 | 3 / 30 |
| M usual | Statements | 4 | 0 | 7 | 459 | 0 / 30 |
| M follow replies | Statements | 4 | 0 | 6 | 460 | 0 / 30 |
| M both | Statements | 4 | 0 | 8 | 458 | 0 / 30 |
| M usual | Values | 25 | 3 | 67 | 378 | 3 / 30 |
| M follow replies | Values | 25 | 4 | 65 | 380 | 3 / 30 |
| M both | Values | 26 | 4 | 71 | 373 | 3 / 30 |
| DROP | Statements | 4 | 1 | 13 | 9,519 | No unknowns |
| DROP | Values | 146 | 4 | 1,905 | 7,485 | No unknowns |
| CoQA | Statements | 52 | 14 | 87 | 7,831 | 0 / 13 |
| CoQA | Values | 320 | 43 | 863 | 6,787 | 1 / 13 |

With reply linking, allowing the second reader to **copy only** gave
25 correct on S and 24 on M. Calculations raised each by one. Only
24 of 26 correct answers on S and 23 of 25 on M cited a labeled message.
Correct words can come from a different source. The first reader's copy
control got three correct on each set. On CoQA the second reader found
288 correct answers that the first missed, and lost 20 the first got
right. Both readers returned more wrong answers than correct answers
on every set. That rules out an agent answer tool under the recorded
safety test.

**Why did more messages yield so few extra correct answers?** We checked
this after scoring. Even when reply linking returned every labeled message
in full, the value reader got **22 of 255** right on S and **21 of 202**
on M. On S it answered 45 of those questions incorrectly and declined 188.
On M it answered 41 incorrectly and declined 140. The reader still has to
identify the right fact, resolve references and apply the right operation.
Better access alone did little for these readers. An agent using the
excerpts directly may do better or worse.

The first reader was frozen at `26a11c4` before seeing answer scores.
The second was frozen at `639845f`. Only
[CoQA development](https://stanfordnlp.github.io/coqa/) was still fresh
for the second reader. Both ran on all 7,983 questions over 500 stories
without earlier reference answers. That makes follow-ups harder. We
treat a turn as unknown only when all human references say unknown.
[DROP development](https://aclanthology.org/N19-1246/) has 9,536 rows,
including a repeated question ID retained as two rows. Each DROP article
or CoQA story occupied a single record. The same 4,096-byte limit applied.
The three search modes returned identical windows on these two sets.
Sometimes the search returned **no text at all** despite having a single
record to search. This happened on 2,018 of 7,983 CoQA questions, including
six unknowns, and 109 of 9,536 DROP questions. Both readers declined every
one of those questions. The totals include these search failures.

### What about the two other search choices?

After the first comparison we replayed all five sets of excerpts from
the original byte ranges. For the first three choices we checked 12,000
reader decisions. All answer grades, copy grades and source IDs matched.
We omitted raw answer text from the results, so the comparison cannot
establish that every answer used identical wording. The other two
choices below used the same readers and limits. We ran this check
after deciding which options to offer agents.

| Questions and search | Reader | Correct | Of those, equivalent | Wrong | Declined | False answers on unknowns |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| S replace clipped notes | Statements | 4 | 0 | 7 | 459 | 0 / 30 |
| S speaker first only | Statements | 4 | 0 | 8 | 458 | 0 / 30 |
| S replace clipped notes | Values | 26 | 4 | 63 | 381 | 3 / 30 |
| S speaker first only | Values | 26 | 4 | 65 | 379 | 3 / 30 |
| M replace clipped notes | Statements | 4 | 0 | 7 | 459 | 0 / 30 |
| M speaker first only | Statements | 4 | 0 | 7 | 459 | 0 / 30 |
| M replace clipped notes | Values | 26 | 4 | 69 | 375 | 3 / 30 |
| M speaker first only | Values | 26 | 4 | 72 | 372 | 3 / 30 |

Review also caught a grading error. Discarding Unicode symbols made
`9` match `−9` and `17` match `17°`. We corrected the grader and checked
all answers and copy controls again. The correction changed no recorded
outcome on either LongMemEval size, CoQA or DROP. These checks remain
sensitive to the wording of an answer.

## Count, correct and compare dated records

We replayed **30,095 real Git commits** from pinned revisions of Requests,
Flask and pytest. Each SHA identified one event. Calendar dates came from
UTC committer timestamps. We generated the requests and checked every
result against SQLite. These structured tests require exact keys or
explicit collections. They do not measure English comprehension.

* **633 of 633** whole-project and monthly reads agreed, including empty
  months, ordering, endpoint IDs and elapsed days.
* **633 of 633** comparisons agreed after simulating 2,872 corrections
  from author day to committer day. An edit can move an event into one
  month and out of another. The complete project still has one event
  per commit.
* **38,099 of 38,099** Git parent-to-child intervals agreed, including
  merges, 23,213 same-day pairs and 15 with a negative gap. A date
  correction never silently reverses the order the caller supplied.

In a separate synthetic test, four readers raced a writer over 250,000
events for 128 rounds. Each write moved one event, revised a second,
deleted a third and added another. All 512 reads agreed with the expected
counts, corrections and signed intervals at the revision the reader got.
The same checks passed after compaction, including a pinned older view.
This is a consistency check with one shared handle.

### Timing and storage

The first prototype on this branch scanned the view on every call. Keeping
one date-ordered collection per open handle made subsequent reads
cheaper. On three runs of the 630 month queries over fixed snapshots,
the median of the three run medians went from **1,037 to 6 microseconds**.
The initial read can be slower. For pytest the first full read took
3.19, 2.73 and 2.23 ms scanning, versus 5.30, 4.76 and 4.91 ms including
the sort. Those tests used temporary memory-backed storage. The first
read built the order after reopening the journal, with no OS cache flush.

For the live replay we used a separate journal per project on Btrfs.
We imported commits in reverse topological order and asked for the
commit's UTC month immediately after each individual synced write.
Each version used the same durability settings. The first version
sorted the events again for every changed view. The second reused
immutable records, removed retired versions and merged just the new
entries. It still reads the snapshot bitmaps and can copy the whole
ordinal array. This trades memory proportional to one collection for
less work after an edit. A different scope evicts the previous one.

All **180,570** checks matched. Across the three runs per version, the
middle read latency (median of the run medians) fell from **3,533.1 to
35.5 microseconds**. The combined workload varied. Applying changes was
faster in two pairs and slower in one. In the first pair the median
write took 22.1 ms instead of 13.6 ms, enough to outweigh the read
savings. This change only affects the reader.

| Pair | How the calendar updated | Read p50 / p95 / p99 (µs) | Write p50 / p95 / p99 (µs) | Pairs per second | Errors |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | Sort again | 2,093.6 / 13,299.9 / 29,922.1 | 13,591.7 / 25,415.3 / 32,216.5 | 53.6 | 0 |
| 1 | Apply changes | 35.5 / 67.8 / 466.4 | 22,102.9 / 41,002.1 / 72,314.5 | 43.5 | 0 |
| 2 | Apply changes | 36.5 / 54.6 / 314.3 | 13,878.0 / 26,782.4 / 53,733.2 | 65.6 | 0 |
| 2 | Sort again | 4,214.3 / 24,238.2 / 63,531.7 | 14,774.7 / 31,548.0 / 94,743.0 | 38.0 | 0 |
| 3 | Sort again | 3,533.1 / 12,640.8 / 38,428.6 | 13,958.7 / 26,228.7 / 56,729.1 | 46.0 | 0 |
| 3 | Apply changes | 31.2 / 45.5 / 123.9 | 13,575.3 / 23,377.2 / 37,359.1 | 66.5 | 0 |

Rows are in execution order. Two attempts at the incremental runs were
interrupted before the last commit. We excluded those incomplete files
and restarted each run from an empty journal. No complete run was dropped.
The table uses one journal per project and a separate file per run.

The test system ran Linux x86-64 on a 4-core, 8-thread Intel Core
i5-8259U with 32 GiB RAM, GCC 16 and CPython 3.12. It was shared.
Background builds and other disk traffic varied between runs. The live
replay and conversation timings use nearest rank. The fixed-snapshot
medians average the middle two when needed. Throughput counts complete write and
read pairs over the time spent in those calls. It excludes Git, SQLite,
setup and output. The event measurements check correctness against SQL.
They make no speed claim against SQLite.

### How long did conversation search take?

These are retrieval calls in milliseconds for all 500 histories per
size, at ten excerpts. The clock includes returning the excerpts to
Python. It excludes import, reopen, grading and the experimental reader.
We rotated which method went first. One reading per method and question on
a shared machine is too noisy to claim a search speedup. The slowest
one percent got worse on S with reply linking.

| Search | Median | p95 | p99 | Mean text bytes |
| --- | ---: | ---: | ---: | ---: |
| S usual | 5.575 | 15.008 | 35.171 | 3,604 |
| S follow replies | 5.501 | 14.304 | 61.344 | 3,662 |
| S both | 4.879 | 13.821 | 22.525 | 3,093 |
| M usual | 5.352 | 15.677 | 39.076 | 3,600 |
| M follow replies | 5.425 | 14.158 | 34.026 | 3,658 |
| M both | 4.998 | 12.032 | 34.553 | 3,152 |

The timed development extensions used the same compiler flags for each
side (GCC 16, C++20, `-O2` for the agent and its binding). The comparison
against a separately built wheel checks evidence and outcomes. Expect
times to vary.

## How to reproduce

Run from the repository root in a fresh CPython 3.12 environment with
Git, curl and a C++20 compiler. Use an empty working directory on the
filesystem you intend to measure. The inputs take several gigabytes.
No software from those datasets is executed.

```sh
python -m pip install pybind11==3.1.0 ijson==3.4.0.post0 pyarrow==26.0.1
TERESIS_BUILD_MMAP=1 python -m pip install .
mkdir -p .data
work=$(mktemp -d ./.data/reasoning.XXXXXX)
python -m bench.reasoning.fetch "$work/data"
TMPDIR="$(cd "$work" && pwd)" bash bench/reasoning/run.sh "$work/data" "$work/results"
python -m bench.reasoning.audit bench/results/reasoning --compare "$work/results"
python -m bench.reasoning.stress
```

The [checksums](checksums.txt) pin all input files. The script fetches
only commit history for the three [Git revisions](projects.py).
SWE-chat also uses a pinned [pi-web](https://huggingface.co/datasets/woxQAQ/pi-web)
file referenced in its session manifest. Separate external pi collections
were outside the protocol. The runner writes each history, checkpoints,
closes, reopens and runs all questions. Conversation keys are numeric
ordinals under session prefixes. Speaker and date headers consume bytes.
The comparison starts with the same 50 text matches. Usual search takes
the first few and the runner verifies its output against native passage
search. Each matched user prompt or assistant reply gives half its score
to its partner once. A partner outside the initial 50 can receive credit. The native window selector stays fixed. The prototype
and the wheel must return identical ordered source IDs, offsets and
lengths. The runner also checks the returned bytes against the source.

To repeat the timing comparisons, use the **current** runner with separate
builds of each earlier engine. The fixed-view pair is `8cde973` and
`7d08cfd`. The live pair is `639845f` and `ff5c8ad`. These commands use
release wheels with the same build settings on each side. Independent
builds at each revision agreed with every recorded result other than
timings. Compiler flags and machine load affect timings.

```sh
for rev in 8cde973 7d08cfd 639845f ff5c8ad; do
    mkdir "$work/src-$rev"
    git archive "$rev" | tar -x -C "$work/src-$rev"
    TERESIS_BUILD_MMAP=1 python -m pip install --no-deps --target "$work/$rev" "$work/src-$rev"
done
for rev in 8cde973 7d08cfd; do
    for trial in 1 2 3; do
        PYTHONPATH="$work/$rev" python -m bench.reasoning.projects "$work/data/repos" > "$work/$rev-$trial.jsonl"
    done
done
trial=0
for rev in 639845f ff5c8ad ff5c8ad 639845f 639845f ff5c8ad; do
    trial=$((trial+1))
    PYTHONPATH="$work/$rev" TMPDIR="$(cd "$work" && pwd)" \
        python -m bench.reasoning.live "$work/data/repos" > "$work/live-$trial.jsonl"
done
```

Inspect the stored results without downloading a corpus or building C++.

```sh
python -m bench.reasoning.audit bench/results/reasoning
python -m bench.reasoning.retrieval report bench/results/reasoning/retrieval/lme.jsonl.gz
python -m bench.reasoning.answers report bench/results/reasoning/answers/lme.jsonl.gz
python -m bench.reasoning.answers report bench/results/reasoning/controls/lme.jsonl.gz
```

The files include evaluation IDs, message positions, byte ranges and
outcomes. They omit private paths, messages, questions and answer text.
The audit compares every field except timings. It checks the excerpt
sizes, verifies citations against the selected messages and prints the
answer counts on questions where every labeled message was returned
in full. DROP and CoQA each have one possible source per question.
