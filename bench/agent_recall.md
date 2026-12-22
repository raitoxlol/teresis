# Agent recall

This measures whether `AgentStore.recall` returns the records that hold the evidence for a question.
It does not measure the answers a model writes from them.

## Run it

```sh
TERESIS_BUILD_MMAP=1 python setup.py build_ext --inplace
teresis agent-models
python bench/agent_recall.py PATH_TO_locomo10.json [--models DIR] [--conversations 0 1 ...]
```

The script runs the public LoCoMo file through `AgentStore`, with the encoder and the reader that
`teresis agent-models` saves. It never downloads. Each conversation gets its own temporary `.agent`
file. The key is the turn's `dia_id`, such as `D1:3`, so each session is a thread. The text is the
turn with its date. Categories 1-4 are scored, and questions with no evidence are skipped.

It compares three arms: `search(k=5)` with words and vectors, `recall(k=10)` without the reader, and
`recall(k=10)` with it. Every arm times the query embedding. `search(k=5)` returns five records, so
its all@10 equals its all@5. Conversations 0-4 and 5-9 are reported apart.

`AgentStore.search(vector=...)` does not name an embedding model, so a file written with an embedder
rejects it. The script calls the same engine search and passes the name.

## The recorded numbers

The numbers below are not output from that script. The shipped C++ engine ran them on **vectors that
were computed beforehand, outside the engine**.

| Dataset | Questions | Embedding model for the stored vectors |
| --- | --- | --- |
| LoCoMo | 760 and 776 | BGE-small, run with ONNX Runtime on each turn without its date prefix |
| LongMemEval | 100 | all-minilm, through Ollama or its cache |
| SciFact | 300 | all-minilm, through Ollama or its cache |
| NFCorpus | 300 | all-minilm, through Ollama or its cache |

all-minilm is not the model that `teresis agent-models` downloads.

The query latencies **exclude query embedding**. The query vectors were ready before the timer
started.

The script's numbers will differ. It embeds with the native encoder, and it embeds each turn with its
date. Its latencies include query embedding. It also leaves the reader's thread count at the default,
up to 4, as the recorded runs did.

The stored text of a LoCoMo turn kept its date in these runs. Only the vector was made without it.

Every row but one returns 20 records and is judged on the first five or ten **records**. `search`
merges two lists as long as `k`, so its first five depend on `k`. The row `search, k=5` asks for five.
`recall` does not depend on `k` this way. LongMemEval is
scored by session: a session counts as found when one of its turns is among those records.

