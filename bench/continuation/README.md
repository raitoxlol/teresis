# What else belongs to this task?

An agent has one key in hand. Before reading more material, what other
keys might belong to this task? A second question is whether we can
replace the existing natural-language search. We tested them separately.
The decisions apply to the opt-in native agent journal.

## Decisions

* Keep explicit working-set prediction. The agent supplies a key and
  receives leads to verify. No word matching, BM25, vector encoder or
  search result contributes to a prediction. See [how to use it](../../docs/agent-engine.md#resume-from-one-key).
* Reject the first exact-only design as a standalone predictor. It got
  443/931 top-five hits against BM25's 452, despite better reciprocal rank.
* Reject the content-only replacement. Keep existing text search available
  for open questions. No combination of ranks was selected on these labels.

The [original protocol](../unified_protocol.md) proposed fusion. The
[replacement protocol](../continuation_protocol.md) superseded that plan
before scoring. The [transfer protocol](transfer.md) records the second
design, its decision rule and the subsequent external audit. No training,
per-project rules, tuned constants, dropped misses or test-time labels.

## How the native index works

Each confirmed read set creates one event. The journal keeps a stream of
event references for each identity and each node of a slash-delimited
address tree. A group touching several members in one scope enters that
scope's stream once. This avoids generating all pairs from a large group.
Queries visit exact identity, then enclosing scopes, deepest first, then
the project root. Each level fills only remaining slots.

At one level, scan visible events newest first. The j-th event splits 1/j
equally among its members other than the cue. A singleton can advance
the clock without casting a vote. Retired members keep their share so
removing a file cannot amplify a survivor. Resolve ties by latest supporting
revision and then original record ID. A heap checks the best candidates
against the requested live view until enough survive. Unrelated work in
another branch contributes neither weight nor age. A new key can still
use enclosing scopes. Root-level suggestions can be weak.

Different keys can share a scope ranking at the same branch and revision.
By the time a query reaches a scope, it has returned every live companion
that voted alongside the cue. Removing the cue from the divisor only
affects those companions, so the remaining weights are independent of the
cue. For up to 32 requested suggestions, the store keeps up to 64 recent
scope rankings in memory. Each has one extra slot to cover the cue itself.

The implementation stores one copy of the member IDs per event plus
stream offsets and an identity dictionary. On a cache miss, query cost
depends on all visited stream memberships. A rare key with few neighbors
may reach the whole project, including invisible events that must be
skipped. The root ranking reserves space for all learned identities. A
folder initially reserves the smaller of its event count and the number
of learned identities. Scores accumulate directly in the ranking vector.
Compaction drops events older than the floor. It rebuilds retained work
from the same read receipts and preserves identity across edits. A
suggestion cannot authorize publication or create an evidence edge.

## Predicting the rest of a change

Use the 300 first-parent changes ending at each pinned head. Initialize
the file set from the parent of the first change. Start with empty event
history. Learn the first 200 changes, then evaluate every multi-file
change in the final 100 before learning it. Teresis had only 144 changes
at the pinned head, hence 44 warm-up changes. A merge is compared with
its first parent. A rename counts as deletion plus creation. The cue
minimizes SHA-256 of commit ID concatenated with path. Score one hit if
any other touched file occurs among the first five unique live predictions.
Unknown anchors, entirely new targets and empty results count in the
denominator. Single-file changes are still learned. There is no access to
diff contents, messages or future history during scoring.

Search controls on 2f8de1d index the same groups as newline-separated
paths in sorted order. Project the top five episodes onto distinct live
companions in episode order, then member order. The later full-depth audit
lets each control rank the entire history before projection. This addresses
a disadvantage when episodes repeat the same files. Full-depth RRF also
changes the depth at which its rankings fuse. All controls get the same
parent snapshot. Additional controls use character trigram Jaccard over
live paths, co-edit count, latest co-edit and global recency.

### Top-five hits by block

| Block | Changes | Work | Exact only | BM25 | Expanded | MiniLM | RRF | Full BM25 | Full expanded | Full MiniLM | Full RRF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| [Exploratory](explore.jsonl.gz) | 931 | 530 | 443 | 452 | 430 | 365 | 444 | 489 | 447 | 439 | 474 |
| [Earlier](earlier.jsonl.gz) | 779 | 415 | 348 | 368 | 338 | 278 | 351 | 396 | 352 | 325 | 376 |
| [External](external.jsonl.gz) | 416 | 217 | 182 | 177 | 180 | 175 | 187 | 196 | 189 | 204 | 211 |

The first block informed the change of representation. Exclude it from
transfer estimates. The second block ends 300 first-parent changes before
the first on the same twelve external projects. It shares project context
and potentially files. The third uses six additional repositories pinned
after the earlier comparison. All three start from empty activity streams.

On the earlier block the predictor beat all original controls on both
hit@5 and MRR@5 (.4038 versus .3518 for BM25). It gained 86 hits and lost
39 to that control. Full-history BM25 narrowed the margin to 62 gains and
43 losses. The project bootstrap interval for the latter difference spans
−0.23 to +5.09 percentage points. It lost to full-history BM25 on Django,
Matplotlib, pytest and SymPy. On the exploratory block it also lost to
BM25 on SymPy.

| External project | Changes | Work | Full BM25 | Full RRF |
|---|---:|---:|---:|---:|
| Go | 80 | 31 | 32 | 32 |
| ripgrep | 38 | 24 | 26 | 25 |
| TypeScript | 88 | 38 | 20 | 32 |
| Redis | 66 | 28 | 26 | 27 |
| fmt | 72 | 62 | 60 | 58 |
| Ruby | 72 | 34 | 32 | 37 |

On the external block the predictor gained 37 and lost 31 against full
RRF. MRR@5 was .4245 versus .3822. The hit-rate difference interval spans
−2.19 to +4.72 points. Just six projects and a tie is plausible. TypeScript
alone accounts for the net six-hit difference. Earlier and external
blocks have different strongest controls. We do not select a control
separately for each question.

### Descriptive pool of both transfer blocks

| Method | First | Top five / 1,195 | MRR@5 | Work gains / losses | p50 / p95 µs |
|---|---:|---:|---:|---:|---:|
| Native working sets | 404 | 632 | .4110 | — | 38 / 403 |
| Full BM25 | 339 | 592 | .3634 | 106 / 66 | 266 / 785 |
| Full RRF | 316 | 587 | .3502 | 119 / 74 | 872 / 5,786 |
| Full expanded | 247 | 541 | .2982 | 150 / 59 | 687 / 5,274 |
| Full MiniLM | 288 | 529 | .3151 | 162 / 59 | 406 / 974 |
| Five-episode BM25 | 332 | 545 | .3471 | 148 / 61 | 35 / 112 |
| Exact only | 346 | 530 | .3488 | 102 / 0 | 16 / 114 |
| Co-edit count | 328 | 512 | .3344 | 142 / 22 | 65 / 309 |
| Latest co-edit | 245 | 448 | .2696 | 194 / 10 | 44 / 237 |
| Path similarity | 235 | 418 | .2551 | 337 / 123 | 13,035 / 1,283,650 |
| Global recency | 158 | 311 | .1794 | 377 / 56 | 176 / 2,502 |

The pooled hit rate was 52.9% against 49.5% for full BM25. The paired
difference was +3.35 points with a descriptive 95% project bootstrap
interval of +0.51 to +6.69. The pool is a post-hoc summary. Intervals
use 10,000 resamples of whole projects with replacement, seed 143, and
the ratio of pooled hit difference to pooled sample size each time.
There is no multiple-comparison correction. The projects were selected
for availability and language coverage. These are historical changes,
not actual agent reads. A co-edit can be incidental. This says nothing
directly about solving issues, general conversation or final answers.

The installed wheel replayed all 2,126 cases with real work receipts,
matching each prototype first-hit rank and reproducing each ordered
prediction after checkpoint and reopen at the original revision.
Five-episode BM25 has better pooled tail latency. Full-depth controls
materialize and project every matching episode through Python. A native
early-stopping projector could reduce that cost. Path, count and recency
are simple Python quality controls. Do not use their timings to infer a
language-independent speed difference. The separate 50k and 250k
regression checked 3,600 historical and current ranked lists, including
their scores, against 2f8de1d. It measures compatibility of the old search,
not working-set scalability.

## Rebuilding a question from fragments

The other prototype chooses disjoint byte spans to copy from each source.
A dynamic program trades the information in matching trigrams against
the cost of addressing the source. It scans every source and uses space
proportional to question length times document count. It is benchmark-only.

| Corpus | Questions | BM25 | Expanded | MiniLM | RRF | Fragments |
|---|---:|---:|---:|---:|---:|---:|
| LoCoMo10 turns | 1,536 | 784 | 997 | 705 | 989 | 948 |
| RULER QA 1 and 2 | 200 | 151 | 156 | 140 | 157 | 151 |
| SciFact test | 300 | 226 | 237 | 225 | 237 | 219 |
| Top-five hits | 2,036 | 1,161 | 1,390 | 1,070 | 1,383 | 1,318 |
| Top-one hits | | 728 | 873 | 574 | 802 | 862 |
| MRR@5 | | .4388 | .5251 | .3709 | .5045 | .5081 |
| p50 / p95 µs | | 51 / 321 | 611 / 5,094 | 93 / 341 | 652 / 5,168 | 689 / 54,076 |

Fragments gained 98 and lost 170 against expanded text. The SciFact
p95 alone reached 91 ms. We kept all category 1–4 LoCoMo questions with
parsed evidence, all questions from both RULER QA contexts (including
missing answers), and the entire SciFact test qrels. A hit needs one gold
turn, normalized answer-containing document or positive citation. This
does not measure answer correctness or whether all necessary evidence
was found. Dense and RRF controls use the same quantized MiniLM L6 v2
ONNX model with 256 tokens, masked mean pooling and normalized outputs.
Model time is excluded. The journal packs vectors to signed bytes.

## Reproduction

Linux x86-64, Intel Core i5-8259U, four cores / eight threads, 32 GiB
RAM, tmpfs scratch, GCC 16, CPython 3.12. Timings are single-pass wall
times through Python including result projection, excluding preparation,
writes, encoding and startup. Durability calls stay enabled. Temporary
storage does not simulate power loss. The machine was shared with builds
and tests. These times are diagnostic. Each control uses its own normal
API and result representation. The experiments do not measure end-to-end
agent latency or establish a speed advantage on other machines.

Use a full clone with the pinned Teresis revision. The following commands
install both arms separately. The script downloads the public corpora,
model and Git trees, checks input digests, stages embeddings once per
block, runs the comparisons and emits raw outcomes and summaries. A fresh
scratch directory avoids reusing stale model caches.

```sh
set -eu
tmp=$(mktemp -d)
python3.12 -m venv "$tmp/env"
. "$tmp/env/bin/activate"
python -m pip install build numpy==2.5.5 pyarrow==26.0.1 tokenizers==0.22.2 onnxruntime==1.32.0 pybind11==3.1.0
mkdir "$tmp/base"
git archive 2f8de1d | tar -x -C "$tmp/base"
export TERESIS_BUILD_MMAP=1
python -m pip install --target "$tmp/control" "$tmp/base"
python -m build --outdir "$tmp/wheels"
python -m pip install "$tmp"/wheels/*.whl
CONTROL="$tmp/control" bash bench/continuation/reproduce.sh "$tmp/data"
gzip -dc bench/continuation/{earlier,external}.jsonl.gz > "$tmp/pool.jsonl"
for file in "$tmp/pool.jsonl" bench/continuation/*.jsonl.gz; do
    python bench/continuation/report.py "$file"
done
```

Each checked-in row contains project or corpus, change SHA or question
ordinal, and pairs of first matching rank (zero for a miss) and integer
microseconds by method. Use `scope` for the durable implementation,
`prototype` for the all-candidate in-memory cross-check, `episode` for
the rejected exact-only design, `all_*` for the deeper controls and
`copy` for fragments. `heads` in the script corresponds to `explore`.
The report includes per-project outcomes, paired gains/losses and
nearest-rank latency percentiles. The raw outcomes contain no source
texts, repository paths or model weights.
