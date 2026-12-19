# Selective retrieval: evaluation plan

The plans below were recorded before each experiment. [Results and reproduction](#results) follow. These are retrieval tests, not end-to-end agent answer scores.

Freeze before implementation. Use the unchanged opaque-key JSONL plan from #139, SHA-256 `c71e18996c1c0af5d786e757bdf9cd9c44a322bf6a1905d93152dc57d781ebf1`. All eight seeds, day 365 (a single snapshot per seed so the calibration refers to exactly that collection). Every write stays in order. No scoring during ingest. Use the same raw contents and one passage vector per record for all methods. Do not embed keys, labels, session neighbors or answers. Run locally with BAAI/bge-small-en-v1.5 and the query prefix already used by `bench/locomo_production_hybrid.py`.

Compare current lexical search, dense search, existing hybrid search, and opt-in selective hybrid. Use top ten for all four. Do not silently discard abstentions on answerable questions. Report top-one correctness, fraction with any evidence and all evidence in top ten, and false rejections (empty response on answerable questions). Report false accepts (nonempty response on negatives) separately for original absent queries and new related-topic negatives. Log wrong nonempty responses too. No LLM or generated answers. Retain raw IDs and per-seed outcomes.

Each snapshot uses the same fixed development questions in `evidence_questions.json`, not answers or evaluation scores, to measure the strongest similarity for queries known to lack support. Use a nominal 10% upper-tail cutoff for this experiment, including ties in the null tail. No threshold search. These are authored probes, not independent exchangeable samples: the nominal cutoff is not a real-world guarantee. Report both ordinary and hard negatives; keep unseen domains distinct from this development set. The original synthetic templates are public and repetitive. Do not describe those queries as an unseen test set. Include the independent positive wording from the question file, with judgments taken from the event stream, not from any method's predicted ranking.

## Second experiment (after the similarity-only run)

The first filter rejected 321/384 original paraphrases. Do not use it in production. Keep its results. Evaluate local cross-encoder relevance (`Xenova/ms-marco-MiniLM-L-6-v2`) on the existing hybrid top ten. Score each query against each candidate's raw content. Rank descending, break ties by original order. Apply the same upper-tail rule to raw cross-encoder scores, calibrated on the maximum per negative, without searching over cutoffs. Evaluate both before and after filtering. The original cases are now development data; add a separate fixed incident handoff in `incident_questions.json` before scoring. Each positive corresponds to the same-index document, each negative has no answer. Use all 16 separate unanswered calibration queries and the same nominal 10%. Do not promote the filter as a default or treat a nonempty result as proof that the question is answered.

## Single-fact experiment (after both relevance filters failed)

The cross-encoder filter rejected all 12 answerable incident questions. Test answerability directly instead of changing a similarity cutoff. Freeze a new transfer fixture (`fact_transfer.json`, one passage, positive and negative per row, all passages in the same store). Keep the previous scores and include all earlier tests. The old fixtures are development data. Use the existing hybrid winner from k=10 with no reranking. Accept only if the staged quantized RoBERTa SQuAD2 model predicts both start and end inside that document, in order, each strictly stronger than the no-answer token. Reject invalid spans, empty input and overlength pairs. No second guess on rejection. Return at most one evidence ID, never a generated answer. This is unsuitable for multi-source questions: count the lost second source in results. Do not present it as authorization or a default.

## Results

Linux x86-64, local CPU inference, offline. Scores count *all* questions, including empty responses. Each method used the same indexed texts. Hybrid is the **existing** engine with embeddings, not a new scoring algorithm. The experimental reader filters only its first result. It never promotes a different result on rejection.

| Probe | Lexical | Hybrid | Single-fact reader |
| --- | ---: | ---: | ---: |
| Original paraphrase, correct first | 64/384 | 285/384 | 184/384 |
| Additional wording, correct first | 135/384 | 323/384 | 259/384 |
| Literal label, correct first | 384/384 | 384/384 | 78/384 |
| Both sources present, top ten | 192/192 | 192/192 | 0/192 |
| Unanswerable, nonempty (lower is better) | 64/64 | 64/64 | 0/64 |
| Related negatives, nonempty (lower is better) | 384/384 | 384/384 | 140/384 |
| Incident questions, correct first | 12/12 | 12/12 | 10/12 |
| Incident negatives, nonempty | 12/12 | 12/12 | 5/12 |
| Transfer questions, correct first | 8/12 | 11/12 | 10/12 |
| Transfer negatives, nonempty | 12/12 | 12/12 | 0/12 |

The single-fact reader returned nothing on 200/384 original paraphrases and 306/384 literal labels. Its additional-wording results included 117 empty and eight wrong nonempty responses. Do not replace general search with it. The fixed templates repeat across seeds; the 12-question transfer set is small, not an independent production estimate. All 24 transfer decisions matched a second run using individual passage/query encodings and a reopened read-only handle.

Both earlier controls failed. The similarity-only gate rejected 321/384 original paraphrases and returned hits on 198/384 related negatives. The cross-encoder gate rejected 302/384 paraphrases and all 12 positive incident questions, while returning hits on 213/384 related negatives. Both are confined to `bench/`. [Raw ranks for all methods](results/fact-ranks.json.gz) include 1,840 rows. The first two experiments used the same control scores when repeated.

### External check: LoCoMo10

All ten conversations, one raw passage vector per turn; no contextual embeddings, LLM answers, or threshold selection. This is a different task than the published top-five contextual benchmark. Count a top-one hit if the cited turn is in the provided evidence set. Across 1,536 category 1–4 questions with evidence labels, lexical retrieved 594 correct first turns; hybrid 662. The reader retained 509 correct turns and 231 other turns, abstaining 796 times. That is **153 fewer correct citations** and **643 fewer non-gold citations** than hybrid. Non-gold does not necessarily mean factually incorrect.

On all 446 category-5 adversarial prompts the reader abstained 338 times and still returned 108 candidates. Unfiltered lexical and hybrid retrieval each returned 446. [Raw IDs by category](results/fact-locomo-ranks.json.gz). Nothing here establishes a safety guarantee.

### Reproduce

Use the native extension with `fastembed`, `onnxruntime`, `numpy`, and `tokenizers`. Stage BAAI/bge-small-en-v1.5 and the FastEmbed cache for Xenova/ms-marco-MiniLM-L-6-v2 locally. For `QA`, stage `tokenizer.json` and `onnx/model_quantized.onnx` (rename to `model.onnx`) from `onnx-community/roberta-base-squad2-ONNX` revision `6d1aeed784b6386659454d3be72de76fad8b73db`. Model SHA-256 `b573474247f705a1d0bd21997e690d8b7f8bc4379066fc11498bcdd08f735b6b`; tokenizer `2bb1a22cfbe25b8e5a232b7fc4d7fc5073923b45724a5f813b00811bb6620f66`. Model weights are not bundled or fetched by the reader.

```sh
export PYTHONPATH=src HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1
WORK=$(mktemp -d)
# Use the original #139 workload; its digest is enforced at run time.
git fetch origin pull/139/head
git show 581989b47fc4dd6cbe097dc979ecc0318e6649b2:bench/memory_lifetime.py > "$WORK/lifetime.py"
python "$WORK/lifetime.py" freeze "$WORK/opaque" --opaque-keys --per-day 12 \
  --seeds 617 1931 8117 3793 4079 2591 6733 9403
unshare -Urn python bench/selective_recall.py "$WORK/opaque" --model "$BGE" \
  --reranker-cache "$CACHE" --qa "$QA" --out "$WORK/probes.json"
unshare -Urn python bench/fact_locomo.py "$LOCOMO" --model "$BGE" --qa "$QA" \
  --out "$WORK/locomo.json"
```

`unshare -Urn` isolates networking on Linux. The synthetic runner caches embeddings of distinct strings only; no labels are passed to the models. The LoCoMo runner encodes each question directly. Do not use these public questions to set production thresholds.