An earlier version of this page was unfair on LongMemEval. It gave `recall` ten turns, collapsed
them to sessions, and compared that with five turns from `search`. It reported all@5 of 72, 85 and
88. With five turns each, that engine scored 72, 69 and 76: `recall` without the reader was worse. The
[rule that spreads results](agent_recall_multi.md#one-conversation-must-not-fill-every-place) fixed
the drop. The tables below include it.

### Rows

| Row | What ran |
| --- | --- |
| words | expanded `search` by words only, no vector |
| search, k=5 | expanded `search`, words and vector, asking for five |
| search | the same, asking for 20 |
| recall | `recall`, words and vector |
| recall+reader | `recall` with the default reader, ms-marco-MiniLM-L6-v2 |
| recall+fast | `recall` with the `--fast` reader, ms-marco-TinyBERT-L2-v2 |
| words+fast | the same and no vector |

Both readers use up to 4 threads.

The columns are percentages: any@5, all@5 and all@10 of the evidence found, and nDCG@10.

### LoCoMo, conversations 0-4 (used for tuning), 760 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| words | 65.92 | 54.47 | 59.87 | 52.07 | 0.39 | 0.64 |
| search, k=5 | 67.76 | 56.45 | | | | |
| search | 67.63 | 55.13 | 66.05 | 53.71 | 0.24 | 0.42 |
| recall | 73.82 | 61.32 | 68.42 | 58.07 | 0.36 | 0.59 |
| recall+reader | 77.11 | 64.74 | 71.58 | 61.48 | 86.03 | 103.04 |
| recall+fast | 76.71 | 63.68 | 69.61 | 59.56 | 3.96 | 4.95 |
| words+fast | 69.21 | 57.50 | 62.63 | 54.74 | 5.82 | 7.37 |

### LoCoMo, conversations 5-9 (held out), 776 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| words | 63.92 | 52.06 | 56.83 | 50.03 | 0.50 | 0.79 |
| search, k=5 | 67.53 | 54.38 | | | | |
| search | 63.53 | 50.90 | 61.47 | 50.52 | 0.31 | 0.53 |
| recall | 71.65 | 57.47 | 63.92 | 55.30 | 0.48 | 0.76 |
| recall+reader | 75.52 | 60.44 | 65.08 | 58.78 | 97.36 | 124.62 |
| recall+fast | 73.84 | 59.28 | 64.69 | 56.67 | 4.56 | 6.43 |
| words+fast | 68.56 | 55.41 | 59.54 | 52.31 | 6.60 | 8.88 |

### LongMemEval, 100 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| words | 94.00 | 75.00 | 84.00 | 87.53 | 1.75 | 2.36 |
| search, k=5 | 97.00 | 72.00 | | | | |
| search | 95.00 | 75.00 | 88.00 | 90.79 | 1.60 | 2.49 |
| recall | 96.00 | 83.00 | 92.00 | 91.81 | 1.62 | 2.28 |
| recall+reader | 98.00 | 86.00 | 93.00 | 94.65 | 99.63 | 110.34 |
| recall+fast | 98.00 | 84.00 | 93.00 | 93.53 | 6.69 | 7.95 |
| words+fast | 98.00 | 81.00 | 89.00 | 90.22 | 9.14 | 11.53 |

### SciFact, 300 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| words | 78.33 | 73.67 | 82.33 | 69.25 | 3.05 | 4.65 |
| search, k=5 | 79.00 | 75.00 | | | | |
| search | 81.33 | 76.67 | 84.00 | 71.66 | 2.55 | 4.31 |
| recall | 81.67 | 78.00 | 82.33 | 71.32 | 2.77 | 4.53 |
| recall+reader | 79.67 | 75.00 | 82.33 | 71.86 | 104.51 | 129.14 |
| recall+fast | 79.00 | 74.67 | 82.67 | 70.92 | 8.28 | 10.59 |
| words+fast | 77.33 | 73.00 | 81.67 | 69.21 | 10.44 | 13.44 |

### NFCorpus, 300 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| words | 64.33 | 3.33 | 5.33 | 33.29 | 2.39 | 3.76 |
| search, k=5 | 66.00 | 3.67 | | | | |
| search | 66.67 | 4.00 | 5.00 | 34.44 | 1.82 | 3.08 |
| recall | 69.00 | 4.00 | 5.00 | 35.69 | 1.65 | 2.92 |
| recall+reader | 69.00 | 3.67 | 4.00 | 35.36 | 99.98 | 119.32 |
| recall+fast | 68.33 | 3.67 | 4.33 | 34.99 | 6.68 | 8.61 |
| words+fast | 65.33 | 3.33 | 5.00 | 33.77 | 9.19 | 11.98 |

## The readers

Time to score 20 passages with 4 threads, on a 4-vCPU AMD EPYC cloud machine and an Apple M1. Long
passages fill the reader's 128 tokens. "Before" is the engine as merged in PR #154. The scores are the
same bit for bit in every column, on both machines.

| Reader, passages | before | AVX2 | AVX-512 | M1 before | M1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| MiniLM-L6, long | 380 ms | 118 ms | 82 ms | 236 ms | 239 ms |
| MiniLM-L6, short | 216 ms | 74 ms | 49 ms | 102 ms | 95 ms |
| TinyBERT-L2, long | 17 ms | 4 ms | 3 ms | 12 ms | 7 ms |

Embedding 60 long passages went from 4.8-5.2 s to 1.8 s with AVX2 and 1.3 s with AVX-512.

## Where the reader does not help

The reader does not help on SciFact or NFCorpus. These are sets of separate documents, not
conversations. With it, all@5 falls from 78.00 to 75.00 on SciFact and from 4.00 to 3.67 on NFCorpus,
and any@5 falls from 81.67 to 79.67 on SciFact. It costs about 0.1 s per query here. Leave it out for
data like this.

## Limits

- For LoCoMo, constants were tuned on conversations 0-4 only. Conversations 5-9 were held out.
- Do not read LongMemEval, SciFact or NFCorpus as held out.
- The latencies are from one 4-vCPU cloud machine with AVX-512, one dataset at a time.
- The recorded numbers include the [next-line rule](agent_recall_multi.md). It was chosen on
  conversations 0-4 before it was run on 5-9.
