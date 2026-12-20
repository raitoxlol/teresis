# Follow-up protocol

Freeze before implementing changes or grading. From b60f860 take every
non-merge commit with subject starting with fix (case insensitive), exactly
one top-level src/teresis Python module and one tests/test_*.py, excluding
all six earlier pilot cases. [Five cases](multistep_tasks.txt) remain.
Include a case if its child test file fails on the parent and passes on the
reference. Report all exclusions. The module path, subject and failing test
output simulate a maintainer's report. No reference edits in prompts.

Index the parent module in numbered 24-line windows. Compare expanded text,
vector and their existing equal reciprocal rank fusion at five against lines
changed in the parent. Use local all-minilm. Insertions count at the preceding
line. Record any overlap and individual rankings. No reranker fitting.

Run two repair arms, alternating order by task. Expanded text versus expanded
text plus the local embedding. Same qwen2.5:3b, seed 7, temperature zero,
4096 context and 160 output tokens per call, at most two turns of 90 seconds
each. Provide five hits and up to 3000 characters of numbered source per
turn. Let the model choose a line edit and a follow-up search. Execute
applicable edits against the changed test file in Bubblewrap. Feed back
errors or test results and search again on the edited module. Stop on a
passing test file or timeout. No best-of reruns. This is a short controlled
repair loop, with known paths and potential training overlap.

Compare recovery at 50k and 250k using identical checkpointed data and
normal durability on disk. Report median of three warm opens in separate
processes, peak RSS, file bytes and verify query results on historical and
current views. Include the cost of creating new checkpoints. Exercise
retention under repeated updates, restart, outstanding reads, forks and
concurrent handles. Preserve existing defaults unless explicitly enabled.
