# Frozen disjoint LoCoMo experiment, 2026-11-30

Base: e9b4b5b064e1abda9e751f3f22126687f103fab8. Candidate: the accompanying BM25 stem-deduplication patch. This experiment does not establish a general answer-quality improvement.

The selection contains 100 questions, ten per conversation, disjoint from the 121 unique questions in the earlier 100-question selection and earlier 20-question plus smoke outputs (checked from their saved IDs, intersection 0). The public dataset may have been seen elsewhere: this is not a clean holdout. The original selection and all full prepared prompts, scored model responses, token usage, and timings are retained in `evidence/`. Source dataset: LoCoMo `locomo10.json`, SHA-256 `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`, CC BY-NC 4.0. Prompt source is pinned OmniMemEval, Apache-2.0, https://github.com/MemTensor/OmniMemEval/tree/ff13e4a5b12e3c406a81c32bb0834c7e8d73f38e . This is a custom lexical turn-ingestion adapter, not the official pipeline and not full product behavior.

Both runs: top 20 per speaker, same selection and prompts, answer `gpt-4.1-mini-2025-04-14`, judge `gpt-4o-mini-2024-07-18`, temperature 0. Before: 64 correct, 36 wrong; after: 62 correct, 38 wrong. Paired labels: 61 correct/correct, 3 correct/wrong, 1 wrong/correct, 35 wrong/wrong. The judge labels are not human-verified. There were exactly 100 scored questions in each run, zero failed records, and no retries. Each question entails one answer and one judge API request. The account did not report dollar costs; no credits were added.

Before token usage: answer 158655 prompt / 3027 completion, judge 46017 / 600. After: answer 161575 / 2938, judge 45928 / 600. Sum of request latencies: before answer 108.53s, judge 70.24s; after answer 110.58s, judge 69.44s. Full responses retain detailed usage; latency is local elapsed time and excludes preparation.

Important confound: separate fresh databases use random memory IDs to break score ties. Repeating preparation on the *same candidate code* changed 23/100 answer contexts. Before versus after changed 22/100 contexts, so context differences cannot be attributed reliably to the patch. Both scored runs are exhausted under the user's cap. A new measured experiment with deterministic tie handling and a new authorized budget is needed to resolve causality. The saved before and after input hashes bind exactly the prompts submitted, but the scoring log itself does not embed those hashes. Use SHA256SUMS and retained evidence together; do not represent a fresh preparation as identical.

Independent read-only review of the exact code and runner found no specific BM25 safety or correctness defect. It identified random-ID ties, lack of embedded prepared-input hash/revision in score output, lack of a standalone disjointness audit, and a machine-specific dataset path. These are unresolved reproducibility limitations. No production deployment or live profile/vault changes were made.

Commands (from repository root, with the public dataset at the path in evaluate.py):

    PYTHONPATH=src python3 bench/quality-eval/evaluate.py prepare .data/eval-t_a053fe5b/before-prepared.json
    PYTHONPATH=src python3 bench/quality-eval/evaluate.py score .data/eval-t_a053fe5b/before-scored.jsonl --prepared .data/eval-t_a053fe5b/before-prepared.json
    PYTHONPATH=src python3 bench/quality-eval/evaluate.py prepare .data/eval-t_a053fe5b/after-prepared.json
    PYTHONPATH=src python3 bench/quality-eval/evaluate.py score .data/eval-t_a053fe5b/after-scored.jsonl --prepared .data/eval-t_a053fe5b/after-prepared.json
    PYTHONPATH=src python3 bench/quality-eval/evaluate.py prepare .data/eval-t_a053fe5b/after-repeat-prepared.json
    HERMES_NATIVE_SOURCE=/home/nuc/.local/share/hermes-agent-stable PYTHONPATH=src python3 -m unittest discover -s tests -q
    sha256sum -c bench/quality-eval/SHA256SUMS

The before preparation ran at base, the after preparations and both scoring commands ran with the patch. Native-source tests returned `Ran 534 tests in 70.272s`, `OK`; these include privacy, sync, vault and real Hermes provider synthetic controls in disposable homes, but are not a model-driven Hermes conversation.
