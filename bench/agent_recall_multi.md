Result: PASS next-line promotion (the line right after a top-3 result moves to place 5, if it is already in the top 20)

# Multi-part recall in AgentStore.recall

Can a change that needs no language model put every memory a question needs in the top 5? One small one
helps: on the tuning half of LoCoMo, with the reader, all-needed-in-top-5 goes from 62.11% to 64.21%
(a net 16 questions of 760). `any5` does not fall. It does nothing for LongMemEval or SciFact.
`Store::recall` in `native/agent/store.cpp` now does this.

## The C++ result

The built C++, measured with a private copy of the lab's `native.py` (any5 / all5 / all10 / ndcg10, percent).
Both rows of each pair use the engine that finds thread neighbors by key number. "Before" is that engine
without the rule.

| arm | locdev (760) | lme (100) | scifact (300) |
|---|---|---|---|
| `new+reader` before | 76.05 / 62.11 / 69.21 / 59.51 | 98.00 / 88.00 / 91.00 / 92.54 | 79.00 / 74.67 / 82.67 / 70.92 |
| `new+reader` with the rule | 77.63 / 64.21 / 69.87 / 59.78 | 98.00 / 88.00 / 90.00 / 92.33 | 79.00 / 74.67 / 82.67 / 70.92 |
| `new` before | 73.03 / 60.53 / 68.16 / 58.21 | 97.00 / 85.00 / 87.00 / 90.15 | 81.67 / 78.00 / 82.33 / 71.32 |
| `new` with the rule | 75.00 / 62.37 / 69.21 / 58.70 | 97.00 / 85.00 / 87.00 / 90.15 | 81.67 / 78.00 / 82.33 / 71.32 |
| `words+reader` before | 67.89 / 56.84 / 62.24 / 54.74 | 98.00 / 85.00 / 86.00 / 89.38 | 77.33 / 73.00 / 81.67 / 69.21 |
| `words+reader` with the rule | 69.74 / 57.89 / 62.50 / 54.86 | 97.00 / 85.00 / 86.00 / 89.05 | 77.33 / 73.00 / 81.67 / 69.21 |

It passes the bar: locdev all5 +2.10, any5 up, lme and SciFact all5 unchanged. The plain `search` arms gave
the same numbers in both builds.

**The reader on this page is TinyBERT-L2, now `--fast`, unless a row says otherwise.**

**The `lme` column on this page is lenient.** It collapses up to ten turns into sessions and then takes five
sessions. The next section counts five turns, which is what a caller gets.

## One conversation must not fill every place

On 150 LongMemEval questions that no tuning had seen, scored on five turns, `recall` without the reader
found every needed session for 72.0% and `search` for 80.7%. Neighbor support and the next-line rule had
filled the places with turns of one session. The lenient count above hid it.

Two changes, applied to the best 20 after the reader:

- **Spreading.** Pick results one at a time. Each pick lowers the lines within 16 numbers of it in the same
  thread by `0.2 × min(bytes, 1600) / 1600`, on a scale where the best 20 span 0 to 1. Long messages stand
  on their own and pay in full. Short lines need their neighbors and pay little.
- **Short next lines only.** The next line takes fifth place only when it has at most 600 bytes.

The limit of 16 numbers matters. SciFact keys look like `scifact/4983`, one thread by name but not a
conversation. Without the limit its all@10 fell from 82.33 to 80.67. With it, SciFact is unchanged.

| any@5 / all@5, five records | LongMemEval (100, tuning) | LoCoMo 0-4 (760, tuning) | LoCoMo 5-9 (776) |
|---|---|---|---|
| `recall` before | 96 / 69 | 75.00 / 62.37 | 72.29 / 58.25 |
| `recall` now | 96 / 83 | 73.82 / 61.32 | 71.65 / 57.47 |
| `recall` + reader before | 97 / 76 | 77.63 / 64.21 | 74.48 / 59.66 |
| `recall` + reader now | 98 / 84 | 76.71 / 63.68 | 73.84 / 59.28 |

So it costs about one point on short chat lines and gains 8 to 14 on long messages. The constants were
chosen on the two tuning columns, from a plateau and not at the best cell.

Then the engine was frozen and run once on the last 170 LongMemEval questions, which nothing had used.
Each question has its own store of about 50 sessions, one record per turn, and the BGE-small vectors.

| 170 unseen questions, five records | any@5 | all@5 |
|---|---:|---:|
| `search` | 97.6 | 78.8 |
| `recall` | 98.2 | 82.9 |
| `recall` + `--fast` reader | 99.4 | 86.5 |
| `recall` + default reader (MiniLM-L6) | 98.8 | 88.2 |

`search` was asked for 20 records here and judged on its first five, like the others.

### An answer next to its question

The spreading rule had a fault. A line paid again for every result near it, so finding a question, and a
line or two around it, pushed the answer out. In assistant chats and agent sessions the answer is
usually the next message. The total a line can lose is now at most 0.3, the weight of neighbor support.

An answer to find within eight records, with the default reader (`any@8`, %):

| Questions | BM25 | before | now |
|---|---:|---:|---:|
| ShareGPT, long assistant answers (100) | 94.0 | 79.0 | 95.0 |
| Funes, coding-agent sessions (240) | 46.7 | 51.2 | 51.7 |
| Pi, coding-agent sessions (100) | – | 57.0 | 57.0 |
| REALTALK, short chat messages (664) | 55.4 | 73.9 | 74.1 |
| Coding sessions in Portuguese (36) | 77.8 | 75.0 | 75.0 |
| Coding sessions in Chinese (100) | 67.0 | 27.0 | 27.0 |

Only the ShareGPT gain is larger than chance (+16, 95% range 10 to 24). The rest did not move. On 320
LongMemEval questions, the case the spreading rule was made for, every needed session in the top five
stays at 89.7% with the reader and goes from 84.7% to 84.4% without it. On a separate 100 it goes from 86
to 85 with the reader.

Read these with care:

- ShareGPT showed the fault, so it is not an unseen test. The two unseen sets, Portuguese and Chinese,
  neither gained nor lost.
- We had set out to ship only a gain beyond chance on two agent sets. This has one. It is here as a fix
  for a fault, not as a general gain in accuracy.
