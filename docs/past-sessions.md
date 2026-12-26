# Past sessions

Teresis can search the coding sessions already on this machine.
`teresis sessions sync` reads Claude Code and Codex transcripts and the Hermes
`state.db` files (`~/.hermes/state.db` and `~/.hermes/profiles/*/state.db`) and
indexes them into the same memory file your agent already uses. After that
first sync, the `memory_sessions` tool and the Studio Sessions page pick up new
sessions by themselves, at most once a minute. The CLI read commands never
write, so run `teresis sessions sync` again before a CLI search if you need the
newest messages. The agent searches past sessions with `memory_sessions` and
opens the conversation around any hit. Works with Hermes Agent; also works
with Claude Code, Codex and Cursor through MCP.

## Pick up work in another agent

You open a new agent in the same project and type “continue”. The last
session contains a request and dozens of progress messages. Give the agent
the last request and the final reply together, even if one is many turns
away from the other.

```sh
teresis sessions recall --project "$PWD"
```

Use the exact working directory recorded in the session. The agent can call
`memory_sessions` with `{"op":"recall","project":"/work/atlas"}` over MCP,
Hermes or HTTP. No saved goal, checkpoint or written handoff is required.
Teresis takes the most recent exchange from each matching session before
going back one more exchange. A request interrupted before the reply is
still visible. It cannot tell whether an agent actually finished a task.

If you know the topic, add it to the same call.

```sh
teresis sessions recall "Which database should handle invoices?" --project "$PWD"
```

For example, Claude Code replied “Postgres. See OPS-842.” You later changed
the choice in Codex without mentioning invoices again. Here is what the next
agent can read in one call.

```text
session://claude-code/source#0 · 2026-01-01T12:00:00Z · user · match
> Which database should handle invoices?

session://claude-code/source#1 · 2026-01-01T12:00:01Z · assistant · reply
> Postgres. See OPS-842.

session://codex/later#0 · 2026-01-02T12:00:00Z · user · later mention of OPS-842
> OPS-842 changed again.

session://codex/later#1 · 2026-01-02T12:00:01Z · assistant · reply
> Use SQLite for offline support.
```

Open a quote with `teresis sessions show "session://codex/later#1"`.
A later mention might be a proposal, a question or an abandoned experiment.
Check the record before acting. Recall never updates a saved fact.
`memory_ask` still only gives a count and a hint when saved memory has no answer.

When a search finds an assistant's confirmation after several progress
messages, recall also looks back for the user's request. If a time filter
excludes that request or a deleted message leaves a gap, recall won't pair
the confirmation with an older request.

- With a query, recall ranks text matches and adjacent messages. Without a
  project it can report direct hits across all readable projects. Pass
  `--project` to keep every hit in one directory. Ordinary `search` still
  accepts a substring.
- Ticket IDs and relative file paths like `src/io/write.py` in visible
  excerpts can lead to up to three later mentions in other sessions.
  For example, a ticket in Claude Code may lead to a file path in Codex
  and then to a corrected decision in Hermes. Each hop needs the same known
  working directory, a later timestamp and an exact reference. Teresis
  tries up to 12 references, checking up to 48 recent index matches per
  reference. It never opens the files. Each additional message uses one slot.
  The limits apply across the whole chain. Several newer sessions repeating
  the ticket can crowd out an older decision. Ticket chains take priority
  over file references, which are checked after direct matches. Two full
  decision chains may need more than the default eight messages.
  If that happens, set `--until` to the time of the first repeat and try again.
- Use `--since`, `--until`, `--harness` or `--client` to narrow the results.
  The same filters and grants apply to replies and later mentions.
- The defaults are eight messages and 1,200 estimated tokens of rendered
  text, including citations. Use `--limit` and `--budget` or the tool's
  `limit` and `budget_tokens`. Excerpts are at most 600 characters. An
  ellipsis marks omitted text. JSON also carries metadata outside the
  text budget.

### Read more evidence

If a question spans several sessions, start with a normal recall query.
When more quotes are available, the reply ends with `[next_cursor=…]`.
JSON returns the same value in `next_cursor`. Pass that value back as
`cursor` with the same query, filters, limit and budget. The CLI accepts
`--cursor`.

```sh
query="Which storage engine did we choose?"
teresis sessions recall "$query" --project "$PWD" --json
# Use the next_cursor from that response.
teresis sessions recall "$query" --project "$PWD" --json --cursor "<next_cursor>"
```

Each page has its own quote and token limits, including the cursor in the
text. If only part of an excerpt would fit at the end of a page, Teresis
saves it for the next page so the cut cannot hide a ticket or decision.
The second page widens the initial pool from 48 to 192 matching messages.
When the first search has no matches or you request more evidence, recall
also tries irregular verb forms such as “chose” and “chosen”. It returns
each reference once across up to eight pages. A page can end on a question
or a ticket. Continue to get its reply or the later decision, even if it
uses different words.
The three-link and twelve-lookup limits apply across all pages of the query.
Stop when the evidence is sufficient or the response has no `next_cursor`.

