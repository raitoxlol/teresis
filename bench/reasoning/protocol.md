# What can an agent work out from its records?

Record this plan before implementing the reader or inspecting scores.
The earlier [coverage study](../coverage.md) already exposed both sizes
of LongMemEval. Its retrieval experiment is closed. This is a separate
test of conversation structure and source-backed calculations. Keep
ordinary search, passage defaults, the journal format and write guards
unchanged. Use no language model, encoder, learned scorer or model judge.

## Three separate questions

1. Can the journal compute exact answers about all events in a collection?
   Use one stable key per event and an explicit calendar day. Test counts,
   first and last dates, day differences, narrower windows, edits, deletion,
   invalidation, forks, retained history, reopening and compaction. Refuse
   malformed records in scope. Never count a search result list as the
   full collection. Keep these structured tests separate from language QA.
2. Can a deterministic English reader answer questions from the actual
   excerpts? Try dates, relative time, elapsed time, explicit quantities and
   stated values including corrections. Return evidence IDs and byte ranges
   or abstain. No use of hidden record text to compute an answer. Resolve
   relative dates against their source day, never the machine clock.
3. Can a conversation search find better evidence in the same space?
   Compare the current expanded ranker with two structural ideas and both
   together. The first uses the first explicit speaker in the question
   (first person for the user, second person for the assistant) to put
   that speaker's messages first. The second shares a prompt's score with
   its immediate response and vice versa, adding half the neighbor's
   score (one step away). Include neighbors outside the initial pool.
   Follow only a live user then assistant pair at adjacent numeric keys
   in the same session. Never use a global insertion neighbor. Use the
   same initial 50 candidates and the existing window selector. No sweep.

## Frozen comparisons

* LongMemEval cleaned S and M at revision
  `98d7416c24c778c2fee6e6f3006e7a073259d48f`. Run all 500 histories
  separately in each set. They share questions. Import the date, role
  and message as in the prior run. One journal per history, ordinal
  keys, checkpoint and reopen. Use ten records within 4,096 UTF-8 bytes
  as the primary read. Also run five in 4,096 and three in 960.
  Include #145's option as a separate reference. Count all annotated
  turn IDs and all annotated turns intact over all 470 answerable
  questions. Report both gains and losses. Metadata and JSON escaping
  cost extra. The answer reader receives the question, its day and
  the returned excerpts. Categories, IDs, reference answers, evidence
  labels and abstention flags stay in the grader.
* For QA use the same reader on the original and proposed evidence.
  Include a control limited to direct extraction without calendar math.
  Score the one answer given. Require equality after case folding and
  word normalization. Report exact calendar and scalar equivalents
  separately, with no substring credit, unit changes or model grading.
  Record correct, wrong and declined counts for answerable questions
  and false answers separately on the 30 unanswerables. An abstention
  on an answerable question earns zero. Never add correct abstentions
  to the positive numerator. Report evidence overlap separately.
  This is a local exact-answer test, distinct from the
  [official judge](https://github.com/xiaowu0162/LongMemEval/blob/main/src/evaluation/evaluate_qa.py).
* Check the reader on the entire [DROP](https://aclanthology.org/N19-1246/)
  development split, fresh for this experiment. One unaltered article
  passage per journal, the same 4,096-byte cap and no reference day.
  Test against each annotated alternative as a whole. Include unsupported
  question types. No tuning on either QA set.
* Check retrieval on every set whose traces ship inside
  [recall-eval](https://huggingface.co/datasets/huggingface/recall-eval)
  at `d2ae06c020a1e5b2ee07534b4ddc4b15ca4838aa`. Use all listed sessions
  and all questions in funes-memory, ShareGPT English and Chinese, and
  SWE-chat Portuguese and Chinese. The external pi archives are outside
  this run. No translations. Include tool turns. Use one message per
  result with the same 4,096 bytes shared across eight hits. Count any
  labeled message found, rank one, reciprocal rank and intact hits.
  Publish per-set results. These are fresh retrieval tests, with no
  gold short answers. Never publish trace text or private paths.
* Independently audit event math on all reachable Git commits at
  psf/requests `76dfda3dbbe33933fa68700320ad889a3b97aa6a`,
  pallets/flask `49943b5a94413a530761350f04e896f76e8d620e` and
  pytest-dev/pytest `45dea6ca71ae2a13164154fb1f4c0fb7fd0b2587`.
  One key per commit. Use UTC committer days. Check each calendar month
  from first through last, including empty ones, plus the whole project,
  against SQLite. Report timings separately from language QA. These
  are generated queries over real histories.

## Decisions

Try the combined conversation policy first, then speaker alone and
neighbor alone in that order. To expose a conversation policy require
better all-turn coverage than the original at the primary limit on
both S and M, no net loss of intact sets there and no pooled loss on
the five fresh retrieval sets. Report every other result, including
failures by set. These checks decide whether to offer an explicit option.
Do not change defaults. If none pass, keep the experiments in the bench.

Freeze the language reader on invented tests before looking at public
answer results. Keep the reader experimental, separate exact calculations
from proposed answers and publish failures even if it does poorly.
No new ranking variants, magic cutoffs chosen from test results or
corpus-specific rules. If a correctness bug requires a rerun, record it.
