# Witness joins: retrieve the evidence set

Teresis already does more than lexical matching. Its default search includes
Porter BM25, trigram matching, entity and neighboring-turn expansion, and
time-aware ranking. A local encoder can add a dense channel. A remaining gap
is **getting all the rows needed together**, not just one relevant row.

For example, “Where is the compiler maintainer based?” might locate
“The compiler is maintained by Blue Otter.” The record headed “Blue Otter”
that says “A cooperative based in Lisbon” might not rank anywhere near the
first one. A direct reference can buy that second record a slot. Similarly,
“Renewals before finance” might require following the renewals
assignment to a person, finding their transfer to finance and walking back
one event. A different employee's more recent transfer isn't that evidence.

## Try a handoff

Run `PYTHONPATH=src python examples/agent_handoff.py`. A rollout points
to a team whose on-call contact changes between sessions. The next agent
has a read grant for just that project. It checks the saved citations,
refreshes the contact, then loses that evidence when the writer forgets it.

```python
from teresis.witness import recall_evidence

project = store.project("project/atlas", client="reviewer")
result = recall_evidence(project, "Who approves the Nightingale rollout?")
refs = [{k: row[k] for k in ("scope", "id", "revision")} for row in result["items"]]
# Before relying on the records in another session:
current = bool(refs) and project.check_citations(refs)["all_current"]
```

Pass references, not cached content. A current citation is not proof of a
relationship, absence of conflict, or permission to act. These are candidate
records; if the chain is incomplete or contradictory, ask for confirmation.
Re-run retrieval for new evidence even when old citations are still current.

The opt-in helper uses one project read snapshot, rechecks grants, applies
the cited-answer disclosure rules before indexing, and uses only lexical
anchors with visible text or key overlap. No model callbacks or persistent
cache. It rebuilds the index on each call and rejects scopes over 10,000
rows or 100,000 reference pairs. Intended for small projects, not large
archives. No change to ordinary recall, ask, or writes.

## Prototype

[The planner](../src/teresis/witness.py) sits **after** one ordinary recall. No new model,
LLM call, database table or write hook. Unlike [score propagation](locomo_graph.md),
it spends slots on a specific chain of witnesses. It returns the ordered IDs,
the operator and the chain, not a generated answer.

1. Browse one exact scope at one read time. Index term postings, unique
   headings and short subject-led histories. Explicit `title` / `subject`
   metadata can substitute for a short first line or a leading name.
2. Use the first three of five results as anchors. To bind a timeline, find
   the latest record containing the focus terms. On its subject's timeline,
   take the latest other state on each side of that record. With a
   “before”/“after” landmark, take its latest occurrence and the adjacent
   state on the requested side instead. Either endpoint can anchor the join.
   Skip ambiguous orderings. Pack the chain first and fill from the baseline.
3. Otherwise, preserve the top three and search both directions of exact
   title references. A weaker alternative needs a shared non-query term
   occurring in 2 to √N rows and at least one query term absent from all
   three seeds. Rank pairs by (link strength + IDF of query terms newly
   covered relative to the seed) / one-based seed rank. A title gets
   log(1 + N), doubled for multiple words; a rare bridge gets log(1 + N/df).
   Allow two references from the winning seed, or one weak bridge. Fill
   remaining slots from the original ranking, never duplicating an ID.

The benchmark measures the planner in isolation, not the whole handoff API.
Its immutable fixtures use raw records (including dialogue episodes that
the project helper excludes), unfiltered recall anchors and optional vectors.
The timeline is an evidence heuristic, not a truth model: creation time may
not be event time, consecutive events may describe different attributes,
and short names can be ambiguous.

## Paired offline results

**All@5** counts questions with *every* annotated support in five IDs;
**any@5** counts at least one. Answer text, question category and gold
IDs never enter the planner. Every row below pairs the same recall
with and without the planner; wins and losses refer to all@5. No extra
context slots, no answer generation. **Fill** pads a short baseline with
newest visible rows as a control for simply returning more results.

| Model-free Teresis | N | All@5 base → joins | Fill | Wins / losses | Any@5 base → joins |
| --- | ---: | ---: | ---: | ---: | ---: |
| HotpotQA | 1,000 | 626 → 853 | 626 | 240 / 13 | 969 → 979 |
| MuSiQue | 2,417 | 523 → 745 | 523 | 261 / 39 | 2,196 → 2,220 |
| bAbI two supports | 1,000 | 401 → 921 | 556 | 520 / 0 | 985 → 1,000 |
| bAbI three supports | 1,000 | 30 → 889 | 41 | 859 / 0 | 836 → 1,000 |
| LoCoMo 5–9 | 776 | 437 → 434 | 437 | 2 / 5 | 531 → 529 |

HotpotQA bridge questions account for 220 of the 227 net additional
complete sets (482 → 702 of 807); comparison questions rose 144 → 151 of
193. The unchanged planner also improved MuSiQue: 422 → 600 of 1,252
two-support questions, 90 → 130 of 760 three-support, and only 11 → 15
of 405 four-support. It is **not** a reliable long-chain solver. MuSiQue
three-support any@5 fell 726 → 720 despite better complete-set recall.

The bAbI result measures **synthetic** ordered events, not real-world
belief revision. In LoCoMo, neither title nor timeline joins fired: only
the weaker residual operator fired (297 cases). Multi-hop complete sets
stayed 16/140 and temporal fell 89 → 88/165. **Don't enable this by
default for chat.** Speaker turns and implicit references remain a gap.

