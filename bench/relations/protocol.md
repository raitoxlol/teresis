# Can the native reader answer more questions without making more mistakes?

Record the rules before looking at new answers. The previous
[reader study](../reasoning/README.md) exposed both LongMemEval sizes,
CoQA and DROP. The new test sets are conversations about real Ubuntu
problems and scripted dialogue. They stay closed until the reader,
grader and tests are committed. Development may use invented examples,
LoCoMo10 and SQuAD 1.1 **training** data. These are never independent
evidence for this change.

## One question, one answer

Use only the question, its calendar day when supplied and the visible
journal excerpts with their keys, IDs, offsets and source lengths.
No reference answers, gold spans, category, labels, hidden text,
transcript annotations or previous correct answers. No LLM, SLM, model
judge, learned ranker or embeddings. Keep the same search, cap and
[grader](../reasoning/answers.py) as the two earlier native readers.
A correct answer must match one whole human reference after the same
normalization or exact calendar or number equivalence. This is a local
test. It is different from the official scores. Count every miss,
including empty searches. Keep wrong answers and declined questions
separate. A correct refusal never adds to the number right.

* Primary comparison against the stronger previous reader (the one
  that looks for names, dates and numbers). Replay **the very same**
  ten or fewer messages sharing 4,096 UTF-8 bytes, following replies
  without speaker priority. Use both cleaned LongMemEval files, all
  470 answerable and 30 unanswerable questions in each. They share
  questions. Never pool the two. Reproduce old grades and citations.
  Also show the other four frozen search options at this limit.
  No picking a search method per question. Break out cases where
  the agent received every labeled message intact.
* Reopen a real journal per story for all CoQA and DROP development
  questions using the same import and budget as before.
* Run every question from the [Molweni](https://github.com/HIT-SCIR/Molweni/tree/2eb681d7e610ee3fda4ab3b4cc364554bd17ee67)
  MRC test set (100 chats, 2,871 questions including 311 marked
  impossible) and [FriendsQA](https://github.com/emorynlp/FriendsQA/tree/9ce6c98a6acf13c87d96b6811e4409b5de43bdfe)
  test set (113 scenes, 1,201 questions). Use the transcript alone.
  Import each utterance with its speaker as a separate record in
  order. No discourse edges, answer locations or dialogue titles.
  Use the same journal, search and limits for all readers. Allow any
  supplied reference as a whole.
* Check each citation against the source bytes. Report exact and
  equivalent matches, paired wins and losses, precision when answering,
  incorrect claims about unanswerables, and latency of the reader apart
  from retrieval. Use one implementation and one policy on all sets.
  Show the cost of removing the refusal rule as a separate control.
  Never use the control as a fallback on individual questions.

## What would count as progress?

Test a different way of reading. Identify which part of a statement is
missing from the question. Match the people, action and objects around
it. Use the rest of the returned statements to challenge the proposed
answer, keeping corrections, conflicts and missing information distinct.
Require a trace back to the exact bytes used, including any operands.
Never count a partial list of hits as the total.

Aim for at least twice as many right on **each** LongMemEval size with
no more wrong answers or false answers on unknowns. Also require more
right and no lower precision on each new conversation set to claim that
this transfers. Report any shortfalls. These are research goals. Even
meeting them would not make unverified answers safe for agents. Withhold
an automatic answer API unless at least 90% of its responses are right on
each set, it answers at least as many correctly as the previous reader
on each, and it gives no answers on the known unanswerables. A fixed
difference in accuracy is no proof of safety in deployment.

Freeze before scoring. No per-dataset vocabulary, cutoffs, category
routing, multiple guesses, test-driven retuning or dropping difficult
rows. Record any correctness reruns. Keep separately verified operations
on explicit, live, attributed facts distinct from interpreting free text.
Never credit a structured answer to a language question.