Each call rechecks access and reconstructs the pages already read. If a
previous page or the filters changed, restart without the cursor. The
response reports `status: changed` and contains no quotes. Project resume
without a query has no continuation.

[Reproduce the retrieval and latency measurements](../bench/session_recall.md).

## Try it

```console
$ teresis sessions sync
claude-code: 1 files, 1 sessions, 2 messages added
codex: 1 files, 1 sessions, 2 messages added
hermes: 1 files, 1 sessions, 2 messages added
total: 6 messages indexed

$ teresis sessions search "tide glyphs"
2026-01-11T08:01:00Z · codex · ferry-guide
Should the index use tide glyphs?
session://codex/c9#0

$ teresis sessions show "session://codex/c9#1" --before 1 --after 0
codex · /work/ferry-guide · Should the index use tide glyphs?
session://codex/c9
#0 user 2026-01-11T08:01:00Z
Should the index use tide glyphs?
#1 assistant 2026-01-11T08:02:00Z
Yes, we settled on tide glyphs for the ferry index.

$ teresis sessions list
2026-01-11T08:02:00Z · codex · ferry-guide · 2 msgs  Should the index use tide glyphs?
session://codex/c9
2026-01-11T02:53:22Z · hermes · ferry-guide · 2 msgs  Tide table session
session://hermes/h7
2026-01-10T09:01:00Z · claude-code · ferry-guide · 2 msgs  Plan the ferry guide tide chapter
session://claude-code/f4a1
```

Sync skips unchanged files and reads new messages as they arrive. A ref like
`session://codex/c9#1` names one message inside one session. Message numbers
can have gaps after a deletion. Opening a removed message returns an error.

![Teresis Studio's Sessions page showing a hit in an old Claude Code conversation](img/past-sessions.png)

`teresis ui` has the same page under **Sessions** — search, then open the
conversation around a hit. The button in that page runs the same sync.

## What is kept and what is skipped

Kept: what you typed and what the assistant replied.
Skipped: tool calls and their output, hidden instructions, injected context
blocks, side chains and reasoning. Stored text is capped per message and runs
through the same secret redaction as saved memories.

## Privacy and grants

Nothing leaves the machine and the transcript files are never modified.
Reading a Hermes database may leave `state.db-wal` and `state.db-shm` side
files next to it. The database itself is never changed.
The owner reads everything. A named client sees nothing until you grant it:

```bash
teresis clients grant <id> sessions          # all three harnesses
teresis clients grant <id> sessions/codex    # codex only
```

Grants are read fresh per call, so a revoke applies to the next call.
`teresis sessions forget --harness claude-code` removes indexed sessions and
stops automatic refresh for that harness. Sync and forget are owner-only.

## When you delete a conversation

The next successful sync or automatic refresh removes deleted Hermes sessions,
deleted messages and rewound turns from the index. Compacted originals still
count as history. For Claude Code and Codex, Teresis removes a missing transcript
when it can still scan the folder that held it. Moving a Codex rollout to
`archived_sessions` keeps the conversation searchable. A shorter transcript is
checked again for removed messages.

Only the homes and harnesses you sync are checked. If a folder or Hermes
database is unavailable, or a scan fails, earlier results can remain visible.
CLI reads use the last sync. Restoring a source can make its messages
searchable again.

To remove a session from the index immediately, run
`teresis sessions forget --session <id>`. Teresis keeps a bookmark so only
later messages are eligible. If the source is offline when you forget it, the
first readable sync sets the cutoff. A rewrite that shifts the bookmark can
also move the cutoff forward. In either case some new messages may be skipped.
For removed citations, Teresis keeps a hash of the session ID and the next
message number so a new message won't take an old citation.

When Hermes provides a message UID, the index keeps a hash of that ID.
A session forget records those hashes so that a copied turn in a branch
stays hidden after the original disappears. Resetting the entire Hermes
index with `forget --harness hermes` also clears those bookmarks. If you
opt in again, Teresis can read the original transcripts again. Without
a stable UID, Teresis cannot identify copies in unrelated sessions.

Older indexes kept no separate forget bookmark after a later append. On
upgrade, Teresis looks for the first retained turn even if Hermes has
renumbered the rows. Earlier dialogue missing from the index stays hidden.
This can include a branch's inherited turns if the parent later disappears.
Teresis cannot recover IDs that were never indexed if the source is already gone.

## Limits

Recall needs matching words or a project directory. It uses no embeddings.
Sync checks file size and modification time. When a file grows, it verifies
the previously indexed bytes before reading the new lines. For Hermes
it checks row IDs, content lengths and message metadata. Edits in place that leave these checks
unchanged can go undetected. Only Claude Code, Codex and Hermes sessions are read.
The Studio demo works on invented sample sessions and never reads real files.