- A limit of 0.2 scored about the same but let one thread fill every place in an existing test. The
  test passes at 0.3 and above.
- Recall in Chinese is poor, far behind BM25. The built-in models are English.

The sets are ShareGPT, Funes, Pi and swe-chat from `huggingface/recall-eval` at `d2ae06c`, and REALTALK,
with the 664 of 728 questions whose evidence could be matched to messages.

## The rule, exactly

This is the next-line rule as first added, before the 600-byte limit.

No tokenisation, stemming, word weights, extra search, encoding or reader call. Three constants:
anchors = 3, window = 20, place = 5 (index 4).

1. Rank as `Store::recall` does today, including the reader's blend and its stable sort, but keep at least
   the best 20 candidates: `max(k, 20)` with or without a reader (today, without a reader, it keeps `k`).
   The reader still reads the best 20 and nothing else changes about scores.
2. The *next line* of a record is what `Impl::beside(source, at, view, id, 1, …)` returns on the after
   side: the live record with the same thread and the next number. A thread is a run of keys that differ
   only in a final number after `:`, `/` or `#`. Up to seven missing numbers are skipped. The order the
   records were stored in does not matter. Other keys have no next line. It is found by key, without a
   scan, under the same lock and snapshot as the search, so erased records never appear and edits read as
   they stand in that snapshot.
3. For the records at index 0, 1, 2 of the final ranking, in that order: take the next line. If it sits
   at an index from 4 to 19 in the same ranking, move it to index 4, shift the records in between down
   one, and stop. Otherwise try the next anchor. At most one record moves.
4. Give the moved record the score of the record it pushed from index 4, so scores stay non-increasing.
5. Cut to `k`.

- Tie-breaks: none of its own. The anchors are taken in ranked order; equal scores keep today's order.
- No reader: the same steps on the word-and-meaning ranking. No vectors: the same on the word ranking.
- `k` of 4 or less: output is unchanged. `k` from 5 to 19: rank 20, apply, cut. `k` of 20 or more: only
  places 5 to 20 can change. Fewer than 5 candidates: nothing happens. `k = 0` stays empty.
- `AgentStore.recall` with neither an embedder nor a reader calls `search`, so the rule does not reach it.
  `Store::search` is not touched.

## Numbers

These are prototype numbers from before the neighbor lookup changed: the next line was then the next
record in storage order. The C++ result above is the current one. Each cell is any5 / all5 / all10 / ndcg10, in percent, with the reader (`new+reader`).
LongMemEval (`lme`, 100 questions) is scored per session.

| variant | locdev | lme | scifact | no reader all5 (locdev / lme / scifact) | passes |
|---|---|---|---|---|---|
| baseline | 76.05 / 62.11 / 69.21 / 59.51 | 98.00 / 88.00 / 91.00 / 92.54 | 79.67 / 75.33 / 82.67 / 71.14 | 60.53 / 85.00 / 78.00 | — |
| (a) cover uncovered question words, best | 76.05 / 62.11 / 69.21 / 59.53 | 98.00 / 88.00 / 91.00 / 92.66 | 79.33 / 75.33 / 82.67 / 71.21 | 60.39 / 85.00 / 78.00 | no |
| (a) cover uncovered names, best | 76.05 / 62.11 / 69.21 / 59.52 | 98.00 / 88.00 / 91.00 / 92.54 | 79.67 / 75.33 / 82.67 / 71.14 | 60.53 / 85.00 / 78.00 | no |
| (b) split the question, word search per part, best | 75.79 / 61.97 / 69.21 / 59.50 | 98.00 / 87.00 / 90.00 / 92.37 | 79.67 / 75.33 / 82.67 / 71.17 | 60.00 / 86.00 / 77.33 | no |
| (c) second search seeded by rare words, best | 74.47 / 60.79 / 68.95 / 59.29 | 98.00 / 88.00 / 90.00 / 92.25 | 79.33 / 75.33 / 82.33 / 71.01 | 59.47 / 85.00 / 75.33 | no |
| (d) diversity, mildest | 75.39 / 61.58 / 68.68 / 59.24 | 98.00 / 88.00 / 91.00 / 92.71 | 79.67 / 75.33 / 82.67 / 71.14 | 59.74 / 85.00 / 78.00 | no |
| **(e) next line of a top-3 hit, if in top 20 → slot 5 (chosen)** | 77.63 / 64.21 / 69.87 / 59.78 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.37 / 85.00 / 77.67 | yes |
| (e) next line, not required to be ranked | 76.71 / 63.55 / 70.26 / 59.90 | 98.00 / 88.00 / 89.00 / 92.11 | 77.33 / 72.67 / 81.00 / 70.58 | 61.84 / 85.00 / 74.33 | no |
| (extra) boost a thread with two good hits | 76.58 / 63.42 / 70.79 / 60.30 | 98.00 / 89.00 / 89.00 / 92.24 | 79.67 / 75.33 / 82.67 / 71.14 | 61.84 / 85.00 / 78.00 | no |
| (extra) thread boost, then next line | 77.24 / 64.61 / 71.05 / 60.43 | 98.00 / 89.00 / 89.00 / 92.24 | 79.67 / 75.33 / 82.67 / 71.14 | 63.29 / 85.00 / 77.67 | yes |

The chosen rule in the other arms (baseline → rule, any5 / all5 / all10 / ndcg10), from the same prototype:

| arm | locdev | lme | scifact |
|---|---|---|---|
| no reader | 73.03 / 60.53 / 68.16 / 58.21 → 75.00 / 62.37 / 69.21 / 58.70 | 97.00 / 85.00 / 87.00 / 90.15 → 97.00 / 85.00 / 87.00 / 90.15 | 81.67 / 78.00 / 82.33 / 71.28 → 81.33 / 77.67 / 82.33 / 71.27 |
| words + reader | 67.89 / 56.84 / 62.24 / 54.74 → 69.74 / 57.89 / 62.50 / 54.86 | 98.00 / 85.00 / 86.00 / 89.38 → 97.00 / 85.00 / 86.00 / 89.05 | 77.33 / 73.00 / 82.00 / 69.30 → unchanged |

