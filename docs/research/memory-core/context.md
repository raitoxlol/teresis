# What the next agent actually reads

A writer learns “Use one column for all guides. For print use two columns.” A different agent gets a print request tomorrow. The test is whether the exception reaches that agent intact, without the user creating a task or repeating the preference.

**Fit the condition, rule and exception together.** Keep one strong task match when unrelated standing notes fill the prompt. The ordinary Hermes and MCP paths now do both in the examples below.

This is a source audit of [Letta Code](https://github.com/letta-ai/letta-code/tree/a84f3bcb17076785575645478434335e4a5c4d42) and [Mastra](https://github.com/mastra-ai/mastra/tree/2b42f5526da1c7baf8a3f788347d796cee58cc26), plus a local comparison of Teresis at `ac8df02` and the updated code. I read the providers' implementations and test assertions. I ran only the Teresis experiments. No paid inference or hosted service was involved. The examples measure the text delivered to the host. An agent can still answer incorrectly with all the right evidence.

## Two ways a correct memory can disappear

### A saved exception gets cut off

The 1,257-character layout note in the [reproduction](#reproduce-the-teresis-results) fits its declared 1,800-character block. A direct read returns the entire note. At `ac8df02`, both adapters delivered the general rule followed by filler and an ellipsis. Neither delivered the print exception. Hermes used about 338 of its 1,500 estimated tokens, and MCP used 368 of 1,200. There was space for the rest.

At the tested revision, [blocks](../../../src/teresis/blocks.py) allowed up to 4,000 characters and defaulted to 1,200. [Hermes evidence](../../../src/teresis/evidence.py) and [MCP context](../../../src/teresis/store.py) both passed a 1,200-character cap to the [record renderer](../../../src/teresis/rendering.py). A faithful database record and a valid citation can therefore support a misleading excerpt. The retrieval score cannot fix this.

**After the change.** Hermes delivers the rule and exception in 352 estimated tokens. MCP does so in 382. A named block or structured lesson has to fit in full, including its visible fields, heading and citation. The renderer still withholds conditional steps that require a separate decision. If no section can accommodate the complete record, the prompt omits it. The Hermes explanation records the exclusion and MCP returns references only for delivered rows. Ordinary free text keeps its existing excerpt limit.

### The relevant fact loses its place

At the original revision, I saved the print exception separately and varied only the length of five unrelated pinned notes. The question and exception stayed identical. Each step adds one more “Archive notes.” to each pin. Counts use the local character-based estimator.

| Repetitions per pin | Hermes pins | Hermes tokens | Exception present | MCP pins | MCP tokens | Exception present |
| ---: | ---: | ---: | :--- | ---: | ---: | :--- |
| 71 | 5 | 1,485 | Yes | 4 | 1,175 | No |
| 72 | 5 | 1,470 | No | 4 | 1,190 | No |
| 73 | 5 | 1,489 | No | 3 | 942 | Yes |

At 72, the Hermes explanation marked the print fact `over_budget`. At 73, an entire MCP pin no longer fit, freeing room for the fact. Increasing unrelated text made MCP more useful. These are boundary cases from a synthetic workload. Their frequency in real projects is unknown.

**After the change.** Both adapters deliver the print fact at all three lengths. Hermes keeps five, four and four pins respectively, using 1,485, 1,214 and 1,229 estimated tokens. MCP keeps three at each length and uses 919, 931 and 942. The budgets and underlying retrieval calls are unchanged.

The [regression tests](../../../tests/test_complete_context.py) exercise both adapters. If no direct hit has fit, a complete fact matching at least two distinct, meaningful query words can displace trailing unrelated named blocks. Teresis tries the shortest removal first. It keeps the first standing row and stops at a matching block or any other kind of standing row. The original scope, trust and relevance checks still apply. Only the delivered rows appear in the final references and receive access credit where enabled. Hermes prefetch stays read-only.

This is intentionally conservative. A paraphrase, a single distinctive name, a single large pin or an explicit higher-priority pin can still leave the right fact out. A two-word match is a relevance signal, never proof of truth. A separate issue is whether a correction supersedes the old rule. These prompt tests cannot decide which rule is correct.

## Letta Code keeps a small, versioned core

The [original Letta repository](https://github.com/letta-ai/letta/blob/8816d3a8516893bfdc0fa14bfb1235226012e295/README.md#L3-L5) directs readers to Letta Code and labels the [V1 server](https://github.com/letta-ai/letta/blob/8816d3a8516893bfdc0fa14bfb1235226012e295/README.md#L36-L38) historical. The following behavior belongs to the local backend with MemFS v2 enabled. The [product guide](https://docs.letta.com/configuration/memory) describes continuity across conversations of an agent. Moving to a different agent is a separate case.

**The model gets a map to deeper material.** The compiler chooses one committed revision, lists Markdown paths and reads selected bodies from that revision. Root Markdown files supply core content. A root `MEMORY.md` index can point to eligible child directories. The renderer exposes each child's index path, leaving the nested notes out of the standing prompt. A missing ancestor index can make a descendant undiscoverable through that projection. See [path rules](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/agent/memory-format.ts#L13-L41), [committed reads](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/backend/local/system-prompt-compilation.ts#L103-L161), [root rendering](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/backend/local/system-prompt-compilation.ts#L175-L219) and [prompt insertion](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/backend/local/system-prompt-compilation.ts#L467-L498).

This makes the author's placement decision consequential. If “For print use two columns” lives only in a nested file, discovery may require a tool call. A safe compact core could contain “Guides use one column except print. See print layout for details.” The exception belongs beside the default even when the examples live elsewhere. Letta's [tree validator](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/memory-constraints.ts#L150-L193) can enforce a configured aggregate character budget for root files. Its [test](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/memory-constraints.test.ts#L8-L35) counts a multibyte example against that budget. Character limits and provider token counts serve different purposes.

**A memory update can coexist with the old prompt.** [The local backend](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/backend/local/local-backend.ts#L420-L449) looks up a compiled prompt per conversation and agent. It checks the raw system prompt hash and committed memory revision. A revision change can produce a [mid-conversation update](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/backend/local/local-backend.ts#L124-L134) alongside the existing prefix. On a timeout it can reuse the matching compilation. The [implementation](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/backend/local/local-backend.ts#L806-L855) and [race test](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/backend/local/system-prompt-compilation.test.ts#L11-L47) show how one compilation stays coherent while the checkout advances. The [timeout test](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/backend/local/system-prompt-compilation.test.ts#L51-L142) distinguishes timeouts from cancellation and corrupt data. This trades some freshness for continuity. For Teresis, read current revisions and grants together. If access cannot be confirmed, withhold protected text even when an older prompt is cached.

**Sharing, delivery and erasure each need evidence.** The [memory root](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/agent/memory-filesystem.ts#L40-L79) uses the agent ID. In a backend supporting remote MemFS, [post-turn synchronization](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/agent/memory-post-turn-sync.ts#L224-L271) processes attached repositories separately. A [listener test](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/websocket/listener/turn-cleanup-shared-memory.e2e.test.ts#L73-L149) verifies a real commit reaches a test remote. It does not establish that a second agent read the update. Likewise, [one deletion test](https://github.com/letta-ai/letta-code/blob/a84f3bcb17076785575645478434335e4a5c4d42/src/agent/memory-filesystem.test.ts#L128-L143) checks hard-coded expected fields in a scenario object without invoking the deletion path. That assertion alone provides no evidence of erasure. Removing a file from the latest tree also leaves the separate question of Git history and prompts already sent.

**Reuse in Teresis.** Keep one concise decision and its exceptions in the standing context. Offer detailed examples by ID with fresh access checks. Reuse the existing SQLite snapshot and revision mechanisms. A new filesystem, Git workflow or directory taxonomy would make a simple correction more work.

## Mastra separates standing preferences from conversation history

**Working memory can travel across threads.** The [Memory constructor](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/index.ts#L822-L831) defaults working memory to disabled. When enabled, the [processor](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/core/src/processors/memory/working-memory.ts#L140-L161) defaults to resource scope and can use thread scope instead. It reads resource data once within a run when a run cache is present. The [instruction builder](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/core/src/processors/memory/working-memory.ts#L185-L207) adds a system message whose wording follows the agent's write capability. Tests cover [one read per run](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/core/src/processors/memory/working-memory.test.ts#L128-L168), [missing identity and default scope](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/core/src/processors/memory/working-memory.test.ts#L320-L398) and [read-only versus app-managed instructions](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/core/src/processors/memory/working-memory.test.ts#L682-L789). A shared resource ID and backing store can give another thread the same preferences. Hosts still need an authorization policy for who can select that ID.

**Observations belong to a thread by default.** Mastra adds its [observational processor when configured](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/index.ts#L5859-L5874). The engine [separates observation scope from optional retrieval scope](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/observational-memory.ts#L631-L639) and [deprecates resource-wide observation](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/observational-memory.ts#L912-L920). The [step](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/observation-turn/step.ts#L483-L523) builds context and filters already-covered messages. The [adapter](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/processor.ts#L134-L165) replaces its own system messages and can add a continuation hint once history has been condensed. A fresh thread without observations or a continuation avoids an empty reminder. The separation is useful for Teresis. A shared layout preference can follow the user while a private brainstorming transcript stays in its original conversation.

**Thresholds trigger work.** The [defaults](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/constants.ts#L4-L41) use 30,000 message tokens for observation and 40,000 observation tokens for reflection. A single request can contain a different amount of text. The optional shared budget lets the raw-message threshold expand into unused observation space. [Initialization](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/observational-memory.ts#L671-L676), [threshold arithmetic](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/thresholds.ts#L28-L48) and [boundary tests](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/__tests__/thresholds.test.ts#L42-L71) show the calculation. With the default numbers and sharing enabled, 10,000 observation tokens allow 60,000 message tokens. A smaller Teresis experiment can use the same principle for direct evidence and pins, without paying for two background models.

**A summary must earn its place.** [Idle buffering](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/observation-turn/turn.ts#L258-L292) is optional. The [configuration](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/observational-memory.ts#L771-L803) defaults it off and defaults the observation failure policy to abort. Under the optional continue policy, a [failure test](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/__tests__/threshold-activation-tail.test.ts#L566-L607) verifies that unprocessed messages remain present and pending. A separate [cache helper](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/cache-boundary.ts#L30-L64) marks the stable prefix and the last observation chunk where supported. [Tests](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/__tests__/cache-boundary-hint.test.ts#L124-L153) exclude Chat Completions and unrelated lookalike text. These are hints to an adapter. Actual cost savings need provider usage data.

**Deletion must beat background work.** [Thread deletion](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/index.ts#L2599-L2623) waits for in-flight buffering up to a timeout, clears observational memory where supported and tracks background vector cleanup. [Vector cleanup](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/index.ts#L2662-L2681) can log failures. Tests simulate deleting the thread inside the observer call and check that neither [synchronous observation](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/__tests__/deleted-thread-write-guard.test.ts#L166-L191) nor [buffering](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/processors/observational-memory/__tests__/deleted-thread-write-guard.test.ts#L215-L234) writes stale results. [Single-message deletion](https://github.com/mastra-ai/mastra/blob/2b42f5526da1c7baf8a3f788347d796cee58cc26/packages/memory/src/index.ts#L4818-L4849) takes a different path. This code alone cannot establish that every earlier derived summary or resource-level preference has been erased. Teresis should link each derived claim to its source versions and recheck those dependencies before both publication and delivery.

## What to test before adding a new feature

| Test | Pass condition |
| --- | --- |
| Change from one column to two for print, switch Hermes to MCP, then reverse | Both directions deliver the exception and the current source ID. Web still gets the web rule. |
| Drop the prompt budget just below the complete rule | The partial rule never appears by itself. A scoped reference or an explicit omission is acceptable. |
| Fill the profile with unrelated pins | A direct, independently verified match that fits still reaches the model. Unrelated weak matches leave the profile intact. |
| Finish a summary after a correction, deletion or grant change | Pause the worker just before it writes, mutate the source, then resume. Check the database, search, prompt and explanation for stale content. |
| Give two agents shared project access and different private threads | A shared preference transfers. A unique private phrase never appears in the second agent's input or its explanation. |
| Interrupt compression with a tool result still pending | The unprocessed result remains available. A later retry consumes it once. |

First measure correct inclusion, obsolete evidence, private leakage, input size and warm p95 separately. Then test actual responses on varied requests with the same receiving model. A smaller prompt that changes the answer is a quality regression.

## Reproduce the Teresis results

Run the following with `PYTHONPATH=src python3` from the repository root. Use `ac8df02` for the baseline or the updated checkout for the new behavior. Each case uses a disposable in-memory store. The output gives repetitions, adapter, estimated tokens, whether the full print rule appeared, and either general-rule presence or the number of unrelated pins.

```python
from tempfile import TemporaryDirectory
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server
from teresis.text import estimate_tokens

scope = "project/atlas"
for n in (0, 71, 72, 73):
    with TemporaryDirectory() as home:
        p = TeresisMemoryProvider(dict(db_path=":memory:", scope=scope, embed="", rerank=""))
        p.initialize("demo", hermes_home=home)
        try:
            s = p._store
            if n == 0:
                q = "How should I lay out the printed Atlas guide?"
                rule = "Use one column for all guides."
                fact = "For print use two columns."
                note = rule + " Archive notes." * 80 + " " + fact
                s.set_block("layout", note, scope=scope, max_chars=1800)
                assert s.get_block("layout", scope=scope)["content"] == note
            else:
                q = "How should I lay out the print guide?"
                fact = "For the print guide use two columns."
                for i in range(5):
                    body = f"Editorial {i}." + " Archive notes." * n
                    s.set_block(f"other-{i}", body, scope=scope)
                s.remember(fact, key="print-columns", scope=scope)
            reports = [p.prefetch(q), Server(s, scope).call_tool("memory_context", {"query": q})[0]]
            for name, report in zip(("Hermes", "MCP"), reports):
                print(n, name, estimate_tokens(report), fact in report,
                      rule in report if not n else report.count("Editorial "))
        finally:
            p.shutdown()
```
