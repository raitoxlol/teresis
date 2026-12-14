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

Sync is incremental: a second run adds only new messages. A ref like
`session://codex/c9#1` names one message inside one session.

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
files next to it; the database itself is never changed.
The owner reads everything. A named client sees nothing until you grant it:

```bash
teresis clients grant <id> sessions          # all three harnesses
teresis clients grant <id> sessions/codex    # codex only
```

Grants are read fresh per call, so a revoke applies to the next call.
`teresis sessions forget --harness claude-code` removes indexed sessions and
stops reading that harness. `forget --session <id>` removes a session's messages
and keeps a bookmark, so it stays gone; only transcript text written after the
forget is indexed on later syncs. Sync and forget are owner-only.

## Limits

Keyword search only — no embeddings, so wording matters. An indexed message
stays searchable when its transcript is later deleted or a Hermes turn is
rewound, until you `forget` it. A Claude Code or Codex transcript that got
shorter is indexed again from the start on the next sync. Only Claude Code, Codex and Hermes sessions are read.
The Studio demo works on invented sample sessions and never reads real files.
