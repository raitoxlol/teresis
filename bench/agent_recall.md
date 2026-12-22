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
up to 4. The recorded runs used 2.

The stored text of a LoCoMo turn kept its date in these runs. Only the vector was made without it.

LongMemEval is scored by session. The returned turns are collapsed to their sessions, in order.

### Rows

| Row | What ran |
| --- | --- |
| today | expanded `search`, words and vector, k=5 |
| today k10 | the same, k=10 |
| words | expanded `search` by words only, no vector, k=10 |
| new | `recall`, words and vector, k=10 |
| new+reader | `recall` with the reader, k=10 |
| words+reader | `recall` with the reader and no vector, k=10 |

The reader is ms-marco-TinyBERT-L2-v2 with 2 threads.

The columns are percentages: any@5, all@5 and all@10 of the evidence found, and nDCG@10. The `today`
row returns only five records, so its all@10 and nDCG@10 see five.

### LoCoMo, conversations 0-4 (used for tuning), 760 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| today | 67.76 | 56.45 | 56.45 | 50.50 | 0.63 | 0.81 |
| today k10 | 69.08 | 56.97 | 65.53 | 53.54 | 0.49 | 0.68 |
| words | 65.92 | 54.47 | 59.87 | 52.07 | 0.38 | 0.56 |
| new | 75.00 | 62.37 | 69.21 | 58.70 | 0.60 | 0.82 |
| new+reader | 77.63 | 64.21 | 69.87 | 59.78 | 44.77 | 56.73 |
| words+reader | 69.74 | 57.89 | 62.50 | 54.86 | 45.70 | 59.49 |

### LoCoMo, conversations 5-9 (held out), 776 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| today | 67.53 | 54.38 | 54.38 | 48.28 | 0.65 | 0.87 |
| today k10 | 67.14 | 53.22 | 61.08 | 50.82 | 0.50 | 0.68 |
| words | 63.92 | 52.06 | 56.83 | 50.03 | 0.39 | 0.57 |
| new | 72.29 | 58.25 | 64.56 | 55.53 | 0.61 | 0.82 |
| new+reader | 74.48 | 59.66 | 65.08 | 57.04 | 44.06 | 56.59 |
| words+reader | 68.94 | 55.41 | 60.18 | 52.74 | 45.66 | 59.42 |

### LongMemEval, 100 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| today | 97.00 | 72.00 | 72.00 | 84.72 | 2.96 | 3.65 |
| today k10 | 98.00 | 80.00 | 86.00 | 89.92 | 2.90 | 3.64 |
| words | 95.00 | 81.00 | 84.00 | 87.53 | 2.88 | 3.60 |
| new | 97.00 | 85.00 | 87.00 | 90.15 | 3.09 | 3.84 |
| new+reader | 98.00 | 88.00 | 90.00 | 92.33 | 56.55 | 69.24 |
| words+reader | 97.00 | 85.00 | 86.00 | 89.05 | 56.97 | 70.27 |

### SciFact, 300 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| today | 79.00 | 75.00 | 75.00 | 69.13 | 4.11 | 5.01 |
| today k10 | 80.67 | 77.00 | 84.67 | 71.93 | 3.61 | 4.51 |
| words | 78.33 | 73.67 | 82.33 | 69.25 | 3.29 | 4.19 |
| new | 81.67 | 78.00 | 82.33 | 71.32 | 3.83 | 4.73 |
| new+reader | 79.00 | 74.67 | 82.67 | 70.92 | 52.12 | 59.16 |
| words+reader | 77.33 | 73.00 | 81.67 | 69.21 | 52.85 | 58.94 |

### NFCorpus, 300 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| today | 66.00 | 3.67 | 3.67 | 27.41 | 3.64 | 4.67 |
| today k10 | 66.67 | 4.00 | 5.00 | 34.49 | 3.18 | 4.19 |
| words | 64.33 | 3.33 | 5.33 | 33.29 | 3.00 | 3.83 |
| new | 69.00 | 4.00 | 5.00 | 35.69 | 3.01 | 4.07 |
| new+reader | 68.33 | 3.67 | 4.33 | 34.99 | 54.51 | 68.58 |
| words+reader | 65.33 | 3.33 | 5.00 | 33.77 | 55.14 | 68.35 |

## Where the reader does not help

The reader does not help on SciFact or NFCorpus. These are sets of separate documents, not
conversations.

- SciFact: with the reader, any@5 fell from 81.67 to 79.00, all@5 from 78.00 to 74.67 and nDCG@10
  from 71.32 to 70.92. Only all@10 was slightly higher, 82.67 against 82.33.
- NFCorpus: every measure fell. any@5 went from 69.00 to 68.33, all@5 from 4.00 to 3.67, all@10 from
  5.00 to 4.33 and nDCG@10 from 35.69 to 34.99.

The reader costs about 45 to 55 ms per query here. Leave it out for data like this.

## Limits

- For LoCoMo, constants were tuned on conversations 0-4 only. Conversations 5-9 were held out.
- Do not read LongMemEval, SciFact or NFCorpus as held out.
- The latencies are from one 4-vCPU cloud machine, with two datasets running at a time.
- The recorded numbers include the [next-line rule](agent_recall_multi.md). It was chosen on
  conversations 0-4 before it was run on 5-9.
