# Can the next agent recover the exchange?

An invoice question in Claude Code gets the answer “Postgres. See OPS-842.”
A later Codex conversation changes OPS-842 to SQLite without mentioning
invoices. The [packaged agent test](../scripts/check_sessions.py) runs two
real MCP processes, syncs both transcripts and checks what arrives at the
receiver. One call to `memory_sessions` with `op=recall` returns all four
message references. With access to Claude Code alone, it returns only the
first exchange. The test repeats that check after revocation.

## What changed after #110

The next agent can follow a ticket into a second session, pick up a file
path there and find the owner's changed brief in a third session. Each
additional lookup needs an exact reference in a displayed excerpt. All
hops share the original three-link, twelve-lookup and text limits.
[The handoff test](agent_completion.md) measures edits after this kind
of interruption.

In conversations with adjacent speaker labels, recall gives more weight
to the named speaker's answers. Replies that just address someone else
get less weight. When a speaker also makes statements in the selected
window, their questions and answers compete for slots independently. This helps
when the evidence spans multiple discussions and repeating the question
would cost an answer. Unlabelled coding sessions keep request and reply
pairing.

### Paired results

The [previous ranks](results/session-recall-3aa40d4.json.gz) and
[candidate ranks](results/session-recall-candidate.json.gz) contain
per-question source IDs and timings. Both runs used the unchanged
[scorer](session_recall.py) on the same machine.

| Every required source in ten | After #110 | Candidate | Gained | Lost |
| --- | ---: | ---: | ---: | ---: |
| Multi-hop, 282 questions | 53 | 71 | 18 | 0 |
| Multi-hop at matched length | 39 | 45 | 8 | 2 |
| All 1,536 questions | 1,008 | 1,029 | 52 | 31 |
| All at matched length | 915 | 920 | 45 | 40 |

Of the 239 multi-hop questions in histories 2–9, complete evidence rose
from 45 to 58. Across all 1,305 questions there it rose from 850 to 862.
We explored ranking rules on the first two histories, then
rechecked all histories after fixing regressions in short labelled exchanges.
The public corpus has been used before. Its messages have no project or time data, so these
gains measure dialogue ranking alone. The project links are tested separately.

At the default budget all 1,029 successes included the full gold turns.
The median reply grew from 2,257 to 2,310 characters. Median latency
went from 6.40 to 7.04 ms. At matched length the new result had 817
successes with full turns, up from 794. On multi-hop questions at that
length, 45 included every turn in full, up from 34. An excerpt that
would be cut short at a page break now waits for the next call. This
can leave space unused, especially at small budgets.

Some previously successful questions lost evidence, and 211 multi-hop
questions still lack a source on the first page. On 20,000 synthetic
messages median recall time went from 51.47 to 42.14 ms. Timings vary
between runs. The rendered text now includes a cursor when more quotes
are available.

### Following a cursor

Some questions need more sources than one reply can hold. I repeated each
of the 282 multi-hop queries with its returned `next_cursor`, stopping when
the tool provided no cursor or after eight pages. Each call allowed ten
quotes and 1,200 estimated tokens. The first page had the same source IDs,
full turns and text length as the one-call run above.

| Maximum calls | Every required source | All required quotes in full | Median total characters |
| ---: | ---: | ---: | ---: |
| 1 | 71 | 71 | 2,361.5 |
| 2 | 88 | 88 | 4,677 |
| 4 | 109 | 109 | 9,160 |
| 8 | 125 | 125 | 17,502.5 |

Following cursors recovered 54 additional questions at a higher reading
cost. The one-call score remains 71. The [page benchmark](session_recall_pages.py)
checks for repeated quotes and counts the rendered text across calls.
It follows every available page up to each cap without consulting the
answer labels to decide when to stop.

## Evidence retrieval at #110

I ran [the benchmark](session_recall.py) against the past-session tools
on [LoCoMo](https://github.com/snap-research/locomo). The unit is one
question. “All” requires **every** labeled turn reference in the first ten
messages. “Full turns” is stricter. The returned excerpts must also contain
each of those messages in full after whitespace normalization.

| Tool | All | Full turns | At least one in five | All on multi-hop questions |
| --- | ---: | ---: | ---: | ---: |
| Keyword search | 709 | 409 | 840 | 29 |
| Recall capped to the length of each search reply | 915 | 794 | 1,033 | 39 |
| Recall with its 1,200-token budget | 1,008 | 1,008 | 1,095 | 53 |
| Questions | 1,536 | 1,536 | 1,536 | 282 |

At matched length, 245 questions gained complete evidence and 39 lost it.
The net change was positive in each of the ten histories.
The default budget gained 309 and lost 10. On histories 2–9 alone, search
found all the references for 600 of 1,305 questions. Matched recall found
774 and default recall found 850. The first two histories were used during
development. These are public histories used in previous experiments.

Each conversation has its own disposable database. We import one session
per original session and one message per turn, retaining the speaker label
and image caption. We use a single harness label and omit project paths
and timestamps. That isolates adjacent-turn ranking from project links and
recency. Category 5 has no answer target and four category 3 questions have
no evidence labels. Neither enters these counts. Questions and labels
never enter the transcript index.

All three runs use the same messages and allow up to ten references.
Search takes at most two hits from a session and prefers messages containing
all query terms. Recall lets several turns from one exchange compete and
can return replies with no matching words. The matched run caps the entire
rendered reply, including citations, at the previous search reply's length
rounded down to a multiple of four characters. It does not count the JSON
metadata separately returned to tool clients.

This measures evidence delivery from the **past-session index**. It does
not test saved-fact recall, generated answers, or a competing provider.
Most multi-hop questions still lack at least one source. The [earlier
transcript experiment](dialogue_context.md) uses a different ingestion
path and ranking baseline.

## Search latency

On 20,000 synthetic messages, median search time dropped from 196.06 ms
on `312ac85` to 29.51 ms on `cb72bb6`. The 95th percentile moved from
210.80 to 36.45 ms. The rendered replies had the same SHA-256 digest.
All 1,536 public search rankings also agreed across those revisions.

The workload deliberately repeats words and creates many ties with newer
timestamps. Formatting excerpts only after ranking saves the most there.
Each measured run has 30 calls after three warmups. The richer recall
operation took 33.97 ms at the median on that workload. The smaller
LoCoMo histories showed no search speedup. Search medians were 2.35 ms
before and 2.90 ms after, and default recall took 4.50 ms. These are
single-machine timings with Python 3.14 and SQLite 3.54.0. They include
the in-process tool call and exclude transcript sync and model time.

## Reproduce

From the repository root, use a fresh directory and the same Python
interpreter for both revisions. The script checks the public input digest
and can write per-question rankings without copying transcript text.

```sh
work=$(mktemp -d)
curl -fsSL https://raw.githubusercontent.com/snap-research/locomo/main/data/locomo10.json -o "$work/locomo10.json"
git archive 3aa40d4 src | tar -xf - -C "$work"
PYTHONPATH="$work/src" python3 bench/session_recall.py --scale --data "$work/locomo10.json" --out "$work/before.json"
PYTHONPATH=src python3 bench/session_recall.py --scale --data "$work/locomo10.json" --out "$work/after.json"
PYTHONPATH=src python3 -m bench.session_recall_pages --data "$work/locomo10.json" --out "$work/pages.json"
PYTHONPATH=src python3 -m unittest tests.test_session_recall tests.test_past_sessions
PYTHONPATH="$PWD/src" python3 scripts/check_sessions.py
```

Use `--split dev` for the first two histories or `--split confirm` for
histories 2–9. Use `--scale` alone to run without downloading a dataset.
