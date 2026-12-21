# Past sessions

Use **Ask** for a saved fact. Use **Sessions** to see what people actually said,
including ideas they later dropped. Finding a quote leaves your saved facts alone.

Try `teresis ui --demo` to explore fictional chats first. In **Ask**, choose
**Where do we meet?** In **Sessions**, choose **Search for “Friday”**.
Open the result to see why the group moved the meeting to Saturday.

## Choose what to index

Indexing copies messages and replies into the SQLite database you select.
Anyone who can read the file can read those copies. Choose a database and the
apps to include before you start. **Every project in the selected apps is in scope.**
The `--project` option filters results when you search.

To start with Hermes Agent alone in the CLI's database, run

```sh
teresis sessions sync --only hermes
teresis sessions list
```

Hermes normally has a separate file for each profile. To search from that profile,
use the database path shown by `teresis doctor --proof`. Add `--db /path/to/memory.db`
to both commands above and any later commands. Choosing one destination database
still reads **all** standard Hermes profiles under the home directory you scan.

| Source | What Teresis reads |
| --- | --- |
| `hermes` | `~/.hermes/state.db` and `~/.hermes/profiles/*/state.db` |
| `claude-code` | Conversation files under `~/.claude/projects/` |
| `codex` | Conversation files under `~/.codex/sessions/` and `~/.codex/archived_sessions/` |

- Use `--only hermes,codex` for two apps. Omitting `--only` or clicking
  **Index all three** in Studio scans all three. Use `--home` to change the home
  directory to scan.
- Studio's Sessions page and the `memory_sessions` tool can pick up new chats
  when used, at most once a minute per process and database. They remember
  all sources you have indexed. A later `--only` limits that scan but keeps
  earlier sources enabled. [Remove a source](#privacy-and-grants) to stop refreshing it.
- CLI searches use the saved copy. Repeat the same sync command for fresh
  results. If you have no matching project, try `teresis sessions list` or
  `teresis sessions search "invoice"`. Some chats have no project directory.

## Pick up work in another agent

Run this in the directory where you worked. You get recent requests and replies
together, even when progress updates came between them.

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

- With a query, recall ranks text matches and adjacent messages. Without a
  project it can report direct hits across all readable projects. Pass
  `--project` to keep every hit in one directory. Ordinary `search` still
  accepts a substring.
- Ticket IDs and relative file paths like `src/io/write.py` in visible
  excerpts can lead to up to three later mentions in other sessions. This requires the same known
  working directory, a later timestamp and an exact reference. Teresis
  tries up to 12 references, checking up to 48 recent index matches per
  reference. It never opens the files. Each additional message uses one slot.
  Three newer sessions repeating the ticket can crowd out an older decision.
  If that happens, set `--until` to the time of the first repeat and try again.
- Use `--since`, `--until`, `--harness` or `--client` to narrow the results.
  The same filters and grants apply to replies and later mentions.
- The defaults are eight messages and 1,200 estimated tokens of rendered
  text, including citations. Use `--limit` and `--budget` or the tool's
  `limit` and `budget_tokens`. Excerpts are at most 600 characters. An
  ellipsis marks omitted text. JSON also carries metadata outside the
  text budget.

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

A second sync usually adds only new messages. A reference like
`session://codex/c9#1` names one message inside one session.

![Teresis Studio's Sessions page showing a hit in an old Claude Code conversation](img/past-sessions.png)

In `teresis ui`, choose **Sessions** and search for part of a message. Open a
result to read the surrounding conversation. **Copy reference** gives you a
link to the indexed message. Session search spans all indexed projects.

## What is kept and what is skipped

Teresis keeps user messages and assistant replies. It skips tool calls, tool
output, hidden instructions, injected context blocks, side chains and reasoning.
It limits the text per message and masks recognized secret patterns. A message
can still contain sensitive information.

## Privacy and grants

Indexing runs locally and leaves the original conversations in place. Reading
a Hermes database may create `state.db-wal` and `state.db-shm` files beside it.
An agent using a remote model may send retrieved text to that model.

The owner can read every indexed conversation. A named client needs a grant
for the app you want it to search. Replace `reviewer` with its client ID.

```bash
teresis clients grant reviewer sessions/hermes
```

To grant access to **all three apps**, use `teresis clients grant reviewer sessions`.
Grants apply to every project in the selected apps. A revoke takes effect on
the next call. A project filter limits results and provides no access control.

### Remove indexed conversations

Only the owner can sync or forget sessions. These commands change the Teresis
copy. Your original chats stay in place.

| To remove… | Run |
| --- | --- |
| One conversation up to now | `teresis sessions forget --session ID` |
| All Hermes copies and stop refreshing Hermes | `teresis sessions forget --harness hermes` |
| All indexed conversations and stop automatic refresh | `teresis sessions forget --all` |

For one conversation, Teresis keeps its place so it can add later messages.
After removing an app or clearing the index, another sync that includes the
app can copy its conversations again.

## Limits

Recall needs matching words or a project directory. It uses no embeddings. An indexed message
stays searchable when its transcript is later deleted or a Hermes turn is
rewound, until you `forget` it. A Claude Code or Codex transcript that got
shorter is indexed again from the start on the next sync. Only Claude Code, Codex and Hermes sessions are read.
The Studio demo works on invented sample sessions and never reads real files.
