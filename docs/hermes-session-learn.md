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

This pass is off by default. Turn it on with `learn_on_session_end: true` under
`plugins.teresis` in your Hermes profile's `config.yaml`
(`hermes config set plugins.teresis.learn_on_session_end true`). It writes only
to the review queue and uses no embeddings. A strong marker such as “I prefer”
and repeated sightings both stay in quarantine.

Known limit: with `teresis sync` between several machines, a peer that promoted
a candidate automatically before it received the review-only mark can keep that
row, and a stale peer's refused automatic promotion can hide a genuine review by
timestamp. Also, with sync alone (no `auto_extract`), a peer that edits or pins
its still-quarantined copy after another peer approved it can send the approved
row back to quarantine on the next sync (newest write wins). A fix is tracked in
issue #98.

To try it, say “Actually, my editor is Helix, not Vim” in two separate primary
Hermes sessions. End each session, then run `teresis review list --db PATH`
with the profile's Teresis database path. Use `teresis review promote ID --db PATH`
or `teresis review reject ID --db PATH` to act on the proposal.

## Approval and embeddings

A learned candidate has no vector. Approving it, including with the standalone `teresis review promote ID --db PATH` and no embedder, queues it for the Hermes profile that learned it. That profile embeds it on its next start when it has an embedder configured, with no manual backfill. Approval, the queue entry and any supersession are written together. Approving again adds nothing.

Who can see what:

- **Queue.** Only the owning profile reads its queue. A sibling sharing the database never embeds the owner's rows.
- **Profile rows** (`hermes/<identity>`, e.g. decisions) stay private to that profile, also after the owner has created their vector.
- **Shared `user` scope.** Learned preferences are stored in `user` on purpose, and every profile reads `user`. Siblings see them exactly as before this change. This is sharing, not a leak; recall shows `scope=user`.
- A row that is still a candidate is never embedded: not from a queued job, and not by the manual vector backfill.
- **Ownership.** Each new candidate records the profile that learned it, also when that profile has no embedder yet. When a profile sees one of its own older, unowned candidates again, it records itself as the owner. It never claims a candidate another profile learned, including shared `user` ones. New candidates record the owner as the resolved profile home; re-sighting an older unowned candidate and the start-up pickup of older rows both match by profile name.
- **Older candidates.** When a profile with an embedder starts, it also queues approved rows it learned (`meta.profile` is its name) that have no vector, no job and no other owner. This covers candidates learned before owners were recorded, however they were approved.

## Trust at session end

- A transcript row with an author or origin is judged by the same gate as live turns.
- A row with neither (an empty author or blank origin counts as none) counts only if this process saw the live turn and judged it human, or the platform is a single-person local front end (`cli`, `tui`, `desktop`, `gui`). On chat platforms a resumed session's unattributed rows are skipped, since a bot's message would look the same.
- Candidates from this pass are marked review-only (`meta.review_only`), and so is any existing candidate this pass sees again. The mark survives edits, and promotion refuses anything but a reviewer for such a row: no corroboration, no strong-marker repeat, live auto-extraction included. Only `teresis review promote` (or the UI review) approves them.
- Editing a candidate never embeds it.
- The mark is kept when a session-end sighting is already counted for that session, and through sync: a peer copy can't drop it, and a peer's corroboration or strong-marker promotion of such a row is not applied. Only a reviewer's approval (`promoted_by` review or ui-review) leaves quarantine.
- Matching a repeat against existing candidates checks every active candidate in the scope, so an old review-only candidate can't be missed.
