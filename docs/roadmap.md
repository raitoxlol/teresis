# Teresis roadmap after 0.9.0

28 December 2026 · Proposed order of work. Each row is a separately reversible change. The first priority is to let someone prove which fact their agent will use after they switch projects, correct a decision or restart.

## Where things stand

- [0.9.0](../CHANGELOG.md) keeps SQLite for existing installations. The [private journal](agent-engine.md) works in Hermes and Studio. [Experimental mmap](mmap-engine.md) has its own migration path. Sharing, capture and recovery differ across these paths. Keep automatic migration off.
- At revision 86a79485, [store.py](../src/teresis/store.py) has 4,888 lines spanning connection management, transactions, writes and retrieval. [mcp.py](../src/teresis/mcp.py) has 1,879 and [cli.py](../src/teresis/cli.py) has 1,449. Start with boundaries where an old and a new call can be compared on the same fixture. File size alone is a poor reason to move transaction ownership.
- [The release notes](../CHANGELOG.md) report 464 correct answers on 500 LongMemEval_s questions. Those questions informed tuning. Keep that result separate from held-out quality and from retrieval-only scores.
- [Discovery](discovery.md) is the weakest measured entry point. Developers can find the repository with a product-specific question. None of the unbranded searches surfaced it. Prioritize evidence readers can run and cite.

## Next two weeks

| Order | Work | Evidence required to finish |
|---|---|---|
| 1 | Publish one project separation example and consolidate site rendering. | Compare all 13 existing page graphs, exercise the copied example, check all 14 canonical links and remove one discovery link to see the check fail. |
| 2 | After deployment, check the public host, redirects, robots policy, sitemap and all guide URLs. | Save status, canonical and visible answer for each page from the public origin. Submit updated URLs only after they resolve. |
| 3 | Freeze small SQLite fixtures for corrections, inherited facts, forgotten facts, denied clients, conflicting revisions and restart. | Record IDs, scopes, current values, historical values and rejection behavior through Python, CLI and MCP on 0.9.0. Use invented data. |
| 4 | Repeat the [30 discovery questions](discovery.md) after recrawl. | Report 75 unbranded answers separately from 15 accuracy checks. Aim for explicit picks on two distinct questions in two successive runs. If search still misses the site, inspect indexing before writing more pages. |
| 5 | Repeat the published Hermes and three-launcher checks on the current package. | Verify untouched source notes, capture off, matching record IDs across processes and correction history. Keep the older evidence dated until replaced. |

## Following month

| Dependency | Work | Release gate |
|---|---|---|
| Fixtures | Move pure record validation out of MemoryStore first. Keep database writes and rollback in place. | Match accepted records, rejected inputs, exception types and stored bytes. Revert the extraction on any difference. |
| Fixtures | Separate MCP tool descriptions from dispatch, then isolate CLI argument parsing in a different change. | Compare tool schemas and CLI help, output, exit codes and grants. Replay all six fixtures against both versions. |
| Fixtures | Give doctor a read-only explanation of the active file, engine, profile, inherited scopes and capture setting. | Test a fresh profile, an existing database pin and a private journal. Show no memory contents by default. |
| Doctor | Add a guided two-client setup check that shows the first mismatch. | A tester can distinguish wrong file, wrong scope, missing permission and stale session, then remove the test record. |
| Discovery results | Add a short decision guide for built-in Hermes notes versus local fact history. | Cite a reproducible correction and a case where plain notes suffice. Check for incorrect capture and cost claims in branded answers. |
| Install checks | Align public package, marketplace and MCP listings where versions differ. | Verify each listing against its own released artifact. Leave reviewed older versions labeled until accepted upstream. |

## Following quarter

| Track | Experiment | Decision rule |
|---|---|---|
| Recovery | Rehearse SQLite backup, dry-run migration, journal verification and rollback on disposable copies. | Keep originals readable. Account for every copied, skipped and unsupported record before expanding migration. |
| Recall | Freeze a new evaluation set before tuning. Include ambiguous speakers, changed facts, abstentions and sibling projects. | Publish answer accuracy, stale answers, wrong-scope answers, citations and tokens by engine. Block promotion on any confidential scope leak. |
| Performance | Measure cold open, warm recall and a single correction at three corpus sizes. | Report p50, p95, peak memory and disk by machine, separate from builds. Investigate regressions over 10% on repeat runs. |
| Studio | Show the saved source, revision and subsequent correction together. | In a usability trial, a reader can explain why the current answer changed and what remains after Forget. |
| Sync | Exercise interrupted transfers, duplicate imports and divergent edits offline. | Replaying the same bundle produces no new edits. Conflicts are visible and recoverable before scheduling sync. |
| Distribution | Offer a self-contained, independently runnable integration example to relevant maintainers. | Track accepted references and citations separately from visits. Seek approval before outreach. |

Review monthly. Keep SQLite as the default until recovery, permissions, capture and cross-client behavior are demonstrated for an alternative. Stop a refactor at the first unexplained output difference. Keep storage format changes separate from cleanup so reverting code never requires undoing a migration.
