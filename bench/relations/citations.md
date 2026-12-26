# Can a fact point back into an ordinary note?

Most notes contain more than the value we want to remember. Let the
caller select **the exact words** from a document or a returned excerpt.
The engine must reject invented words and ambiguous positions. The
value may come from a different byte offset on each source. Store its
location, pin the record IDs and verify the bytes on lookup. All the
same rules about agreement, branches and revisions apply. Replacing
a source must retire a pinned citation even if the words survive.
Do not guess what a quote means or move it to the new record.

## An independent check on real messages

Use all the utterances from [LoCoMo10](https://github.com/snap-research/locomo).
This is public development data. Ignore questions, labels and pictures.
Suppose an importer knows who spoke each line. Render each speaker name,
a colon, a space and the supplied message. Declare the speaker from the
exact name in that stored line. Independently compare every result with
the speaker field, offsets with the original bytes, and the inputs with
the import IDs. Also test a word near the end of each message where an
eligible single-line word exists. Use an explicit byte offset. Retain
the empty cases in the report.

Can citations survive restart and reject stale evidence? Change the text
of every source in turn in groups, leaving the attributed speaker intact.
Check every decision against the changed keys at each revision. Reissue
all citations against the replacements and check that every decision
returns. Compact, reopen and check all three states. Include a dependent
conclusion and its correction. Check refusal on missing, conflicting,
invented and ambiguous quotes in isolated unit tests.

These are mechanical tests of a supplied attribution. They cannot show
that Teresis can work out who said something from free text. Give them
no credit on the question-answering tests. Do not change search or any
experimental reader.
