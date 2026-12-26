# Can a returning agent safely skip work?

A build agent follows the same projects every day. Which answers need
another look after a new import? Track **every** binary known on 1
February, including unresolved and disputed cases. The first and last
snapshots are already public in [the single-lookup test](paths.md).
Record this plan before implementing the incremental path. Add every
intervening 00:00 UTC snapshot through 8 February 2025. No looking ahead
to choose which subjects to track. Do not drop a package if it disappears.
Treat disappearance as a missing declaration.

The system under test is an in-memory collection of standing questions.
Compare these two ways to get the **same** new state at each revision.

* Run every question again in one native call.
* Start from the previous result. Recompute a question if any of its
  evidence changed. Missing records that later appear count too.

An edit with identical text but a new ID counts. So does an edit to the
set of sources. An unresolved question only depends on the records visited
through its first failed step. Compare endpoint revisions. This is not
an event stream. No claim about temporary changes in between.

## Checks and costs

On every date compare every outcome with SQL on the package fields and
with single native lookups. Independently compare complete steps, source
IDs and report values at successive snapshots. Require the exact same
set of changes, including changed evidence with an unchanged answer.
An omitted change or an extra change fails the run. Test a direct jump
from the first to last retained revision after compaction.

Use one journal and keep writes, durability, read locks and validation
enabled. Close and reopen after import. Include initial construction.
Alternate order on three passes per date. Measure the native operations
and the cost through materializing **all** answers in Python, even on
the incremental side. Also report reading just the changes. Include peak
resident memory. Report any slowdowns. Compare a mass replacement as a
separate stress case by reissuing the last import with the same values
under fresh IDs. Keep that outside the daily figures. Do not add this
workload to the English answer counts.

Retain the feature only if every correctness check passes and refreshing
all answers is faster than rebuilding on most real updates. There is no
fixed target speedup. Do not choose an algorithm using these timings.
