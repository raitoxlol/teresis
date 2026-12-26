# Can a ranker tell when multiple clues matter together?

The [rules](../relations/protocol.md) and [count tables](../cases/protocol.md)
are closed experiments. On the primary LongMemEval windows even the
unrestricted versions fell short of twice the previous number right.
Do not tune those systems or combine their answers.

## A different assumption

The count tables add up clues independently. A number near an action,
a capitalized name and the start of a phrase can each look promising.
Whether all three belong to the answer depends on their relationship
to each other and to the question. Try learning **joint conditions**
for the boundaries of a quote, using unrelated worked examples.

This is a separate, supervised research comparison. It uses a statistical
ranker. It is outside the installed engine. No language model, pretrained
encoder, embeddings, network calls at query time or text generation.
Implement training and lookups in C++. The ranker may see only structural
features, such as word classes, word positions, punctuation, distances,
overlap and agreement patterns. No source strings, word IDs, titles,
question IDs, dataset IDs, session IDs, record numbers or dates as
features. The only candidate answer is one contiguous 1–32 word quote
from the visible excerpts. Validate its bytes and report any failures.

## Data separation

Use only [SQuAD 2.0 training](https://rajpurkar.github.io/SQuAD-explorer/)
for fitting. Hash the UTF-8 title with SHA-256 modulo 10. Exclude bucket
zero from fitting and from calibration. Use buckets 2–9 for learning
which position to quote. Reserve bucket 1 for estimating how often the
top proposal is right, including questions without an answer. Accept only
if comparable proposals were right more often than wrong. Always decline
ambiguous ties. Show the unrestricted proposal as a control. No threshold
sweep. Development may use the same two sources as [before](../cases/decision.md).
Freeze the algorithm, features, seed, settings and refusal rule before
running any evaluation. Do not inspect evaluation prompts or answers.

## Evaluation

One last comparison at the same limit of 10 records sharing 4,096 UTF-8
bytes. Replay all ten prior sets and all five LongMemEval windows.
Check the earlier decisions and compare against **both** the original
value reader and the count tables. The prior sets have been exposed
and cannot establish generalization. Include two fresh evaluations.

* [QuAC development](https://quac.ai/), all 7,354 questions across 1,000
  sections. Remove the trailing CANNOTANSWER annotation from each
  section before storage. Use the question alone, with no gold dialogue
  history, headings or titles. An original refusal designates an unknown
  (1,486). Accept any whole non-refusal reference, including the original.
* [QASPER development](https://huggingface.co/datasets/allenai/qasper),
  all 1,005 questions on 281 research papers. Store the abstract and
  each nonempty body paragraph separately in order. Ignore titles,
  figures, section headings, evidence annotations and search queries.
  Accept any whole human answer, joining multiple extractive parts in
  order with spaces, and yes or no for the human boolean labels. Only
  unanimous unanswerability counts as unknown (60).

Use a fresh native journal, checkpoint and reopen per section or paper.
The new sets use the same reply-linked search and the same strict local
grader as before. No cherry-picking an answer method. Keep all misses
including empty searches. Compare win and loss counts, precision, mistakes
on unanswerables, time per question, build costs and memory. The target
remains twice as many correct as the original value reader on **each**
LongMemEval size, with no more wrong answers or false claims on unknowns.
To claim transfer require more correct and at least the original precision
on **each** new set. Keep the same 90% precision, no false claims on
unknowns and no loss in correct answers bar for considering a product API.
A statistically fitted system would also need a separate product decision.
Do not extend this series by selecting another reader from test scores.
