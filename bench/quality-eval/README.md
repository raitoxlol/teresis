# Closed LoCoMo experiment: no answer-quality improvement established

Keep `e9b4b5b` as the local tester candidate. This directory is now offline-only.
The two permitted scored runs were used. `REPORT.md` describes the historical
protocol; its `score` command is retired. No answers have been scored on the
post-review tokenizer fix.

The judge marked 64/100 answers correct before and 62/100 after. Only one query
exercised the stem change, and its label stayed the same. Two of the four label
flips occurred with identical answer requests. Repeating preparation with the
same code and random memory IDs changed 23 contexts. Neither a gain nor a loss
can be attributed to the change.

The stable base and candidate preparations in `evidence/` were never scored.
Using the same deterministic adapter on both revisions changed one answer prompt
out of 100. Both retrieved all annotated turns for 44 questions, partial
evidence for 24, and none for 31; one question has no turn annotations.
Complete multi-hop coverage was 6/31. The lexical change preserved here addresses
duplicate scoring, not that coverage gap. On `62f4b96`, Python folded `atlas`
and `ǡtlas` together even when SQLite indexed them separately. The corrected
implementation uses the index tokenizer for both the query and the counts in
each visible row's content, tags, and key. A row containing just `atlas` earns
no extra score when the query also asks for `ǡtlas`.

From the repository root:

```sh
sha256sum -c bench/quality-eval/SHA256SUMS
python3 bench/quality-eval/audit_recorded.py
```

The offline audit checks the frozen IDs against 121 earlier exposed IDs,
reconstructs the actual answer and judge requests, and emits a receipt with
content hashes for each input/output pair. The retrieval revisions in the
receipt are historical attributions; the original score logs did not record
them. The compressed original scorer and original checksum list are preserved
byte-for-byte after decompression. At `62f4b96` the original 12-entry list can
also be verified unchanged against that checkout.

Do not reuse the historical scorer for a new experiment. A new scored run would
require separate authorization, a fresh selection, and a runner that validates
the frozen IDs, input hash, and producer revision before making any API call.
