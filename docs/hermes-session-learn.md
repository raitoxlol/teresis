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
`meta.seen`. The proposal includes the condition, procedure, verification, source and
exception. Review those fields before deciding whether to promote it. Once promoted, use
`memory_lesson` or `teresis lesson evaluate` to check applicability.

This pass is off by default. Turn it on with `learn_on_session_end: true` under
`plugins.teresis` in your Hermes profile's `config.yaml`
(`hermes config set plugins.teresis.learn_on_session_end true`). It writes only
to the review queue and uses no embeddings. A strong marker such as “I prefer”
and repeated sightings both stay in quarantine.

Approval belongs to the database where you review the proposal. Sync and a
JSONL export carry the proposal and its review requirement. Review it again
after importing into another database. Use `teresis backup` for a full SQLite
copy that retains local approvals and vectors.

A peer's pin of the same proposal keeps a local approval. A change to the
proposal or a delete covering the reviewed version requires another review
if a newer copy survives. A hard delete carries the note's ID and scope so
older peers cannot bring it back as an approved note.

Upgraded peers enforce local review when records arrive from peers or JSONL.
Older peers can read the portable candidate and ordinary memories. Upgrade them
to enforce the same approval and accountable evaluation rules at both ends.

To try it, say “Actually, my editor is Helix, not Vim” in two separate primary
Hermes sessions. End each session, then run `teresis review list --db PATH`
with the profile's Teresis database path. Use `teresis review promote ID --db PATH`
or `teresis review reject ID --db PATH` to act on the proposal.

## Approval and embeddings

A learned candidate has no vector. Approving it, including with the standalone `teresis review promote ID --db PATH` and no embedder, queues it for the Hermes profile that learned it. That profile embeds it on its next start when it has an embedder configured, with no manual backfill. Approval, the queue entry and any supersession are written together. Approving again adds nothing.

Who can see what:

- **Queue.** Only the owning profile reads its queue. A sibling sharing the database never embeds the owner's rows.
- **Profile rows** (`hermes/<identity>`, e.g. decisions) stay private to that profile, also after the owner has created their vector.
- **Preferences.** Learned preferences go to the profile's own user scope (`hermes/<identity>/user`), which only that profile reads. With `share_user_scope: true` they go to the shared `user` scope instead, and every profile that also opts in reads them there (recall shows `scope=user`). This shares visibility within the database.
- A row that is still a candidate is never embedded: not from a queued job, and not by the manual vector backfill.
- **Ownership.** Each new candidate records the profile that learned it, also when that profile has no embedder yet. When a profile sees one of its own older, unowned candidates again, it records itself as the owner. It never claims a candidate another profile learned, including shared `user` ones. New candidates record an opaque ID derived from the resolved profile home; re-sighting an older unowned candidate and the start-up pickup of older rows both match by profile name.
- **Older candidates.** When a profile with an embedder starts, it also queues approved rows it learned (`meta.profile` is its name) that have no vector, no job and no other owner. This covers candidates learned before owners were recorded, however they were approved.

## Trust at session end

A named Hermes client needs a write grant for each capture destination. In the
direct CLI, `teresis --client ID review list` lists proposals in readable scopes,
and `review promote` and `review reject` require a write grant on the proposal's
scope. The local web UI uses the existing owner review controls.

- A transcript row with an author or origin is judged by the same gate as live turns.
- A row with neither (an empty author or blank origin counts as none) counts only if this process saw the live turn and judged it human, or the platform is a single-person local front end (`cli`, `tui`, `desktop`, `gui`). On chat platforms a resumed session's unattributed rows are skipped, since a bot's message would look the same.
- Candidates from this pass are marked review-only (`meta.review_only`), and so is any existing candidate this pass sees again. The mark survives edits, and promotion refuses anything but a reviewer for such a row: no corroboration, no strong-marker repeat, live auto-extraction included. Only `teresis review promote` (or the UI review) approves them.
- Editing a candidate never embeds it.
- The mark is kept when a session-end sighting is already counted for that session, and through sync (see above).
- Matching a repeat against existing candidates checks every active candidate in the scope, so an old review-only candidate can't be missed.
