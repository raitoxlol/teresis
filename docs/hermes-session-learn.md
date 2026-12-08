# Learning at the end of a Hermes session

When Hermes ends a session, Teresis uses its local rules to extract durable
preferences, facts, decisions, and procedures from human user messages. The
pass uses the same human trust gate as turn capture. It redacts secrets and
skips wrappers, injected context, and detected threats. Subagents, cron jobs,
and flush contexts stay read-only.

The pass skips claim extraction for turns already handled by `auto_extract` in
that session. Repeated observations are recorded once per session. A correction
can still contribute to a lesson even when its turn already went through
`auto_extract`.

Teresis queues a correction when its wording has a correction cue or it revises
a recognized slot, such as a project's server port. If the same normalized
correction recurs in two distinct sessions before the candidate expires, its
intended kind becomes `lesson`. The candidate records the session IDs in
`meta.seen`. Review a suggestion before deciding whether to keep it.

This pass is on by default. It writes only to the review queue and uses no
embeddings. A strong marker such as “I prefer” and repeated sightings both stay
in quarantine. To turn the pass off, set `learn_on_session_end: false` under
`plugins.teresis` in your Hermes profile's `config.yaml`.

To try it, say “Actually, my editor is Helix, not Vim” in two separate primary
Hermes sessions. End each session, then run `teresis review list --db PATH`
with the profile's Teresis database path. Use `teresis review promote ID --db PATH`
or `teresis review reject ID --db PATH` to act on the proposal.
