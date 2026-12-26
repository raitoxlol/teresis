# How much evidence fits in 960 bytes?

The [protocol](passages_protocol.md) was recorded before scoring. This
test measures what survives retrieval and clipping. No LLM, SLM,
embedding, learned verifier or answer judge runs. These are local evidence
counts. They cannot be compared to official question-answering scores.

## Findings

The native selector uses the expanded search order unchanged. The
strongest prefix control divides the same 960 UTF-8 bytes between the
same three hits and redistributes space from shorter records identically.
The selector chooses where each excerpt starts. It can leave space unused
to avoid cutting a sentence. The full-text row removes the budget to show
the available evidence. The budget excludes keys, offsets and serialization.

| LongMemEval_S, 470 answerable | Literal hits | Mean bytes | p50 / p95 µs |
|---|---:|---:|---:|
| BM25, fixed prefixes | 118 | 880 | 54 / 88 |
| Expanded, fixed prefixes | 118 | 901 | 2,410 / 3,696 |
| Expanded, shared prefixes | 125 | 951 | 2,373 / 3,541 |
| Native passages | 146 | 808 | 2,479 / 3,725 |
| Expanded, unbounded | 180 | 3,447 | 2,307 / 3,738 |

The selector gained 26 and lost 5 against shared prefixes. It kept 146
of 180 available literal hits. The expanded results included at least one
turn from an annotated session on 441 questions. All 500 questions ran.
The other 30 require abstention and have no positive answer span to retain.
This API supplies leads and does not decide whether to answer.

A hit requires the complete reference as a contiguous case-folded word
sequence inside one returned excerpt in an annotated session. This can
reward a coincidental number and misses paraphrases, preferences and
answers requiring synthesis. Each history had its own fresh journal, one
record per turn containing date, speaker and body. LongMemEval has been
used in earlier development and is exposed.

| SQuAD v1.1 dev, 10,570 questions | Exact span hits | Mean bytes | p50 / p95 µs |
|---|---:|---:|---:|
| BM25, fixed prefixes | 5,303 | 952 | 25 / 47 |
| Expanded, fixed prefixes | 5,576 | 944 | 1,083 / 1,914 |
| Expanded, shared prefixes | 5,654 | 956 | 1,080 / 1,943 |
| Native passages | 8,957 | 770 | 1,156 / 2,019 |
| Expanded, unbounded | 9,882 | 2,427 | 1,068 / 1,913 |

The selector gained 3,651 and lost 348 against shared prefixes. It kept
8,957 of 9,882 available spans. Each article had a fresh journal, one
record per paragraph. A hit requires covering a complete annotated byte
range in the correct source paragraph. Matching the same string elsewhere
does not count. This is article-local passage retrieval. It does not
measure open-domain search or multi-step reasoning.

Both suites checkpoint and reopen before querying. Timings are single
passes via Python including result conversion and any clipping. Prefixes
are sliced in Python after materializing full records. The native API copies
only the selected passages across that boundary. These times include
neither ingestion nor grading. BM25 alone is much faster. Shared prefixes
are also faster than the focused selection. The machine was shared and
the runs used warm OS caches on Linux x86-64, Intel Core i5-8259U, four
cores, eight threads, 32 GiB RAM, tmpfs journals, GCC 16 and CPython 3.12.

## Reproduce

Run from the repository root in a clean Python 3.12 environment with a
C++20 compiler. The script verifies the corpus hashes.

```sh
set -eu
data=$(mktemp -d)
TERESIS_BUILD_MMAP=1 python -m pip install .
curl -fLsS https://rajpurkar.github.io/SQuAD-explorer/dataset/dev-v1.1.json -o "$data/squad.json"
curl -fLsS https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_s_cleaned.json -o "$data/lme.json"
for name in lme squad; do
    python bench/passages.py "$name" "$data/$name.json" > "$data/$name.jsonl"
    python bench/passages.py report "$data/$name.jsonl"
done
```

The [LongMemEval rows](results/passages/lme.jsonl.gz) and
[SQuAD rows](results/passages/squad.jsonl.gz) can also be passed to
`report`. Each row records question ID, abstention flag, expanded source
coverage and each method's hit, elapsed microseconds, text bytes and
ordered source ordinals. No model or dataset download is needed to
summarize saved rows.
