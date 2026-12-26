# Can an agent read the evidence it needs?

At the usual 4,096-byte text limit on LongMemEval_S, five excerpts
selected every annotated turn on **265 of 470** questions. Asking for ten
raised that to **324** with the existing engine. The optional policy in
this change reached **329** at ten. Most of the improvement comes from
asking for more records. Keys, offsets and serialization cost extra.

A turn can appear in the results while its important sentence is missing.
At those same three settings, every annotated turn fit **in full** on
235, 239 and 245 questions. Going from the default to the ten-excerpt
option gained 55 complete sets of turns and lost 45. For a long explanation
a smaller number of excerpts can be much better.

The engine returns source bytes. There is no language model, encoder,
trained scorer, answer generation or judge in these runs. They measure
retrieval. [LongMemEval's QA evaluation](https://github.com/xiaowu0162/LongMemEval/blob/main/src/evaluation/evaluate_qa.py)
requires answers. These results cannot be used as QA accuracy.

## What held the earlier score down?

The [previous test](passages.md) required the reference to appear as a
contiguous sequence of case-folded words inside an excerpt from a labeled
session. The new run reproduced all 500 previous source lists and hit
flags. On the 470 answerable questions, the 324 misses break down as follows.

| Where the literal match was lost | Questions |
| --- | ---: |
| No such sequence in any complete turn of any labeled session | 219 |
| Present in a labeled session, outside the first three turns retrieved | 71 |
| Present in the first three turns, outside their returned windows | 34 |

Even a reader with every labeled session would find only 251 full-turn
literal matches under this normalization. All 30 preference questions
lack one. A number in a date or a different statement can also give false
credit. The supplementary strict measure requires complete source words in
the **body of an annotated turn**, excluding speaker and date headers.
Neither measure checks the meaning of the words. Clipping can create
partial words that fool the original test.

Both variants received all 500 histories in each release. The 30
unanswerable questions in each have no positive evidence target. Both
still returned leads on all 30 at three excerpts. A search hit is not a
decision to answer. S and M share the same question IDs. M tests more
distractors. The releases order their questions differently. Each policy
uses the same order within each release. Do not count these as independent
samples.

### Where to invest next

A diagnostic after the experiment split the 470 S questions at ten
excerpts and 4,096 bytes with the optional policy into three groups.

* **141** missed at least one annotated turn. Check whether a second
  read of related records can find the missing event.
* **84** located every annotated turn but clipped at least one. A
  follow-up read by key could recover the full text. Charge its bytes
  and latency to the comparison.
* **245** returned every annotated turn in full. Even here, **108**
  had no literal reference in any turn of any labeled session. Of those,
  54 involved temporal reasoning and 24 spanned multiple sessions.

The last group is a reason to test date arithmetic and event counting
against confirmed records. It does not establish that all the answers
are derivable. An answer test should require the source IDs, check for
later corrections and measure wrong answers on unanswerable questions.
Use fresh tasks to design those operations. These counts come from the
grader after retrieval and never select a policy.

## What changed

The [protocol](coverage_protocol.md) records the experiments in order.
The first trial kept the leading match and scaled each remaining score
by the square root of the fraction of the record that would fit an equal
share. It found **255** complete sets of turn IDs at three excerpts on S.
It also cut real file localization from **313 to 205** out of 500.
We rejected it. The benchmark retains this control as `cost`.

The second trial, exposed as `prefer_complete=True`, preserves the top
match and every record that already fits. It starts with the normal byte
allocation and considers clipped slots from the lowest rank up. It uses
the existing expanded search pool of 50. A replacement must meet every
condition below.

* It comes from outside the original top k, fits the original slot in
  full and has not replaced another record.
* It contains every distinct query stem matched by the original record.
  At least one stem must match. The native index checks visible postings
  in the same branch and revision.
* Its score exceeds the original score multiplied by
  `sqrt(allocated_bytes / original_bytes)`.

The first eligible candidate in rank order takes the slot. Redistributing
only the freed bytes preserves records that fit by a single byte. With
50 or more requested results there are no extra candidates. A longer
allocation can move the window of a record still subject to clipping.
Equal terms can refer to different events. The option is off by default.
It does not change normal search, receipt rules or the journal format.

## Same question, same limits

Each cell gives the original count followed by the optional policy.
Every row includes all 470 answerable questions. The primary comparison
remains three excerpts within 960 UTF-8 bytes. Read each row horizontally
to isolate the algorithm. Comparing rows changes the request.

| History | k | Bytes | All turn IDs | All turns in full | Literal | Strict | All session IDs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| S | 3 | 960 | 208 → 213 | 76 → 85 | 146 → 149 | 124 → 126 | 300 → 303 |
| S | 5 | 960 | 265 → 265 | 9 → 10 | 146 → 146 | 123 → 124 | 349 → 349 |
| S | 5 | 4,096 | 265 → 271 | 235 → 242 | 188 → 188 | 137 → 140 | 349 → 348 |
| S | 10 | 4,096 | 324 → 329 | 239 → 245 | 192 → 194 | 146 → 150 | 407 → 406 |
| M | 3 | 960 | 169 → 172 | 57 → 64 | 130 → 130 | 106 → 106 | 251 → 250 |
| M | 5 | 960 | 212 → 213 | 6 → 9 | 131 → 133 | 108 → 110 | 289 → 290 |
| M | 5 | 4,096 | 212 → 214 | 180 → 183 | 169 → 167 | 121 → 124 | 289 → 288 |
| M | 10 | 4,096 | 268 → 286 | 191 → 216 | 170 → 178 | 132 → 139 | 338 → 346 |

At three excerpts on S the option gained five questions with all turn IDs
and lost none. It gained nine with all turns in full and lost none.
The literal measure gained three and lost none. Average excerpt text rose
from 808 to 818 bytes. On M it gained three complete sets of IDs, seven
sets of complete turns and no literal hits, with no losses on those three
measures. These are small changes on exposed data. For 30 answerable
questions more than three turns are annotated. On S the annotated turns
and labeled sessions disagree about the exact set of sessions on 32
questions, so the two checks are scored independently.

| S control at 3 / 960 | All turn IDs | All turns in full | Literal | Strict |
| --- | ---: | ---: | ---: | ---: |
| BM25 with the same window selector | 206 | 85 | 148 | 125 |
| Expanded rank, current windows | 208 | 76 | 146 | 124 |
| Fill unused space around current windows | 208 | 76 | 147 | 124 |
| Distinct sessions first | 161 | 55 | 130 | 104 |
| Discount repeated sessions | 192 | 63 | 143 | 115 |
| Unrestricted size discount | 255 | 130 | 151 | 133 |
| Both discounts | 248 | 120 | 152 | 129 |
| Keep matched terms and complete records | 213 | 85 | 149 | 126 |

The distinct-session control finds **379** sets of session IDs while
losing 47 sets of turn IDs. Optimizing that session number would reward
a worse result for an agent looking for the source statements.

## Transfer and regressions

The first two result columns below use the same settings as the final
option. Changes in parentheses are paired gains and losses of the final
option against the original. Headers and segment boundaries are the same
for all methods. Missing support stays in the denominator.

| Task | k / bytes | Original | Unrestricted discount | Final option |
| --- | --- | ---: | ---: | ---: |
| HotpotQA, all annotated sentences / 7,405 | 3 / 960 | 2,185 | 2,187 | 2,186 (+1 / −0) |
| LoCoMo, all annotated turns / 1,536 | 3 / 960 | 711 | 710 | 711 (+0 / −0) |
| LoCoMo, all annotated turns / 1,536 | 5 / 960 | 818 | 788 | 813 (+0 / −5) |
| LoCoMo, all annotated turns / 1,536 | 5 / 4,096 | 818 | 818 | 818 (+0 / −0) |
| LoCoMo, all annotated turns / 1,536 | 10 / 4,096 | 896 | 896 | 896 (+0 / −0) |
| QMSum, all relevant intervals / 244 | 3 / 960 | 149 | 146 | 149 (+0 / −0) |
| QMSum, all relevant intervals / 244 | 5 / 4,096 | 175 | 173 | 175 (+0 / −0) |
| FiQA, any relevant post / 648 | 3 / 960 | 231 | 181 | 229 (+3 / −5) |
| FiQA, any relevant post / 648 | 5 / 4,096 | 273 | 250 | 273 (+8 / −8) |
| SQuAD, exact evidence span / 10,570 | 3 / 960 | 8,957 | 8,943 | 8,968 (+16 / −5) |
| SWE-bench Verified, any patched path / 500 | 5 / 4,096 | 313 | 205 | 313 (+0 / −0) |
| SWE-bench Verified, all patched paths / 500 | 5 / 4,096 | 277 | 178 | 277 (+0 / −0) |

The final option reproduced the original ordered file lists on all
500 issues. The unrestricted rule gained 23 and lost 131 on the any-path
measure. This replay checks file location only. On SQuAD, filling spare
space did better still at 9,107 spans, gaining 150 with no losses.
It introduced sentence fragments and gained just one literal hit on S.
We kept the existing sentence behavior. The SQuAD ranking comparison
was supplementary to the planned clipping check.

HotpotQA distractor uses one article title and sentence per record in
each question's context. One question has a missing supporting sentence.
LoCoMo uses the existing dialogue builder and evidence parser for
categories 1–4 with evidence. Eight questions have unresolved IDs.
[QMSum](https://github.com/Yale-LILY/QMSum) uses all 35 test meetings,
one speaker and utterance per record. Each of 244 specific queries needs
a hit in every annotated inclusive range. The 37 general queries have
no such target. [FiQA](https://huggingface.co/datasets/BeIR/fiqa)
uses all 57,638 posts, with 38 empty posts represented by whitespace,
and all positive test judgments. At 3 / 960, all relevant posts fell from
69 to 67 questions. At 5 / 4,096 that count stayed at 88. SQuAD uses
article-local retrieval and annotated byte offsets. The
[file replay](snapshots/protocol.md) uses each issue's historical checkout.

S, LoCoMo, SQuAD and the coding issues were already exposed. HotpotQA
was fresh for the first trial, QMSum for its follow-up, and FiQA for
the last trial. No dataset switch, role weighting, gold ID, query template
or answer string enters the ranking rule. There is no general win across
domains. The default stays unchanged.

## Verify the comparison

The [saved results](results/coverage/) contain question IDs, record
ordinals, byte offsets, lengths, coverage flags and timings. They omit
source text. `current` is the original ranker. `complete` is the optional
policy. The default label has no suffix and always means 3 / 960 in the
report. Other settings append the count and budget. Compare each with
the `current` row with the same suffix. The two code files use the
[snapshot replay format](snapshots/journal.py).

From the repository root, standard Python 3.12 can summarize a saved run.

```sh
python bench/coverage_study.py report bench/results/coverage/lme.jsonl.gz
```

To rerun the entire comparison, start in a fresh Python 3.12 environment
with a C++20 compiler on Linux. The larger history file is about 2.7 GB.
The script checks input hashes. The C++ helper lets rejected policies
reuse the same selector without adding them to the engine. Each history
has a fresh journal with ordinal keys. All methods see the same text
after checkpoint and reopen. LongMemEval records contain the date,
role and original turn. Session ordinals feed the two diversity controls
only. Raw session IDs and evidence annotations stay outside retrieval.

```sh
set -eu
work=$(mktemp -d)
python -m pip install pybind11==3.1.0 pyarrow==26.0.1 ijson==3.4.0.post0
TERESIS_BUILD_MMAP=1 python -m pip install .
c++ -std=c++20 -O3 -fPIC -shared $(python -m pybind11 --includes) \
  bench/coverage_focus.cpp native/engine.cpp -o "$work/_coverage_focus.so"
export PYTHONPATH="$work"
base=https://huggingface.co/datasets
lme="$base/xiaowu0162/longmemeval-cleaned/resolve/98d7416c24c778c2fee6e6f3006e7a073259d48f"
curl -fLsS "$lme/longmemeval_s_cleaned.json" -o "$work/lme"
curl -fLsS "$lme/longmemeval_m_cleaned.json" -o "$work/lme-m"
curl -fLsS "$base/hotpotqa/hotpot_qa/resolve/1908d6afbbead072334abe2965f91bd2709910ab/distractor/validation-00000-of-00001.parquet" -o "$work/hotpot"
curl -fLsS https://raw.githubusercontent.com/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/data/locomo10.json -o "$work/locomo"
curl -fLsS https://rajpurkar.github.io/SQuAD-explorer/dataset/dev-v1.1.json -o "$work/squad"
curl -fLsS https://codeload.github.com/Yale-LILY/QMSum/zip/83d7768c1f2b4dfeb091385d3dc7e239b8e5bb7e -o "$work/meetings"
curl -fLsS https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/fiqa.zip -o "$work/fiqa"
for name in lme lme-m locomo hotpot squad meetings fiqa; do
  python bench/coverage_study.py "$name" "$work/$name" > "$work/$name.jsonl"
  python bench/coverage_study.py report "$work/$name.jsonl"
done
```

The file replay additionally downloads public Git objects for twelve
repositories. It never runs the code being searched.

```sh
python bench/snapshots/prepare.py "$work"
for mode in current cost complete; do
  python bench/snapshots/journal.py "$work" "$work" "$work/code-$mode.jsonl" --passages "$mode"
done
cmp "$work/code-current.jsonl" "$work/code-complete.jsonl"
```

Timings measure the native call and Python result conversion in alternating
order. They exclude loading, indexing, grading and alternative controls.
The 3 / 960 S run measured 3.63 / 6.76 ms at p50 / p95 for the current
setting and 3.70 / 7.02 ms for the option. Linux x86-64, Intel Core
i5-8259U, four cores and eight threads, 32 GiB RAM, tmpfs journals,
GCC 16, CPython 3.12. Other tests shared the machine. Treat these as
latency observations only.
