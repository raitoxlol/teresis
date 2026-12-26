# Can an agent rely on a chain of records?

Test this separately from answering questions in English. A project
declares which record keys report each relation for each subject. An
answer requires every declared record to exist and report one identical
value at the same revision. That value becomes the next subject. Return
every supporting ID including the declarations themselves. No majority
vote, fallback to stale data, inferred links or consulting search results.

A declaration is itself an ordinary versioned journal record. Adding a
new source changes the declaration. An agent that lists the complete
proof as inputs to a saved conclusion uses the existing invalidation and
correction machinery even when **only the source list changed**. A source
outside the declared set is outside the claim. This is a trust decision
by the project. Agreement alone cannot establish real-world truth.

## Independent integration test

Given a binary package, which source descriptor could a build agent use
for both amd64 and arm64? Import all records in Debian unstable main
at 00:00 UTC on 1 and 8 February 2025 from the
[archive](https://snapshot.debian.org/). Use both binary indexes and
the matching source index. Read the source name and version following
[Debian's field definitions](https://www.debian.org/doc/debian-policy/ch-controlfields.html#source).
Keep all distinct reports, including multiple versions. If a platform
or the descriptor is absent, say so. If releases differ, report the
disagreement. Otherwise follow the release to the .dsc path. The test
only reads metadata. It does not fetch, run or verify package contents.

Import the first snapshot, checkpoint, close and reopen. Apply the
second as additions, edits and deletions. Compare both revisions with
SQL over the input records. Query the union of binary names available
in either architecture at each date. Include missing and disputed cases.
Compare native traversal with separate reads of the same keys at a
pinned revision using the same file, checks and complete proofs. Alternate
order across questions. Report times for the reads and source updates
separately. Repeat correctness checks after compaction, including the
retained first view. These are generated questions about real records.
Never include them in natural language answer rates.