| Model-free run | Baseline p50 ms | Additional planner p50 / p95 ms | Snapshot build p50 ms |
| --- | ---: | ---: | ---: |
| HotpotQA | 18.14 | 1.10 / 4.71 | 334.16 |
| MuSiQue | 17.08 | 0.26 / 3.26 | 18.59 |
| bAbI combined | 1.77 | 0.06 / 0.11 | 1.71 |
| LoCoMo | 10.15 | 0.55 / 1.25 | 67.94 |

Build includes browsing and is separate from planning. It's paid once per
static corpus, **per question** for bAbI and MuSiQue. Build
percentiles are question-weighted. Concurrent CPU workloads make timings
indicative, not serving guarantees.

### Local encoder cross-check

The optional BGE-small configuration retains production's 50 ms deadline,
including lexical fallback. “Hybrid used” counts queries with a hybrid
explanation in the original top five. In particular, the LoCoMo run under
CPU contention was often **not** dense. Compare only within each row, not
across runs. Both arms share every fallback.

| BGE enabled | Hybrid used | All@5 base → joins | Fill | Wins / losses | Any@5 base → joins |
| --- | ---: | ---: | ---: | ---: | ---: |
| HotpotQA | 785/1,000 | 724 → 907 | 724 | 196 / 13 | 987 → 991 |
| bAbI two supports | 943/1,000 | 405 → 930 | 416 | 527 / 2 | 972 → 1,000 |
| bAbI three supports | 866/1,000 | 35 → 889 | 37 | 855 / 1 | 797 → 1,000 |
| LoCoMo 5–9 | 411/776 | 456 → 452 | 456 | 1 / 5 | 564 → 560 |

## Protocol and reproduction

The planner was frozen at `41f640b` against Teresis `d720bbd` after
development on bAbI training stories and LoCoMo 0–4. Allowing either
temporal endpoint avoids losing a chain when only the landmark ranks.
Weak bridges originally displaced too many dialogue turns, so they must
now cover a term missing from the leading group. No parameter sweep.
The tables show that frozen run. Subsequent code review fixed repeated
focus mentions, explicitly attributed titled events, reciprocal link
strength and spurious links between headings. Replaying the model-free
splits after these fixes gave 852 HotpotQA and 746 MuSiQue complete sets;
bAbI and LoCoMo totals did not change. Later review also prevented singleton
timelines from suppressing references. These are regression fixes, not
another held-out experiment.

- HotpotQA distractor validation, first 1,000 in file order, 20 pools of
  50 questions. Each pool uses the union of contexts (~500 documents),
  deduplicated by title, sorted by title and indexed at equal time.
  Score distinct support **titles**, not sentence IDs. This is a custom
  retrieval task, not an official QA score or full-Wikipedia retrieval.
- MuSiQue answerable development split, all supplied paragraphs per
  question, sorted by title and text at equal time. Score exact support
  paragraph IDs. Added as an independent transfer check after freezing.
- bAbI English QA2 and QA3 official test stories, separate DBs. Neither
  task had any exact (preceding assertions, question) matches between
  train and test; both splits still share templates and vocabulary. Ingest only
  preceding assertions with distinct event keys, not questions, answers or
  future events. Score exact support line numbers.
- LoCoMo conversations 5–9: existing production adapter's turn format,
  session metadata, categories 1–4 and exact evidence IDs. Held out for
  this experiment, not new to the project. No filtering by support count;
  12 questions require more than five turns and cannot score on all@5.

Stage the following under `.data/` before disconnecting. No fixture or
model files are checked in.

| File | Source | SHA-256 |
| --- | --- | --- |
| hotpot.parquet | [HotpotQA](https://huggingface.co/datasets/hotpotqa/hotpot_qa/resolve/1908d6afbbead072334abe2965f91bd2709910ab/distractor/validation-00000-of-00001.parquet) | `c20b638ca82b21d04fe12e14ff417ad05153d4d215a65de54497fca4e972f7c6` |
| musique.jsonl | [MuSiQue](https://huggingface.co/datasets/bdsaglam/musique/resolve/22873a405dd809893b22ada0b499299fb612d2df/musique_ans_v1.0_dev.jsonl) | `15fa63794d18a94ce12411aca6e2327e65b6e83b0b1490efab3f1962e48abf3b` |
| babi.tar.gz | [bAbI](https://s3.amazonaws.com/text-datasets/babi_tasks_1-20_v1-2.tar.gz) | `84f5296ab9a1ad0dc9464e08c491d65cd08830fca3acae9ab86f75e0fb81573c` |
| locomo10.json | [LoCoMo](locomo_hybrid.md#reproduce-offline) | `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4` |

Use Python 3.12 with PyArrow 21.0.0 for HotpotQA. For optional hybrid
runs, stage the [pinned local BGE-small encoder and packages](locomo_hybrid.md#reproduce-offline).
The runner checks that only loopback is visible. From the repository root:

```sh
unshare -Urn env PYTHONHASHSEED=0 HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 sh
for dataset in hotpot musique babi locomo; do
    python bench/witness_eval.py "$dataset"
done
for dataset in hotpot babi locomo; do
    python bench/witness_eval.py "$dataset" --hybrid
done
PYTHONPATH=src python -m unittest discover -s tests -p test_witness.py
```