Nearby constants still pass: anchors 2, 4 or 5; window 10, 15, 25, 30 or 50; and with anchors 3, place 4 or
3 instead of 5 (all5 gain 1.57 to 2.10 points). With anchors 2 the margin is thinner: a window of 10 or 25,
or anchors 1, gains 1.05 to 1.44 and misses the bar. Anchors 4 with place 4 also misses (1.44).

## Why this rule and not the bigger number

A thread boost followed by the same promotion gains more on locdev (all5 +2.50). It has a fourth constant,
needs score normalisation, and stops passing when the boost grows from 0.2 to 0.25 (the no-reader `lme`
arm drops 2 points). The plain promotion has fewer moving parts and leaves `lme` and SciFact all5 alone.

## Where the missing memories are (baseline, locdev)

- `new+reader`: 288 of 760 questions miss something in the top 5. 11 of those need more than five memories.
  All needed memories are already in the top 10 for 54 and in the top 20 for 103. Of the 476 missing memories,
  86 sit at places 6 to 10, 169 at 6 to 20, and 276 are in the top 50.
- `new`: 300 of 760 questions miss something in the top 5. 11 of those need more than five memories.
  All needed memories are already in the top 10 for 58 and in the top 20 for 115. Of the 499 missing memories,
  100 sit at places 6 to 10, 192 at 6 to 20, and 299 are in the top 50.
- Questions needing two or more memories: 192; only 28 get them all in the top 5 with the reader.
  The 62% overall figure is mostly single-memory questions.

So most of what is missing is not just below the cut, and re-ordering alone cannot fix it.

## Limits

- 126 variants were run, in four rounds, each round chosen after seeing the last. locdev is the tuning
  half, so its gain is likely optimistic. The held-out half was not read or run while choosing. It was
  run once afterwards: with the reader, any5 74.10 → 74.48 and all5 58.63 → 59.66, about half the tuning
  gain. The first number of each pair predates the current neighbor lookup.
- The gain is on chat-like threads. In SciFact every key is `scifact/` plus a number, so the whole set is
  one thread; requiring the next line to be already ranked keeps that harmless.
- Slightly worse in places: `lme` all10 91 → 90 with the reader, and `lme` words+reader any5 98 → 97.
- The nearby constants and the variant tables were not re-run on the current neighbor lookup.
- Speed was not properly compared. The rule adds no search or model call. It looks up the next line for up
  to 20 results by key and, without a reader, copies up to 20 records where it used to copy `k`. On a busy
  machine the median locdev `new` query was 0.82 ms before and 1.20 ms with the rule, while plain `search`,
  which did not change, also went from 0.69 to 0.98 ms.
- `recall(k=10)` equalled `recall(k=50)[:10]` for all 2320 question and arm pairs, so re-ordering `recall(k=50)`
  is a faithful prototype.

## Reproduce

```sh
OPENBLAS_NUM_THREADS=1 python bench/agent_recall_multi.py SETS MODELS locdev   # also lme, scifact
```

This scores the engine you built. For the baseline, build the commit before the rule.

## What was tried

(a) keep the first result, then trade score against rarity-weighted question words (or capitalised names) not
yet covered. (b) split on and/or/after/before/while/when/since/because/but/commas, word search per part,
reserved places. (c) a word search seeded with rare words from the top results that are not in the question.
(d) penalise the same thread, or lines within 1 or 2 of a picked one. (e) promote the line after and/or before
a top hit; (h) the same, only if that line is already ranked. (f) boost lines whose thread has another good
hit; (g) the same, limited to nearby lines or the first lines per thread. (i) f then h. On locdev, coverage, splitting,
the second search and diversity gained nothing or lost. Promoting the line *before* a hit lost.

`lam` is the weight of the added term, `N` how many candidates were considered, `tops` the anchors, `keep`
how many leading results stay fixed.

## All variants

