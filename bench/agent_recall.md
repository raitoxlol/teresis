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
| today | 67.76 | 56.45 | 56.45 | 50.50 | 0.70 | 1.24 |
| today k10 | 69.08 | 56.97 | 65.53 | 53.54 | 0.63 | 1.14 |
| words | 65.92 | 54.47 | 59.87 | 52.07 | 0.57 | 1.06 |
| new | 73.03 | 60.53 | 68.16 | 58.21 | 0.77 | 1.32 |
| new+reader | 76.05 | 62.11 | 69.21 | 59.51 | 31.81 | 58.41 |
| words+reader | 67.89 | 56.84 | 62.24 | 54.74 | 31.69 | 58.89 |

### LoCoMo, conversations 5-9 (held out), 776 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| today | 67.53 | 54.38 | 54.38 | 48.28 | 0.72 | 1.30 |
| today k10 | 67.14 | 53.22 | 61.08 | 50.82 | 0.66 | 1.24 |
| words | 63.92 | 52.06 | 56.83 | 50.03 | 0.59 | 1.07 |
| new | 71.91 | 57.47 | 63.92 | 55.26 | 0.79 | 1.37 |
| new+reader | 74.10 | 58.63 | 64.82 | 56.93 | 31.28 | 56.79 |
| words+reader | 67.78 | 54.38 | 59.54 | 52.41 | 31.88 | 57.81 |

### LongMemEval, 100 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| today | 97.00 | 72.00 | 72.00 | 84.72 | 3.77 | 6.09 |
| today k10 | 98.00 | 80.00 | 86.00 | 89.92 | 3.69 | 6.20 |
| words | 95.00 | 81.00 | 84.00 | 87.53 | 3.71 | 5.87 |
| new | 97.00 | 85.00 | 87.00 | 90.15 | 3.74 | 5.71 |
| new+reader | 98.00 | 88.00 | 91.00 | 92.54 | 33.58 | 47.12 |
| words+reader | 98.00 | 85.00 | 86.00 | 89.38 | 33.27 | 47.23 |

### SciFact, 300 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| today | 79.00 | 75.00 | 75.00 | 69.13 | 4.97 | 7.29 |
| today k10 | 80.67 | 77.00 | 84.67 | 71.93 | 4.77 | 7.19 |
| words | 78.33 | 73.67 | 82.33 | 69.25 | 4.50 | 6.80 |
| new | 81.67 | 78.00 | 82.33 | 71.28 | 5.02 | 7.32 |
| new+reader | 79.67 | 75.33 | 82.67 | 71.14 | 47.01 | 50.12 |
| words+reader | 77.33 | 73.00 | 82.00 | 69.30 | 46.96 | 49.85 |

### NFCorpus, 300 questions

| Row | any@5 | all@5 | all@10 | nDCG@10 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| today | 66.00 | 3.67 | 3.67 | 27.41 | 3.45 | 5.46 |
| today k10 | 66.67 | 4.00 | 5.00 | 34.49 | 3.26 | 4.88 |
| words | 64.33 | 3.33 | 5.33 | 33.29 | 3.07 | 4.66 |
| new | 67.67 | 4.00 | 5.00 | 36.89 | 3.42 | 5.23 |
| new+reader | 68.00 | 3.67 | 4.67 | 36.05 | 31.75 | 49.82 |
| words+reader | 65.33 | 3.33 | 5.00 | 33.76 | 31.20 | 49.41 |

## Where the reader does not help

The reader does not help on SciFact or NFCorpus. These are sets of separate documents, not
conversations.

- SciFact: with the reader, any@5 fell from 81.67 to 79.67, all@5 from 78.00 to 75.33 and nDCG@10
  from 71.28 to 71.14. Only all@10 was slightly higher, 82.67 against 82.33.
- NFCorpus: all@5 fell from 4.00 to 3.67, all@10 from 5.00 to 4.67 and nDCG@10 from 36.89 to 36.05.
  Only any@5 was slightly higher, 68.00 against 67.67.

The reader costs about 30 to 50 ms per query. Leave it out for data like this.

## Limits

- For LoCoMo, constants were tuned on conversations 0-4 only. Conversations 5-9 were held out.
- Do not read LongMemEval, SciFact or NFCorpus as held out.
- The latencies are from one shared machine.
