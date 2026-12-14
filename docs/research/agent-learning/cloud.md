# What five managed memory services can teach Teresis

A maintainer says, “Keep the table in the release notes. For the newsletter, I liked the short paragraph.” During the same session, the agent fixes a broken table and verifies the published preview. The next agent needs three different things.

- **Taste (#3)** answers which format the person chose, for which audience, and what part of the example mattered.
- **Experience (#4)** answers which repair worked, how anyone could verify it, and where it would be a mistake.
- **Context (#7)** decides how much of that evidence to show this model on this turn.

The useful distinction is between the evidence, the conclusions drawn from it and the view delivered to a model. A correction should change the view immediately, even if a background job has yet to rebuild a profile.

These are observations from primary documentation and proposed local experiments. No provider requests, latency comparisons or accuracy trials were run. All fixtures below are synthetic.

## Start from the local contract

The Teresis checkout at `44122a0c` already has an opt-in session-end pass that proposes human-authored preferences and repeated corrections for review ([session learner](../../hermes-session-learn.md)). Accountable lessons have a condition, steps, verification, source and optional exception. Evaluation controls access to the steps ([accountable lessons](../../structured-lessons.md#accountable-lessons)). Hermes already builds a bounded evidence packet and explains omissions ([prefetch](../../guide.md#prefetch-what-gets-injected)).

Keep those guarantees. The new work is to learn the limits of a preference, connect a repair to an observable outcome, and vary the packet under a measured budget. None requires sending the local database to a service.

## 1. Amazon Bedrock AgentCore Memory separates a task from a pattern

AWS publishes two useful boundaries. Its [preference strategy](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/user-preference-memory-strategy.html) processes user and assistant messages and emits the preference with its context and categories. Its [episodic strategy](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/episodic-memory-strategy.html) detects task completion, consolidates turns into episodes and derives reflections across episodes. Episode lookup uses intent. Reflection lookup uses the broader use case. AWS recommends including tool results. Incomplete episodes can take longer to appear.

The distinction extends to privacy. A reflection namespace can pool many actors even if individual episodes have separate actor paths. AWS explicitly flags that risk. The [published prompts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-episodic-prompt.html) show how a model assesses an outcome. That assessment alone cannot establish that a check ran.

**Try in Teresis.** Treat one task and its retries as one source of support. Keep the observed failure, the smallest change and the result of the same check after the change. Link to a redacted record of that check. A user message can establish taste. An assistant suggestion supplies a possible alternative. A tool result can establish that a preview passed. Keep those roles distinct. Group completed tasks within the same owner and project before drafting a broader lesson. Give the reviewer a way to open failures alongside successes.

**Try to break it.** Replay one task with five retries, including a confident “fixed” followed by a failing check. Stop before the successful check, then resume. Expect zero verified successes before resumption and one afterwards. Repeat the task under a second private profile. Fail if either profile gains support from the other, or if the attempted fixes appear as a recommended procedure.

## 2. Google Cloud Memory Bank makes the merge inspectable

Google's [generation guide](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/generate-memories) separates extracting information from reconciling it with existing memories. Callers can supply pre-extracted facts or disable consolidation for conversation input. Within a scope, metadata merges by default. The optional `REQUIRE_EXACT_MATCH` policy limits reconciliation to records with identical metadata. Function calls and responses are ignored during generation. This matters when a tool result is the only evidence of success.

[Revisions](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/revisions) can retain both the extracted information and the resulting merged fact. Revision labels can identify the source. Google documents a recovery window of up to 48 hours after deletion. Its [configuration guide](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/setup) distinguishes the history kept on disk from the history used in consolidation. By default only the latest revision per candidate participates. Increasing that count consumes additional tokens.

**Try in Teresis.** Let a reviewer compare the existing preference, the newly observed choice and the proposed change side by side. Match on stable fields such as owner, project, artifact, audience and facet. Keep timestamps and source IDs out of that identity or every observation will form its own group. Link the result to exact source revisions. Reuse the local history and deletion rules. Keep an explicit check result in the episode because plain dialogue may omit it.

**Try to break it.** Import a backdated newsletter choice after a newer correction, then repeat the import under a new ingestion timestamp. The current release-note format must remain unchanged. The newsletter must keep its newer value, and the duplicate must add no support. Revoke the evidence for one conclusion. A derived view must stop serving that conclusion until it has independent support or is reviewed again.

## 3. Mem0 Platform shows where a cached profile can lag

[Managed profiles](https://docs.mem0.ai/platform/features/user-profiles) are an opt-in beta. A JSON Schema describes the fields. Generation is asynchronous and incremental, triggered after roughly ten messages or on demand. A caller may read the previous profile immediately after adding a memory. The API distinguishes a pending job, insufficient data, a disabled feature, failure and success. A schema update reaches an existing profile on regeneration. Sampling writes actual profiles and counts toward usage.

Two separate controls matter for corrections. [Feedback](https://docs.mem0.ai/platform/features/feedback-mechanism) takes a memory ID, a judgment and an optional reason, and can be cleared. The guide supplies no reproducible ranking formula. [Expiration](https://docs.mem0.ai/platform/features/memory-expiration) hides records from search and listing while direct lookup by ID remains possible. Expiration alone cannot guarantee erasure.

**Try in Teresis.** Start with a small view over approved keyed facts. Cache only if measurements justify it. Stamp each field with the source revision and schema version. A changing source must invalidate the field in the same transaction. A delayed rebuild must compare its input versions before publishing. On a miss, read a current approved fact or omit the field. Expose the reason in `packet --explain`. A report of “wrong for this newsletter” is useful scoped evidence. Teresis already records `wrong_here` without changing rank ([feedback](../../outcome-strength.md)).

**Try to break it.** Pause a rebuild after it reads “table.” Change the answer to “paragraph,” then let the old job finish. Read at each boundary, restart the process and try again after forgetting the preference. Fail on any old value after the correction or any surviving derived value after forgetting. Include a disabled profile and a failed rebuild so neither is mistaken for a person with no preferences.

## 4. Supermemory keeps topic separate from duration

[Profile buckets](https://supermemory.ai/docs/user-profiles/buckets) classify facts by subject alongside the static and dynamic views. The built-in preferences category targets explicit first-person choices. Selecting buckets narrows only that section of the response. Large buckets can contain synthesized entries whose IDs begin with `aggregated_`. These no longer identify a single original memory.

The [v5 search reference](https://supermemory.ai/docs/v5/api-reference/recall-search/search-memories) describes a separate path for facts and source passages. By default search combines both, limits results to ten, and leaves rewriting, reranking and extra attachments off. A result can indicate whether it was inferred. These are useful independent controls for isolating costs.

**Try in Teresis.** A preference can be temporary, permanent or limited to one deliverable. Track subject, lifetime and evidence independently. Record “liked the table's headings” against the headings facet. A model's guess about the colors stays a candidate. Deduplicate topic and standing-memory hits by source revision. For a compressed statement derived from several examples, retain the set of contributing revisions outside the rendered packet. Omit the statement if a necessary source becomes unreadable.

**Try to break it.** Approve a preference for a table's headings while rejecting its colors. Give the same example two topic labels. Ask for a new palette, then for a release table. The palette must inherit no positive color preference. The table should receive the heading choice once. Revoke the example and verify that neither the short view nor expanded search can revive the derived recommendation.

## 5. Zep lets query selection and rendering vary independently

Zep's [retrieval guide](https://help.getzep.com/retrieving-context) describes an automatic query drawn from the four latest thread messages. It searches across the user's graph. A template can change the presentation while retaining that query. Advanced construction lets the caller change both. The default favors recall, with the corresponding risk of irrelevant material. [Templates](https://help.getzep.com/v4/context-templates) select sections and limits. Observations and thread summaries each have a ceiling of 20 per render. Counts of items do little to constrain the size of one long entry.

The retrieval guide also treats recalled content as untrusted data. It recommends replacing the previous turn's context and keeping the stable prefix unchanged where the host supports this. A tool result belongs to a real tool invocation.

**Try in Teresis.** Freeze the eligible IDs, ranks and revisions first. Compare a compact list with a richer view that includes dates and checks. Then freeze the renderer and compare a current-turn query with a short, scoped history query. Never let model selection change access, review, expiry or lesson applicability. Keep the packet's evidence framing and citation mapping. A host that cannot supply the model version gets the existing format.

**Try to break it.** Follow three newsletter turns with “Now prepare the release notes.” Compare both queries under the same budget. The longer query might resolve “do that again” and still perform worse on a topic switch. Count those cases separately. Fail any renderer that drops an exception, upgrades a record into a privileged instruction or emits steps before lesson evaluation.

## One worked example across the five systems

The following is a proposed Teresis replay. The identifiers are illustrative.

| Event | Expected local state | What the next turn can use |
| --- | --- | --- |
| A maintainer chooses a short newsletter paragraph and likes the headings in release table A. | Two scoped preference proposals point to choice `C1`. Neither makes a claim about colors. | After review, each applies only to its own artifact and facet. |
| A Markdown preview reports four columns where three were expected. The maintainer's sample contains a literal pipe inside a cell. | Episode `E1` records the failed column check. | No verified repair yet. |
| The agent escapes the literal pipe. The same preview reports three columns and preserves the cell text. A retry repeats the check. | One successful episode with a failure and a passing result. | A reviewer can inspect why this repair worked. A retry adds no independent support. |
| A second task confirms the repair. An HTML table provides a counterexample. | Draft lesson `L1` describes a Markdown table with a literal pipe, the repair, both checks, sources and the HTML exception. | Once approved, a match may surface the condition and verification. Evaluation still requires a confirmed observation and a checked exception. |
| The maintainer switches newsletter format to bullets while a profile rebuild is pending. | Choice `C2` supersedes only the newsletter preference. Any stale cached field is invalidated. | A newsletter request sees bullets. A release request can still see the approved headings. |

For “Fix the release table preview,” the small packet can carry a dated pointer to `L1`, its condition and verification. A larger packet can add the observed column mismatch and a citation to `E1` if readable. Both withhold the procedure until evaluation. For “Write the newsletter,” both should omit the repair and use `C2`. If the minimum complete record cannot fit, skip it and report the omission.

## How to decide whether a model-specific packet earns its cost

1. **Measure the rendered request.** Record the difference between the same request with and without memory. Count framing, citations and any actual tool definitions. [Bedrock CountTokens](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_CountTokens.html) is model-specific. [Anthropic's counting guide](https://platform.claude.com/docs/en/build-with-claude/token-counting) describes an estimate with limits on server tools. Preserve the offline default. Label character estimates and use a matching local tokenizer when available. Compare against host-reported input usage on authorized synthetic runs.
2. **Change one variable per comparison.** Use the current packet, an empty packet and each proposed renderer on identical histories. Hold candidate IDs constant for rendering tests. Test retrieval separately. Include Japanese, Markdown tables, code, unrelated tasks and abrupt changes of subject. Split by person and project before tuning so an edited copy cannot appear on both sides.
3. **Score actions as well as retrieval.** Count correct choices by facet, spillover to unrelated tasks, checks passed on new tasks, false applications on counterexamples, stale citations and requests over budget. Record exact denominators. Track p50 and p95 separately for local retrieval, rendering, background processing and the full turn. Measure cold and warm runs. Include the time from a correction to its first correct read.
4. **Keep the simpler default on a tie.** Compare paired task outcomes and report uncertainty across independent projects. A smaller packet that causes extra tool calls can cost more over the whole task. Any access leak, revoked advice or unchecked procedure fails the design independently of average gains. The [proposed activation rule](../../superpowers/specs/2026-12-14-agent-learning-design.md#7-choose-context-for-the-receiving-model) requires a held-out gain in success within the configured cost ceiling. A cheaper format with equal success merits further study.

## Short reading path

Start with [AWS episodes](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/episodic-memory-strategy.html) for what constitutes a completed task. Read [Google revisions](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/revisions) alongside [Mem0 profile refresh](https://docs.mem0.ai/platform/features/user-profiles) to design a correction that survives a delayed rebuild. Finish with [Supermemory buckets](https://supermemory.ai/docs/user-profiles/buckets) and [Zep retrieval](https://help.getzep.com/retrieving-context) to decide which details deserve space in a model's next request.

[Field guide](README.md) · [Learning taste](taste.md)
