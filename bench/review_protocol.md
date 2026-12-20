# Multi-candidate review: frozen protocol

Before implementation, freeze `review_transfer.json` and this policy. No engine changes, training, prompt rules, score tuning or test-dependent choices. Use the staged models and settings of `evidence_protocol.md`. Never change the existing top-ten hybrid ranking or the behavior of `FactReader.recall`.

- Inspect the first three hybrid candidates (one winner and two alternatives, a three-pass CPU budget). Require the same local extractive start/end test as the single-fact reader. Compare the extracted text after whitespace normalization only. Different spans flag possible disagreement, not proven contradiction. Preserve case, punctuation and numbers. An uncheckable passage (overlength) blocks support.
- Support the winner only if it passed and no other checked candidate disputes it. A lower-only match or span disagreement means uncertain, not a citation. No matching span means unsupported. Return the unmodified candidate IDs separately, never as answers. Repeated text does not establish independent provenance. Do not infer source trust or scope from rank.
- Measure a **benchmark-only** alternative allowing two distinct lower passages with matching spans to rescue a rejected winner. A new false acceptance or wrong citation rules it out. Do not enable automatic promotion in the reader from this evaluation.
- New transfer set: one collection, every passage in file order, 12 positives, 12 near negatives and four deliberately contradictory questions. Include every question. Compare directly to hybrid and top-one verification. Include the original frozen opaque lifetime day 365, incident, transfer and all LoCoMo10 cases as development/regression data. Reuse original query and passage encoding batches; do not reuse previous judgments to make decisions.
- Count top-one retrieval separately from top-one **supported** citations. Uncertain and unsupported are both misses on answerable queries. Report non-gold citations, abstentions and any newly accepted negatives. Adversarial and synthetic negative rejection means *no citation*, not a correct generated answer. Report conflicts separately. Exact ID ranking parity is required; a total unchanged by swapping successes for failures does not count as parity.

## Results: not a replacement for hybrid or single-fact recall

All 3,850 top-ten ID lists matched a direct hybrid query in the same store. The 1,840 original synthetic rankings also matched their prior top-ten lists. The earlier LoCoMo report recorded only top-one IDs, so the historical check there is top-one only. Original single-fact decisions matched throughout. **Retrieval parity is not citation parity.** No result was counted as a correct citation just because the right candidate was somewhere in the list.

| Probe | Hybrid first | Single-fact | Multi-candidate review |
| --- | ---: | ---: | ---: |
| Literal, correct | 384/384 | 78/384 | 61/384 |
| Paraphrase, correct | 285/384 | 184/384 | 152/384 |
| Additional positives, correct | 323/384 | 259/384 | 171/384 |
| Additional positives, wrong citation | 61/384 | 8/384 | 3/384 |
| Related negatives, cited (lower is better) | 384/384 | 140/384 | 97/384 |
| Two-source questions, cited one source | 192/192 | 19/192 | 19/192 |
| Absent facts, cited | 64/64 | 0/64 | 0/64 |
| Incident positives, correct | 12/12 | 10/12 | 10/12 |
| Incident negatives, cited | 12/12 | 5/12 | 5/12 |
| Earlier transfer positives, correct | 11/12 | 10/12 | 10/12 |
| Earlier transfer negatives, cited | 12/12 | 0/12 | 0/12 |
| New positives, correct | 12/12 | 11/12 | 10/12 |
| New negatives, cited | 12/12 | 1/12 | 1/12 |
| Conflicting records, cited | 4/4 | 4/4 | 0/4 |
| LoCoMo correct citation | 662/1,536 | 509/1,536 | 293/1,536 |
| LoCoMo non-gold citation | 874/1,536 | 231/1,536 | 92/1,536 |
| LoCoMo adversarial, no citation | 0/446 | 338/446 | 386/446 |

On LoCoMo categories 1–4, review marked 689 uncertain and 462 unsupported. Compared with single-fact verification it withheld 139 non-gold **and 216 correct** citations. On adversarial questions 136 were uncertain, 250 unsupported and 60 still received citations. Non-gold does not necessarily mean false. Four synthetic conflicts were flagged; that is not evidence of general contradiction detection. The small transfer set is authored, not a production sample.

The benchmark-only lower-hit rescue added two correct citations, six non-gold citations and one adversarial acceptance on LoCoMo. It failed the predeclared safety condition. Review is a separate opt-in inspection API, never automatic promotion. It requires up to three question/passage inferences instead of one. No change to the storage engine, `hybrid` or default product behavior.

[Raw per-query IDs, decisions, reasons and counterfactuals](results/review-ranks.json.gz). To replay, prepare the same local models and frozen opaque plan as in [the original experiment](evidence_protocol.md#reproduce). No reranker is needed. Use the original LoCoMo10 fixture, SHA-256 `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`.

```sh
PYTHONPATH=src HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 unshare -Urn \
  python bench/review_recall.py --plan "$WORK/opaque" --locomo "$LOCOMO" \
  --model "$BGE" --qa "$QA" --out "$WORK/review.json"
```
