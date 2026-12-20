# Can a coding agent find the right source file in the right checkout?

Frozen before writing the candidate or scoring any queries. Use every row of
[SWE-bench Verified](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified/tree/c104f840cc67f8b6eec6f759ebc8b2693d585d4a).
The unit is one real issue at its specified base commit. No model, generated
queries, hand-picked projects, retries on misses or issue-specific tuning.

* Index every tracked regular Python file at the base, including tests, with
  the path followed by the source. Use the whole problem statement verbatim
  as query. Never index a solution, hint or test patch. Score only after
  retrieval, against old paths from diff headers in the solution patch.
  Include new files by their new path and non-Python changes in the denominator.
  Report any path at 1 and 5, all paths at 5, per project and pooled. A miss
  stays a miss. Fixes may touch incidental files or have other valid solutions.
* Process projects independently, in order of issue creation within a project
  (break ties by instance ID). One snapshot per issue. Query the latest as
  it arrives, then revisit them in reverse after indexing the entire project.
  The second pass must return the same IDs and scores despite future text.
  No document frequencies or lengths from other snapshots may affect ranking.
* Compare with an incremental in-memory SQLite FTS5 table updated to the exact
  same checkout. Match ASCII alphanumeric tokenization, one occurrence per
  distinct query term, OR query, default BM25 and stable document ID ties.
  Report ranking differences. Neither index is durable. Measure index updates
  and top-five retrieval separately, including the same Python boundary,
  excluding Git, dataset IO and grading. Report latency distributions, total
  update time and peak process RSS. No inference about persisted write speeds.
* Independently test forks, deletes, reverts, out-of-order reads and arbitrary
  edits against a rebuilt reference. A future result or a changed past score
  is a correctness failure regardless of speed.

This is file localization, not SWE-bench resolve rate. It measures a real tool
step, not long-running agent behavior, natural-language memory, or whether a
patch passes tests. Treat these cases as exposed after this run. Future
ranking changes need fresh evaluation data.
