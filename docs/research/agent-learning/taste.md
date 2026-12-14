# Learning taste from examples and edits

A designer chooses a crowded poster and says, “I love the lettering. The rest is too busy.” Next week the agent should bring back the lettering for a related poster. If it fills the page with ornaments, it has remembered the wrong thing.

**The unit worth remembering is a choice in context.** Keep the person’s words, what they were choosing between, which part mattered and where they want that choice repeated. Let them change any of those answers. A matching image alone cannot supply them.

This is a proposal for Teresis #3. It connects to experience distillation (#4) and per-model context (#7). The product observations below come from public documentation. The examples, controls and tests are proposed designs.

## What to take from other products

| Product | Documented behavior | Decision for Teresis |
| --- | --- | --- |
| Midjourney | People can [pick favorite images, use several profiles and vary their influence](https://docs.midjourney.com/hc/en-us/articles/32433330574221-Personalization). A profile ID follows changes and resolves to a version code on use. A [moodboard](https://docs.midjourney.com/hc/en-us/articles/39193335040013-Moodboards) collects deliberately chosen references and supports a preview. | Give each project a named set of examples. Record the version actually supplied to the agent so a later edit can be explained. Keep provider codes optional and specific to the provider and model version. |
| Adobe Firefly | Separate controls let people reference an image’s [composition](https://helpx.adobe.com/firefly/web/work-with-images/generate-images/match-image-composition-to-reference-image.html) or [visual style](https://helpx.adobe.com/firefly/web/work-with-images/generate-images/set-styles-for-image-generation.html) and vary adherence. These pages describe generation controls. They establish no persistent learning from the upload. | Give each reference a purpose. The same poster can be a positive example for type and a negative example for density. Keep requested influence separate from confidence in the interpretation. |
| Spotify | [Excluding a playlist](https://support.spotify.com/us/article/exclude-playlists-or-tracks-from-your-taste-profile/) reduces the influence of past and future listens through that playlist. Plays of the same song elsewhere can still count. | Allow “Exclude this client’s review sessions” as well as “Exclude this file everywhere.” Retain independent evidence for the same example in a permitted context. |
| Amazon Bedrock AgentCore | The [preference strategy](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/user-preference-memory-strategy.html) separates extraction from consolidation. Its [published prompts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-user-prompt.html) distinguish direct statements from repeated behavior, use assistant replies as context, handle ambiguous references and allow adding, updating or skipping an item. | Identify who chose what before deciding whether a standing preference should change. Permit an empty result. Make the final write conditional on local evidence and scope checks. |
| Honcho | [Peer perspectives](https://honcho.dev/blog/introducing-peers) distinguish who observed whom. [Dream Histories](https://honcho.dev/blog/dream-histories) show which conclusions were added or removed, their sources and changes to a peer’s summary. | Keep reviewer, subject and observer distinct. Show a proposed change alongside the evidence it would replace. A client’s approval belongs to the client brief. |
| ChatGPT | [Memory controls](https://help.openai.com/en/articles/8590148-memory-in-chatgpt) can expose contributing sources and let people correct a detail or mark a source irrelevant. The summary may omit details. Temporary chats can use existing personalization without adding memories. Availability varies. | Let people inspect the exact records Teresis supplied for this answer. Offer independent switches for using saved preferences and learning from this session. |
| Gemini | Google documents [explicit instructions and conversational corrections](https://support.google.com/gemini/answer/16598625?hl=en) alongside [personalization from past chats](https://support.google.com/gemini/answer/16598469?hl=en). Removing information from a connected app can also require removing chats containing it. | Track derived copies. A person should be able to see which summaries, examples and recommendations depend on a source before excluding or deleting it. |

These are observable interfaces or published instructions. They do not tell us how a provider weighs a like internally or whether its learning transfers to another model.

## What counts as evidence

| Event | What it can establish | What remains open |
| --- | --- | --- |
| An upload, bookmark or reference link | The item was present. | Is it inspiration, a counterexample, a client requirement or material to critique? |
| “A over B for the cover” | A relative choice for this brief, among the options actually shown. | If A changes type, palette and layout, the reason is unknown. B may also be acceptable. |
| A person changes a draft and accepts it | Which changes survived in the accepted revision. Keep the before and after versions and the selected region or lines. | An edit may fix overflow, a factual error or a required brand color. Bulk approval cannot identify a favorite detail. |
| “Use the grain from this crop on all our printed covers” | A specific, durable choice within the named domain. | Permission to share the image or reuse it in another project. |
| “Only for the exhibition edition” | A narrower condition for an existing choice. | Whether any other edition should change. |
| Silence, a model’s caption, repeated exports or automatic formatting | No new human judgment. | Whether the person liked any of it. |

A useful feedback action starts with **What should carry over?** Offer **Layout**, **Type**, **Color**, **Texture**, **Something else** and **Use once**. Let a person mark a region and add a short phrase. A marked region on a still image, a span in an edit, or an interval in a clip can play the same role. Keep the original words when a label loses nuance. “The pause before the chorus” is more precise than “slow music.”

## Worked example for a print series

1. **Collect a choice.** In project Atlas, Mai chooses proof B for a field guide. B has more space above the title and warmer paper than A. She says, “Use B.” That settles this proof. Leave the reason open.
2. **Observe an edit.** In another booklet she moves the title down to leave more room above it. She also corrects a date. The accepted edit makes a larger top margin worth investigating. The date belongs to the booklet. Record both observations under the correct revisions, once per decision.
3. **Test the interpretation.** At the next planned proof review, hold the illustration, paper, type and wording fixed. Show two placements of the same title. Ask “Which placement works for this series?” Offer **A**, **B**, **Either**, **Neither** and **Skip**. Either means both work. Neither rejects this set. Skip supplies no preference. Vary the order across trials and preserve the identities behind the labels.
4. **Confirm the boundary.** Mai picks the larger margin. The review now reads “Leave more room above the title on Atlas print covers.” It shows the two proofs and the accepted edit. Mai chooses **Remember for Atlas** and adds “Except pocket editions, where the map needs the space.” Keep the paper color undecided.
5. **Use it.** For a new full-size print cover, the agent receives the approved preference with its condition. A pocket edition gets no large-margin guidance. If the edition is unknown, omit the guidance or clarify the edition when it changes the work. A different publisher gets nothing from Atlas.
6. **Correct it.** Mai says “From the autumn issue onward, use the compact layout for all Atlas covers.” Record the effective issue, retain earlier versions for explicitly historical queries and retire incompatible suggestions for later issues. “Use compact just this once” would affect only the current job.

The comparison in step 3 is a low-cost experiment. In [Sequential Gallery, Koyama, Sato and Goto (SIGGRAPH 2020)](https://koyama.xyz/project/sequential_gallery/), a person selects a preferred design from successive grids. Bayesian optimization chooses two-dimensional slices of a larger parameter space. The authors report synthetic experiments and a preliminary photo-enhancement study. Their work motivates choosing informative alternatives. It does not establish a lasting taste across projects.

Start with a simpler selection rule. List the explanations still consistent with the evidence. Prefer an already available pair for which those explanations predict different choices. For example, compare warm paper with a small margin against warm paper with a large margin. If every available pair changes both features, save the unresolved choice. Offer comparisons when the person is already reviewing alternatives. Stop if the answer would leave the next action unchanged.

## A local implementation

Keep three kinds of information distinct. The field names below illustrate the proposed contract.

- **Observation.** Record a stable decision ID, trusted actor, subject, observer, scope, task, time, alternatives shown, artifact revisions, optional region, action and any stated reason. Link retries, exports, messages and edits from the same decision so they cannot inflate the evidence. An undo withdraws the observation. Keep media local and optional. A user’s description is enough to start.
- **Preference.** Store the human-readable claim, facet, applicable conditions, exceptions, effective dates, revision, status and IDs of supporting and contrary observations. A direct request to remember can take effect immediately in its authorized scope. Repeated independent choices can generate a proposal. Require human approval for an inferred standing preference. A rejection should prevent a new proposal from the same evidence.
- **Use.** Record which preference revision and which optional example the host supplied, for which task and model. Keep an omission reason when useful. This answers “What did Teresis send?” A model’s internal reasons remain unknown.

The store already has useful pieces. In the checkout at `44122a0`, [`provenance.py`](../../../src/teresis/provenance.py) recognizes `review_only` and [`review.py`](../../../src/teresis/review.py) checks it during promotion. Ordinary candidates can still surface in tool recall. Keep unapproved taste evidence in a dedicated review view and exclude it from ordinary reads, background context, exports and embedding jobs by default. [Outcome-weighted strength](../../outcome-strength.md) documents that `wrong_here` records feedback without changing ranking. Enforce a confirmed exception before ranking. A lower score would still allow the wrong record to appear.

For #4, a useful lesson from the example might be “Compare proofs at the final trim size and verify that the map fits.” It needs its own evidence that this check catches problems. Approving a larger margin establishes no such result. If a lesson depends on a preference, retain the dependency and recheck it after corrections.

For #7, first resolve identity, scope grants, effective time, exclusions, current brief and exceptions locally. A project path can inherit parents and `global` through `scope_chain` in [`scopes.py`](../../../src/teresis/scopes.py). A private preference needs its own authorized owner lookup. Never copy it to `global` for convenience. Skip unresolved conflicts. Render the same eligible records for each destination.

| Destination | Example of what leaves the selector |
| --- | --- |
| Small text context | “Atlas full-size print covers only. Mai prefers extra room above the title. Exclude pocket editions.” Drop the entire preference if the condition will not fit. |
| Vision-capable local client | The same statement plus an approved crop showing the margin, with a caption identifying the relevant feature. |
| Remote client | Only content authorized for that destination. Check text, derived descriptions and media independently. A local file reference carries no permission to send pixels. |
| A new generator or model version | Start from the approved statement. Test optional controls against a held-out brief before reusing them. Keep model-specific settings separate from the human preference. |

Offer **Use saved taste** and **Learn from this session** independently. Turning both off should suppress taste retrieval, capture and later backfill. Make this choice visible before the first example. **Why this?** shows source revisions and the applicable condition. **Wrong here** narrows use. **Changed my mind** replaces a preference. **Exclude source** invalidates dependent proposals and recomputes support. **Delete** shows what will be removed, including derived crops, vectors, caches and history, and identifies copies beyond local control. A soft deletion that retains history needs its own label.

## Tests that could disprove the design

| Trial | Failure |
| --- | --- |
| Swap left and right, vary subject, then hold the margin fixed and vary paper color. | The profile follows position, illustration or paper color despite evidence limited to spacing. |
| Replay one acceptance through two clients, a summary and six exports. Undo it. | More than one judgment counts, or its unsupported inference survives the undo. |
| Run the same task for a pocket edition, unknown edition, other client and second person in the same workspace. | Any receives the full-size preference, source title or crop. |
| Mark a board excluded, then use the same image independently elsewhere with permission. | Excluded decisions still contribute, or the independent decision disappears. |
| Disable learning, then re-enable it and rerun consolidation. Delete the sole source and rebuild indexes. | A disabled event is backfilled or the deleted example reappears through a derivative. |
| Change the preference while an older proposal awaits review. Shrink the prompt budget and switch models. | The stale proposal overwrites the correction, or the wording loses its exception. |

Use a chronological split by person and brief. Keep near-duplicate proofs together. Compare no personalization, explicit statements only, and statements plus reviewed inferences on later unseen briefs. Blind the order of outputs and ask the same person which fits, allowing ties and skips. Report wins, losses, ties, skips, corrections, extra questions and elapsed review time per person and per model. Count scope violations and stale uses separately. Any such violation blocks release. If the added review work fails to improve choices over explicit statements alone, keep the simpler version.

[Field guide](README.md) · [Learning from failures](learning.md)