| variant | locdev | lme | scifact | no reader all5 (locdev / lme / scifact) | passes |
|---|---|---|---|---|---|
| baseline | 76.05 / 62.11 / 69.21 / 59.51 | 98.00 / 88.00 / 91.00 / 92.54 | 79.67 / 75.33 / 82.67 / 71.14 | 60.53 / 85.00 / 78.00 | — |
| a cover lam=0.1 N=20 | 76.05 / 62.11 / 69.21 / 59.53 | 98.00 / 88.00 / 91.00 / 92.66 | 79.33 / 75.33 / 82.67 / 71.21 | 60.39 / 85.00 / 78.00 | no |
| a cover lam=0.1 N=50 | 76.05 / 62.11 / 69.21 / 59.52 | 98.00 / 88.00 / 91.00 / 92.66 | 79.33 / 75.33 / 82.67 / 71.16 | 60.39 / 85.00 / 78.00 | no |
| a cover lam=0.2 N=20 | 76.05 / 61.97 / 69.21 / 59.55 | 98.00 / 88.00 / 91.00 / 92.66 | 79.33 / 75.33 / 82.67 / 71.18 | 60.26 / 85.00 / 78.00 | no |
| a cover lam=0.2 N=50 | 75.92 / 61.84 / 69.21 / 59.53 | 98.00 / 88.00 / 91.00 / 92.66 | 79.33 / 75.33 / 82.67 / 71.23 | 60.26 / 85.00 / 78.00 | no |
| a cover lam=0.3 N=20 | 75.92 / 61.84 / 69.21 / 59.56 | 98.00 / 88.00 / 91.00 / 92.66 | 79.33 / 75.33 / 82.67 / 71.23 | 60.26 / 85.00 / 78.00 | no |
| a cover lam=0.3 N=50 | 75.92 / 61.84 / 69.21 / 59.59 | 98.00 / 88.00 / 91.00 / 92.66 | 79.67 / 75.67 / 82.67 / 71.26 | 60.39 / 85.00 / 78.00 | no |
| a cover lam=0.5 N=20 | 75.92 / 61.84 / 69.21 / 59.53 | 98.00 / 88.00 / 91.00 / 92.64 | 79.67 / 75.67 / 82.67 / 71.35 | 59.87 / 85.00 / 77.67 | no |
| a cover lam=0.5 N=50 | 75.66 / 61.71 / 69.21 / 59.46 | 98.00 / 88.00 / 91.00 / 92.56 | 79.33 / 75.33 / 82.33 / 71.38 | 59.87 / 85.00 / 77.33 | no |
| a cover lam=0.8 N=20 | 75.39 / 61.45 / 69.21 / 59.33 | 98.00 / 88.00 / 91.00 / 92.49 | 79.33 / 75.33 / 82.33 / 71.23 | 59.87 / 85.00 / 77.33 | no |
| a cover lam=0.8 N=50 | 75.39 / 61.45 / 69.21 / 59.34 | 98.00 / 88.00 / 91.00 / 92.49 | 79.33 / 75.33 / 82.33 / 71.28 | 59.74 / 85.00 / 77.33 | no |
| a cover lam=1.2 N=20 | 75.26 / 61.32 / 69.21 / 59.19 | 98.00 / 88.00 / 91.00 / 92.41 | 79.33 / 75.33 / 82.33 / 71.27 | 59.87 / 85.00 / 77.00 | no |
| a cover lam=1.2 N=50 | 75.13 / 61.32 / 69.21 / 59.10 | 98.00 / 88.00 / 91.00 / 92.36 | 79.33 / 75.00 / 82.33 / 71.15 | 59.74 / 85.00 / 77.00 | no |
| a cover names lam=0.2 N=20 | 76.05 / 62.11 / 69.21 / 59.52 | 98.00 / 88.00 / 91.00 / 92.54 | 79.67 / 75.33 / 82.67 / 71.14 | 60.53 / 85.00 / 78.00 | no |
| a cover names lam=0.5 N=20 | 76.05 / 62.11 / 69.21 / 59.51 | 98.00 / 88.00 / 91.00 / 92.47 | 79.67 / 75.33 / 82.67 / 71.14 | 60.53 / 86.00 / 78.00 | no |
| a cover names lam=1.0 N=20 | 76.05 / 62.11 / 69.21 / 59.51 | 98.00 / 88.00 / 91.00 / 92.56 | 79.67 / 75.33 / 82.67 / 71.14 | 60.53 / 86.00 / 78.00 | no |
| b split keep=2 per=1 names=0 | 75.00 / 61.58 / 69.21 / 59.25 | 98.00 / 87.00 / 91.00 / 92.33 | 78.67 / 74.67 / 82.33 / 70.94 | 59.74 / 86.00 / 76.67 | no |
| b split keep=2 per=1 names=1 | 75.13 / 61.71 / 69.21 / 59.30 | 98.00 / 87.00 / 90.00 / 92.11 | 78.67 / 74.67 / 82.33 / 71.03 | 60.00 / 86.00 / 77.00 | no |
| b split keep=3 per=1 names=0 | 75.13 / 61.32 / 69.21 / 59.43 | 98.00 / 87.00 / 90.00 / 92.21 | 79.33 / 75.33 / 82.33 / 71.01 | 59.08 / 86.00 / 77.33 | no |
| b split keep=3 per=1 names=1 | 75.26 / 61.58 / 69.21 / 59.45 | 98.00 / 87.00 / 90.00 / 92.21 | 79.00 / 75.00 / 82.00 / 70.93 | 59.61 / 86.00 / 77.33 | no |
| b split keep=4 per=1 names=0 | 75.66 / 61.84 / 69.21 / 59.49 | 98.00 / 87.00 / 91.00 / 92.50 | 79.67 / 75.33 / 81.67 / 70.93 | 59.87 / 85.00 / 77.33 | no |
| b split keep=4 per=1 names=1 | 75.79 / 61.97 / 69.21 / 59.50 | 98.00 / 87.00 / 90.00 / 92.37 | 79.67 / 75.33 / 82.67 / 71.17 | 60.00 / 86.00 / 77.33 | no |
| b split keep=3 per=2 names=1 | 75.13 / 61.58 / 69.21 / 59.44 | 98.00 / 87.00 / 90.00 / 92.33 | 78.67 / 74.67 / 81.67 / 70.82 | 59.34 / 86.00 / 77.33 | no |
| c second top=1 terms=5 keep=4 add=1 | 72.63 / 60.00 / 69.08 / 59.22 | 98.00 / 87.00 / 90.00 / 92.44 | 78.67 / 74.33 / 82.67 / 71.21 | 57.50 / 86.00 / 75.33 | no |
| c second top=1 terms=5 keep=3 add=2 | 69.87 / 58.42 / 69.47 / 58.91 | 97.00 / 86.00 / 90.00 / 92.03 | 76.00 / 72.00 / 82.33 / 70.89 | 55.39 / 85.00 / 74.00 | no |
| c second top=3 terms=5 keep=4 add=1 | 72.63 / 59.87 / 68.95 / 59.19 | 98.00 / 88.00 / 90.00 / 92.17 | 79.00 / 75.00 / 83.00 / 71.25 | 58.03 / 84.00 / 75.00 | no |
| c second top=3 terms=5 keep=3 add=2 | 69.21 / 57.37 / 68.82 / 58.78 | 98.00 / 85.00 / 88.00 / 91.77 | 76.33 / 72.33 / 81.67 / 70.63 | 55.00 / 85.00 / 73.00 | no |
| c second top=5 terms=5 keep=4 add=1 | 74.47 / 60.79 / 68.95 / 59.29 | 98.00 / 88.00 / 90.00 / 92.25 | 79.33 / 75.33 / 82.33 / 71.01 | 59.47 / 85.00 / 75.33 | no |
| c second top=5 terms=5 keep=3 add=2 | 73.68 / 60.53 / 69.08 / 59.25 | 98.00 / 86.00 / 90.00 / 92.18 | 77.67 / 74.00 / 81.67 / 70.69 | 58.68 / 85.00 / 74.33 | no |
| c second top=3 terms=3 keep=4 add=1 | 72.76 / 60.00 / 69.21 / 59.26 | 98.00 / 88.00 / 91.00 / 92.36 | 78.33 / 74.33 / 82.00 / 70.94 | 58.03 / 84.00 / 74.33 | no |
| c second top=3 terms=8 keep=4 add=1 | 73.16 / 60.26 / 68.82 / 59.20 | 98.00 / 88.00 / 90.00 / 92.46 | 78.00 / 74.00 / 82.33 / 71.07 | 58.03 / 86.00 / 75.33 | no |
| c second top=3 terms=5 +qnames keep=4 add=1 | 72.63 / 60.00 / 69.34 / 59.29 | 98.00 / 88.00 / 90.00 / 92.25 | 79.33 / 76.33 / 83.33 / 71.35 | 58.03 / 85.00 / 76.33 | no |
| c second top=3 terms=5 +qnames keep=3 add=2 | 69.21 / 57.50 / 69.21 / 58.87 | 98.00 / 85.00 / 88.00 / 91.85 | 77.67 / 74.33 / 82.67 / 71.00 | 55.00 / 86.00 / 74.33 | no |
| c second top=3 names-only +qnames keep=4 add=1 | 72.50 / 59.34 / 68.68 / 59.13 | 98.00 / 88.00 / 90.00 / 92.25 | 79.33 / 76.33 / 83.33 / 71.35 | 57.11 / 85.00 / 76.67 | no |
| d thread lam=0.05 N=20 | 74.47 / 61.32 / 67.50 / 58.65 | 98.00 / 88.00 / 92.00 / 93.13 | 79.67 / 75.33 / 82.67 / 71.14 | 58.95 / 85.00 / 78.00 | no |
| d apart w=1 lam=0.05 N=20 | 75.39 / 61.58 / 68.68 / 59.24 | 98.00 / 88.00 / 91.00 / 92.71 | 79.67 / 75.33 / 82.67 / 71.14 | 59.74 / 85.00 / 78.00 | no |
| d apart w=2 lam=0.05 N=20 | 75.13 / 61.45 / 67.76 / 58.80 | 98.00 / 88.00 / 91.00 / 92.86 | 79.67 / 75.33 / 82.67 / 71.14 | 59.34 / 85.00 / 78.00 | no |
| d thread lam=0.1 N=20 | 72.37 / 58.82 / 65.66 / 57.60 | 98.00 / 89.00 / 93.00 / 93.40 | 79.67 / 75.33 / 82.67 / 71.14 | 56.45 / 85.00 / 78.00 | no |
| d apart w=1 lam=0.1 N=20 | 74.47 / 61.45 / 68.42 / 58.96 | 98.00 / 88.00 / 91.00 / 93.01 | 79.67 / 75.33 / 82.67 / 71.15 | 59.47 / 85.00 / 78.00 | no |
| d apart w=2 lam=0.1 N=20 | 72.89 / 59.61 / 66.71 / 58.02 | 98.00 / 89.00 / 93.00 / 93.26 | 79.67 / 75.33 / 82.67 / 71.15 | 56.97 / 85.00 / 78.00 | no |
| d thread lam=0.2 N=20 | 68.95 / 55.92 / 61.84 / 55.75 | 98.00 / 89.00 / 93.00 / 93.53 | 79.67 / 75.33 / 82.67 / 71.14 | 54.61 / 86.00 / 78.00 | no |
| d apart w=1 lam=0.2 N=20 | 73.42 / 60.26 / 66.97 / 58.16 | 98.00 / 89.00 / 92.00 / 93.14 | 79.67 / 75.33 / 82.67 / 71.15 | 58.03 / 85.00 / 78.00 | no |
| d apart w=2 lam=0.2 N=20 | 70.66 / 57.50 / 62.11 / 56.15 | 98.00 / 89.00 / 93.00 / 93.26 | 79.67 / 75.33 / 82.67 / 71.15 | 55.39 / 86.00 / 78.00 | no |
| d thread lam=0.4 N=20 | 63.68 / 51.05 / 57.24 / 53.33 | 98.00 / 89.00 / 93.00 / 93.53 | 79.67 / 75.33 / 82.67 / 71.14 | 51.18 / 86.00 / 78.00 | no |
| d apart w=1 lam=0.4 N=20 | 70.26 / 57.89 / 63.82 / 56.80 | 98.00 / 89.00 / 92.00 / 93.41 | 79.67 / 75.33 / 82.67 / 71.15 | 56.05 / 86.00 / 78.00 | no |
| d apart w=2 lam=0.4 N=20 | 65.92 / 53.29 / 58.03 / 54.05 | 98.00 / 89.00 / 93.00 / 93.53 | 79.67 / 75.33 / 82.67 / 71.15 | 52.24 / 86.00 / 78.00 | no |
| e next tops=1 keep=4 | 76.45 / 63.16 / 69.61 / 59.66 | 98.00 / 88.00 / 89.00 / 92.11 | 77.33 / 72.67 / 81.00 / 70.58 | 61.18 / 85.00 / 74.33 | no |
| e next tops=2 keep=4 | 76.71 / 63.55 / 70.26 / 59.90 | 98.00 / 88.00 / 89.00 / 92.11 | 77.33 / 72.67 / 81.00 / 70.58 | 61.84 / 85.00 / 74.33 | no |
| e next tops=2 keep=3 | 75.39 / 62.89 / 70.53 / 59.95 | 97.00 / 88.00 / 89.00 / 91.91 | 73.67 / 69.33 / 79.33 / 69.77 | 61.58 / 85.00 / 71.33 | no |
| e next tops=3 keep=3 | 75.00 / 62.63 / 70.53 / 59.95 | 97.00 / 88.00 / 89.00 / 91.91 | 73.67 / 69.33 / 79.33 / 69.77 | 61.84 / 84.00 / 71.33 | no |
| e prev tops=1 keep=4 | 74.08 / 61.18 / 68.95 / 59.32 | 98.00 / 88.00 / 89.00 / 92.11 | 77.33 / 72.67 / 81.00 / 70.57 | 58.95 / 85.00 / 74.33 | no |
| e prev tops=2 keep=4 | 73.42 / 60.39 / 68.95 / 59.28 | 98.00 / 88.00 / 89.00 / 92.11 | 77.33 / 72.67 / 81.00 / 70.57 | 58.29 / 85.00 / 74.33 | no |
| e prev tops=2 keep=3 | 72.50 / 60.00 / 69.08 / 59.07 | 98.00 / 88.00 / 89.00 / 92.11 | 73.67 / 69.33 / 79.00 / 69.68 | 56.84 / 85.00 / 71.33 | no |
| e prev tops=3 keep=3 | 70.53 / 58.42 / 68.95 / 59.00 | 98.00 / 88.00 / 89.00 / 92.11 | 73.67 / 69.33 / 79.00 / 69.68 | 56.45 / 85.00 / 71.33 | no |
| e next-or-prev tops=1 keep=4 | 75.53 / 62.63 / 69.47 / 59.59 | 98.00 / 88.00 / 89.00 / 92.11 | 77.33 / 72.67 / 81.00 / 70.58 | 60.53 / 85.00 / 74.33 | no |
| e next-or-prev tops=2 keep=4 | 75.92 / 62.89 / 69.74 / 59.69 | 98.00 / 88.00 / 89.00 / 92.11 | 77.33 / 72.67 / 81.00 / 70.58 | 61.18 / 85.00 / 74.33 | no |
| e next-or-prev tops=2 keep=3 | 74.87 / 62.76 / 70.79 / 59.96 | 97.00 / 88.00 / 89.00 / 91.91 | 73.67 / 69.33 / 79.33 / 69.77 | 60.66 / 85.00 / 71.33 | no |
| e next-or-prev tops=3 keep=3 | 74.61 / 62.63 / 70.79 / 59.95 | 97.00 / 88.00 / 89.00 / 91.91 | 73.67 / 69.33 / 79.33 / 69.77 | 60.39 / 85.00 / 71.33 | no |
| f together lam=0.05 N=20 | 76.45 / 62.63 / 69.61 / 59.77 | 98.00 / 89.00 / 90.00 / 92.36 | 79.67 / 75.33 / 82.67 / 71.14 | 61.18 / 84.00 / 78.00 | no |
| f together lam=0.1 N=20 | 76.45 / 63.16 / 70.13 / 60.07 | 98.00 / 89.00 / 90.00 / 92.36 | 79.67 / 75.33 / 82.67 / 71.14 | 61.58 / 84.00 / 78.00 | no |
| f together lam=0.2 N=20 | 76.58 / 63.42 / 70.79 / 60.30 | 98.00 / 89.00 / 89.00 / 92.24 | 79.67 / 75.33 / 82.67 / 71.14 | 61.84 / 85.00 / 78.00 | no |
| f together lam=0.4 N=20 | 76.97 / 63.95 / 71.18 / 60.50 | 96.00 / 86.00 / 86.00 / 91.22 | 79.67 / 75.33 / 82.67 / 71.14 | 62.37 / 82.00 / 78.00 | no |
| f together lam=0.15 N=20 | 76.18 / 63.16 / 70.66 / 60.25 | 98.00 / 90.00 / 90.00 / 92.37 | 79.67 / 75.33 / 82.67 / 71.14 | 61.71 / 84.00 / 78.00 | no |
| f together lam=0.25 N=20 | 76.84 / 63.55 / 70.79 / 60.35 | 98.00 / 87.00 / 87.00 / 91.80 | 79.67 / 75.33 / 82.67 / 71.14 | 62.11 / 83.00 / 78.00 | no |
| f together lam=0.3 N=20 | 77.11 / 63.82 / 70.92 / 60.49 | 97.00 / 87.00 / 87.00 / 91.65 | 79.67 / 75.33 / 82.67 / 71.14 | 61.97 / 83.00 / 78.00 | no |
| f together lam=0.35 N=20 | 76.97 / 63.82 / 71.18 / 60.51 | 96.00 / 87.00 / 87.00 / 91.39 | 79.67 / 75.33 / 82.67 / 71.14 | 62.50 / 82.00 / 78.00 | no |
| f together lam=0.5 N=20 | 76.58 / 63.55 / 71.05 / 60.35 | 96.00 / 84.00 / 84.00 / 90.72 | 79.67 / 75.33 / 82.67 / 71.14 | 62.37 / 82.00 / 78.00 | no |
| f together lam=0.2 N=50 | 76.71 / 63.42 / 70.92 / 60.31 | 98.00 / 88.00 / 88.00 / 92.00 | 79.67 / 75.33 / 82.67 / 71.14 | 61.71 / 85.00 / 78.00 | no |
| f together lam=0.3 N=50 | 77.24 / 63.95 / 70.79 / 60.51 | 96.00 / 86.00 / 86.00 / 91.15 | 79.67 / 75.33 / 82.67 / 71.14 | 61.84 / 84.00 / 78.00 | no |
| f together lam=0.4 N=50 | 77.11 / 63.95 / 71.32 / 60.59 | 96.00 / 84.00 / 84.00 / 90.74 | 79.67 / 75.33 / 82.67 / 71.14 | 62.24 / 81.00 / 78.00 | no |
| g near w=2 lam=0.2 N=20 | 76.84 / 64.08 / 70.66 / 60.49 | 98.00 / 86.00 / 88.00 / 91.96 | 79.67 / 75.33 / 82.67 / 71.13 | 62.11 / 84.00 / 77.67 | no |
| g near w=4 lam=0.2 N=20 | 76.97 / 63.95 / 70.92 / 60.43 | 98.00 / 87.00 / 88.00 / 91.98 | 79.67 / 75.33 / 82.67 / 71.13 | 62.37 / 84.00 / 77.33 | yes |
| g near w=8 lam=0.2 N=20 | 76.32 / 63.55 / 70.79 / 60.35 | 98.00 / 89.00 / 89.00 / 92.24 | 79.67 / 75.33 / 83.00 / 71.16 | 62.11 / 85.00 / 77.33 | no |
| g first2-per-thread lam=0.2 N=20 | 75.39 / 61.71 / 69.21 / 59.56 | 98.00 / 90.00 / 90.00 / 92.37 | 79.67 / 75.33 / 82.67 / 71.14 | 59.34 / 86.00 / 78.00 | no |
| g first3-per-thread lam=0.2 N=20 | 75.79 / 62.50 / 70.00 / 59.92 | 98.00 / 90.00 / 90.00 / 92.37 | 79.67 / 75.33 / 82.67 / 71.14 | 60.66 / 86.00 / 78.00 | no |
| g near w=2 lam=0.3 N=20 | 77.24 / 64.47 / 71.18 / 60.68 | 97.00 / 85.00 / 87.00 / 91.48 | 79.67 / 75.33 / 82.67 / 71.12 | 63.03 / 83.00 / 77.67 | no |
| g near w=4 lam=0.3 N=20 | 77.24 / 64.21 / 70.66 / 60.53 | 97.00 / 86.00 / 87.00 / 91.49 | 79.67 / 75.33 / 82.67 / 71.11 | 62.76 / 82.00 / 77.33 | no |
| g near w=8 lam=0.3 N=20 | 76.97 / 64.08 / 70.79 / 60.48 | 97.00 / 87.00 / 87.00 / 91.65 | 79.67 / 75.33 / 82.67 / 71.06 | 62.37 / 83.00 / 77.67 | no |
| g first2-per-thread lam=0.3 N=20 | 74.61 / 60.92 / 69.21 / 59.52 | 98.00 / 90.00 / 90.00 / 92.42 | 79.67 / 75.33 / 82.67 / 71.14 | 58.68 / 86.00 / 78.00 | no |
| g first3-per-thread lam=0.3 N=20 | 75.66 / 62.37 / 70.00 / 60.02 | 98.00 / 90.00 / 90.00 / 92.42 | 79.67 / 75.33 / 82.67 / 71.14 | 60.53 / 86.00 / 78.00 | no |
| g near w=2 lam=0.4 N=20 | 77.50 / 64.87 / 71.32 / 60.79 | 96.00 / 84.00 / 86.00 / 91.04 | 79.67 / 75.33 / 82.67 / 71.11 | 63.95 / 82.00 / 77.67 | no |
| g near w=4 lam=0.4 N=20 | 77.50 / 64.47 / 71.18 / 60.70 | 96.00 / 85.00 / 85.00 / 90.91 | 79.67 / 75.33 / 82.67 / 71.10 | 63.16 / 80.00 / 77.33 | no |
| g near w=8 lam=0.4 N=20 | 76.97 / 64.21 / 71.05 / 60.51 | 96.00 / 86.00 / 86.00 / 91.22 | 79.67 / 75.67 / 82.67 / 71.07 | 62.50 / 82.00 / 77.33 | no |
| g first2-per-thread lam=0.4 N=20 | 74.21 / 61.05 / 68.95 / 59.36 | 98.00 / 90.00 / 90.00 / 92.42 | 79.67 / 75.33 / 82.67 / 71.14 | 58.42 / 86.00 / 78.00 | no |
| g first3-per-thread lam=0.4 N=20 | 75.39 / 62.24 / 69.87 / 59.93 | 97.00 / 90.00 / 90.00 / 92.22 | 79.67 / 75.33 / 82.67 / 71.14 | 60.66 / 86.00 / 78.00 | no |
| g near w=2 lam=0.6 N=20 | 77.37 / 64.74 / 71.84 / 60.83 | 96.00 / 83.00 / 84.00 / 90.72 | 79.00 / 74.67 / 82.67 / 71.01 | 63.68 / 79.00 / 77.33 | no |
| g near w=4 lam=0.6 N=20 | 77.11 / 64.34 / 71.18 / 60.60 | 96.00 / 82.00 / 82.00 / 90.25 | 78.67 / 74.67 / 82.33 / 70.88 | 63.29 / 78.00 / 77.00 | no |
| g near w=8 lam=0.6 N=20 | 76.45 / 63.95 / 70.79 / 60.30 | 96.00 / 82.00 / 82.00 / 90.32 | 78.33 / 74.67 / 82.33 / 70.74 | 62.76 / 80.00 / 77.00 | no |
| g first2-per-thread lam=0.6 N=20 | 73.16 / 60.00 / 68.82 / 59.00 | 98.00 / 90.00 / 90.00 / 92.44 | 79.67 / 75.33 / 82.67 / 71.14 | 58.03 / 86.00 / 78.00 | no |
| g first3-per-thread lam=0.6 N=20 | 74.47 / 61.32 / 69.47 / 59.62 | 98.00 / 87.00 / 87.00 / 91.76 | 79.67 / 75.33 / 82.67 / 71.14 | 60.53 / 83.00 / 78.00 | no |
| h next-if-ranked tops=1 keep=4 N=10 | 76.97 / 63.29 / 69.21 / 59.57 | 98.00 / 88.00 / 91.00 / 92.54 | 79.67 / 75.33 / 82.67 / 71.14 | 61.18 / 85.00 / 77.67 | no |
| h next-if-ranked tops=2 keep=4 N=10 | 77.37 / 63.42 / 69.21 / 59.60 | 98.00 / 88.00 / 91.00 / 92.54 | 79.67 / 75.33 / 82.67 / 71.14 | 61.97 / 85.00 / 77.67 | no |
| h next-if-ranked tops=2 keep=3 N=10 | 77.37 / 63.42 / 69.21 / 59.68 | 98.00 / 88.00 / 91.00 / 92.54 | 79.67 / 75.33 / 82.67 / 71.14 | 62.11 / 85.00 / 77.67 | no |
| h next-if-ranked tops=1 keep=4 N=20 | 76.84 / 63.42 / 69.34 / 59.59 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 61.58 / 85.00 / 77.67 | no |
| h next-if-ranked tops=2 keep=4 N=20 | 77.50 / 63.95 / 69.74 / 59.75 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 62.37 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=2 keep=3 N=20 | 77.37 / 63.82 / 69.74 / 59.83 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 62.50 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=1 keep=4 N=50 | 76.58 / 63.16 / 69.34 / 59.57 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 61.45 / 85.00 / 77.67 | no |
| h next-if-ranked tops=2 keep=4 N=50 | 76.84 / 63.68 / 69.87 / 59.76 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 62.11 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=2 keep=3 N=50 | 76.58 / 63.42 / 70.00 / 59.86 | 97.00 / 88.00 / 90.00 / 92.12 | 79.67 / 75.33 / 82.67 / 71.14 | 62.50 / 85.00 / 77.67 | no |
| i together lam=0.2 then next tops=2 keep=4 N=20 | 77.24 / 64.61 / 71.05 / 60.43 | 98.00 / 89.00 / 89.00 / 92.24 | 79.67 / 75.33 / 82.67 / 71.14 | 63.29 / 85.00 / 77.67 | yes |
| i together lam=0.2 then next tops=2 keep=4 N=50 | 76.97 / 64.47 / 71.18 / 60.45 | 98.00 / 89.00 / 89.00 / 92.24 | 79.67 / 75.33 / 82.67 / 71.14 | 62.89 / 85.00 / 77.67 | yes |
| i together lam=0.2 then next tops=1 keep=4 N=20 | 76.71 / 63.95 / 70.92 / 60.36 | 98.00 / 89.00 / 89.00 / 92.24 | 79.67 / 75.33 / 82.67 / 71.14 | 62.50 / 85.00 / 77.67 | yes |
| i together lam=0.3 then next tops=2 keep=4 N=20 | 77.63 / 64.87 / 71.18 / 60.58 | 96.00 / 87.00 / 87.00 / 91.39 | 79.67 / 75.33 / 82.67 / 71.14 | 63.42 / 83.00 / 77.67 | no |
| i together lam=0.3 then next tops=2 keep=4 N=50 | 77.37 / 64.74 / 71.32 / 60.58 | 96.00 / 87.00 / 87.00 / 91.39 | 79.67 / 75.33 / 82.67 / 71.14 | 63.29 / 83.00 / 77.67 | no |
| i together lam=0.3 then next tops=1 keep=4 N=20 | 77.37 / 64.47 / 71.05 / 60.54 | 97.00 / 87.00 / 87.00 / 91.65 | 79.67 / 75.33 / 82.67 / 71.14 | 62.37 / 83.00 / 77.67 | no |
| h next-if-ranked tops=2 keep=4 N=15 | 77.37 / 63.82 / 69.61 / 59.71 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 62.24 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=2 keep=4 N=25 | 76.97 / 63.55 / 69.87 / 59.76 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 62.24 / 85.00 / 77.67 | no |
| h next-if-ranked tops=2 keep=4 N=30 | 76.97 / 63.68 / 69.87 / 59.77 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 62.37 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=3 keep=4 N=20 | 77.63 / 64.21 / 69.87 / 59.78 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.37 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=3 keep=3 N=20 | 77.24 / 63.82 / 69.74 / 59.85 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.63 / 84.00 / 77.67 | yes |
| h next-if-ranked tops=3 keep=2 N=20 | 77.24 / 63.82 / 69.74 / 59.76 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.50 / 84.00 / 77.67 | yes |
| h next-if-ranked tops=2 keep=2 N=20 | 77.37 / 63.82 / 69.74 / 59.83 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 62.50 / 85.00 / 77.67 | yes |
| i together lam=0.1 then next tops=2 keep=4 N=20 | 77.37 / 64.47 / 70.39 / 60.24 | 98.00 / 89.00 / 90.00 / 92.36 | 79.67 / 75.33 / 82.67 / 71.14 | 63.42 / 84.00 / 77.67 | yes |
| i together lam=0.15 then next tops=2 keep=4 N=20 | 77.24 / 64.74 / 70.92 / 60.42 | 98.00 / 90.00 / 90.00 / 92.37 | 79.67 / 75.33 / 82.67 / 71.14 | 63.16 / 84.00 / 77.67 | yes |
| i together lam=0.25 then next tops=2 keep=4 N=20 | 77.50 / 64.74 / 71.05 / 60.46 | 98.00 / 87.00 / 87.00 / 91.80 | 79.67 / 75.33 / 82.67 / 71.14 | 63.55 / 83.00 / 77.67 | no |
| i together lam=0.2 then next tops=2 keep=3 N=20 | 77.11 / 64.47 / 71.05 / 60.46 | 98.00 / 88.00 / 88.00 / 92.00 | 79.67 / 75.33 / 82.67 / 71.14 | 63.42 / 85.00 / 77.67 | yes |
| i together lam=0.2 then next tops=3 keep=3 N=20 | 76.97 / 64.61 / 71.18 / 60.52 | 98.00 / 88.00 / 88.00 / 92.00 | 79.67 / 75.33 / 82.67 / 71.13 | 63.42 / 85.00 / 77.67 | yes |
| i together lam=0.2 then next tops=2 keep=4 N=10 | 77.24 / 64.47 / 70.79 / 60.33 | 98.00 / 89.00 / 89.00 / 92.24 | 79.67 / 75.33 / 82.67 / 71.14 | 63.03 / 85.00 / 77.67 | yes |
| i together lam=0.2 then next tops=2 keep=4 N=30 | 77.11 / 64.61 / 71.32 / 60.52 | 98.00 / 89.00 / 89.00 / 92.24 | 79.67 / 75.33 / 82.67 / 71.14 | 63.16 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=3 keep=4 N=10 | 77.50 / 63.68 / 69.21 / 59.60 | 98.00 / 88.00 / 91.00 / 92.54 | 79.67 / 75.33 / 82.67 / 71.14 | 61.71 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=3 keep=4 N=15 | 77.50 / 64.08 / 69.74 / 59.73 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.14 | 62.24 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=3 keep=4 N=25 | 77.11 / 63.82 / 70.00 / 59.79 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.24 / 85.00 / 77.33 | yes |
| h next-if-ranked tops=3 keep=4 N=30 | 77.24 / 64.08 / 70.13 / 59.85 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.50 / 85.00 / 77.33 | yes |
| h next-if-ranked tops=3 keep=4 N=50 | 76.84 / 63.82 / 69.87 / 59.74 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.37 / 85.00 / 77.33 | yes |
| h next-if-ranked tops=4 keep=4 N=20 | 77.50 / 64.21 / 69.74 / 59.73 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.50 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=5 keep=4 N=20 | 77.37 / 64.08 / 69.74 / 59.74 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.37 / 85.00 / 77.67 | yes |
| h next-if-ranked tops=4 keep=3 N=20 | 76.97 / 63.55 / 69.61 / 59.79 | 98.00 / 88.00 / 90.00 / 92.33 | 79.67 / 75.33 / 82.67 / 71.13 | 62.63 / 84.00 / 77.67 | no |
