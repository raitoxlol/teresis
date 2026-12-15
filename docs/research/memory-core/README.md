# What survives an agent switch

You change the Atlas line limit from 70 to 80, close Hermes and ask another agent to finish the guide. The first agent reconnects and sends its old message again. **The new agent should still see 80, know which rule applies to print, and leave private notes alone.** No one should have to create a goal or write a handoff to make that happen.

That is the strongest direction I see for Teresis. Make a correction once, have it follow you to every authorized agent, and be able to trace the answer back to what you said. The most revealing failures were in deciding what is current and what arrived intact. In one case the correct rule was already the first result.

## What to read in the repositories

We followed writes, updates, context assembly and deletion through ten projects. The four notes below link to specific source revisions and tests, with small Teresis reproductions. The projects include storage engines, libraries, a hosted service's public adapter and an agent host. We read the upstream code and ran the experiments on Teresis. We did not run the other suites or evaluate hosted models.

| Start here | Upstream projects | Question to follow through the code |
| --- | --- | --- |
| [Changing your mind](updates.md) | Mem0 and LangMem | Which operation actually retires an existing statement? How does it pick an ID? |
| [A correction arrives out of order](time.md) | Graphiti and Hindsight | Which clock decides precedence? Which source supports a conclusion after a deletion? |
| [What the next agent reads](context.md) | Letta Code and Mastra | How much long-term context travels between threads? When can an older prompt survive an edit? |
| [What reaches the host](adapters.md) | Supermemory, Claude-Mem, Cognee and Hermes Agent | Which results can be changed, what fits in the final prompt and which copies survive forgetting? |

For the managed side, see the [separate study of AgentCore, Google Memory Bank, Mem0 Platform, Supermemory and Zep](../agent-learning/cloud.md). A public MCP adapter shows how a client handles results. It cannot establish how a private service ranks them or what a provider has erased internally.

## Ten priorities for the first turn in a different agent

The ranking follows the harm a mistake causes and whether the user can notice it before the agent acts. The last column separates implemented behavior from open work. The earlier [persistent agent design](../agent-learning/README.md) covers an optional use case for this memory.

| Rank | Capability | Evidence and decision |
| ---: | --- | --- |
| 1 | Keep the latest correction through a retry, restart or delayed import. | [Graphiti and Hindsight](time.md) distinguish time of evidence from arrival. Implemented for recognized Hermes preferences with stable sources and comparable times. General import reconciliation remains open. |
| 2 | Keep the right person's memory in the right project. | [Mastra and Letta Code](context.md) show how sharing and prompt delivery can diverge. Existing grants control reads. The new correction checks include profile, client and speaker identity when supplied. |
| 3 | Include the exception with the rule. | [Claude-Mem](adapters.md#claude-mem-fits-a-real-render-into-the-host-budget) accounts for the final render. Teresis now keeps named blocks and the visible fields of structured lessons whole, even under a tight budget. |
| 4 | Leave room for the answer among standing notes. | [The print example](context.md#the-relevant-fact-loses-its-place) exposed a budget cliff. Trailing unrelated blocks can now yield just enough space for a first strong fact. |
| 5 | Preserve uncertainty when several edits look plausible. | [LangMem and Mem0](updates.md) distinguish a proposal from a committed change. Competing values for one recognized property in a turn go to review. Two compatible preferences can coexist. |
| 6 | Remember a correction without repeating stale conversation. | [Supermemory](adapters.md#supermemory-gives-memories-and-passages-different-jobs) separates memories from passages. Hermes can omit the stale sentence and linked reply while keeping independent sentences and an unchanged transcript. |
| 7 | Make forgetting verifiable. | [Cognee](adapters.md#cognee-makes-the-scope-of-forgetting-explicit) exposes separate lifetimes. Processed preference retries cannot restore deleted values in the tested cases. A preview of every dependent copy remains open. |
| 8 | Keep background learning accountable to its sources. | [Hindsight](time.md#hindsight-orders-statements-and-invalidates-combined-conclusions) rechecks changed inputs. Extend revision checks to every derived sentence before it is published. Remove support during a delayed write to test this. |
| 9 | Spend the model's limited context on evidence that changes its next action. | [Hermes](adapters.md#hermes-sets-the-rules-for-a-fast-memory-provider) can bound external results and narrow tools. Teresis hides idle goal controls. Compare model-specific formats on held-out work before enabling them. |
| 10 | Make every improvement affordable on an ordinary machine. | [The local speed study](../agent-learning/performance.md) and the repeat below check latency and output together. Indexed correction writes now avoid parsing unrelated records. Host timeouts still need end-to-end measurement. |

## What changed in the local probes

I repeated the three probes on `a9eb446` after integrating past-session search. They reproduced the original results on `ac8df02`, the local revision used for the timing runs. These are targeted regressions in **the text delivered by Teresis**, before the receiving model responds. They are small deterministic cases, with no statistical claim about users or other providers.

| Probe | Baseline | Updated checkout |
| --- | --- | --- |
| [70 then 80, reverse delivery, retry 70](time.md#what-i-ran) | Current values 80, 70, 70. The retry produced a third version. | 80 in all three orders. Two captured episodes per order. Two, one and two preference versions respectively. No stale 70 in the prompt. |
| [Whole milk corrected to oat](updates.md#a-real-teresis-failure) | Both presented as current in the next session. | Only oat in the next prompt. The previous version stays in history. |
| [Print exception at the end of a block](context.md#a-saved-exception-gets-cut-off) | Both adapters delivered the general rule without the exception, with room left. | Both delivered the exception. Hermes used 352 estimated tokens and MCP used 382. Below the full cost, the rule is omitted. |
| [Five unrelated pins, three near-identical lengths](context.md#the-relevant-fact-loses-its-place) | The print fact appeared in 2 of 6 prompts across Hermes and MCP. | The print fact appeared in 6 of 6. No extra prompt budget. |
| [A separate named agent connects](../../../tests/test_preference_switch.py) | No baseline measurement. | Project access alone gave no private preference. An explicit user-scope grant showed 70, then 80 after the change and retry. Revocation hid it on the next read. |

### How long a correction takes

The first implementation parsed every live preference in the user scope. That put work proportional to the whole profile inside a write transaction. Looking only at ten top-ranked records would have been faster, but an eleventh plausible target could make the correction ambiguous.

The [write experiment](measure_writes.py) changes only candidate selection, holding the new correction checks constant. The control scans all active preferences in scope. The indexed version takes up to six literal parts of the unchanged phrase and searches the existing trigram index. Both verify the exact property and stop after a second exact match. Neither uses a ranked cutoff. In an early trial, searching for just the longest three terms still left 10,000 records to parse in the last case. Adding more words from the same phrase avoided that work.

| Other preferences in the same scope | Full scan p50 | Indexed p50 | Full scan p95 | Indexed p95 |
| --- | ---: | ---: | ---: | ---: |
| 100 unrelated | 7.26 ms | 7.28 ms | 24.40 ms | 15.92 ms |
| 10,000 unrelated | 242.08 ms | 12.79 ms | 367.89 ms | 34.25 ms |
| 10,000 sharing “Atlas”, “documents” and “characters” | 111.57 ms | 15.05 ms | 145.25 ms | 43.39 ms |

The table gives the median of three runs per condition. Each used a fresh database, two warm-ups and 40 timed Hermes `sync_turn` calls alternating 70 and 80. The timer includes conversation capture and preference processing. The script checks the current value after every turn, then the total number of versions. [Individual results](writes.json) show substantial variation under concurrent test load. Compare the two strategies within each workload. Both strategies implement this new feature. The comparison says nothing about speed relative to a released version. If all six terms occur in every candidate, exact comparisons can still be expensive. Small profiles saw essentially no median change.

### Ordinary retrieval and limits

[Three runs per revision](retrieval.json) used the same [frozen retrieval script](../agent-learning/measurements/measure.py), 10,000 synthetic rows, ten rotating queries and 100 measured calls per adapter per run. The median warm p95 was 26.47 ms before and 19.42 ms after for Hermes, 36.77 ms before and 34.57 ms after for MCP. Warm-up hashes, ordered response hashes and mean estimated token counts agreed within each adapter in all six runs. Some runs overlapped the test suite. Individual MCP p95 values ranged from 33.22 to 65.99 ms. **These timings are a regression check. They do not establish a speedup.** The corpus exercises ordinary retrieval, with no correction history. It does not measure reconciliation costs, host truncation or answer quality.

Hermes `auto_extract` remains off by default. With it enabled, [the resolver](../../../src/teresis/hermes_preferences.py) recognizes simple English first-person preferences. It compares a single changed number in the same phrase, or an explicit correction like “Actually, I prefer oat milk in my tea.” An isolated “Actually, use oat milk” still lacks a target. Direct unkeyed writes have no new language inference. Use an explicit key or ID when the application knows the property.

A correction needs one eligible auto-extracted row. The event digest lives in the local store and is created lazily. It has no retrospective record of deliveries made before the change. Without stable identities and comparable times, replay and chronology cannot be reconstructed reliably. Separately retained dialogue, synced copies and backups have their own lifetimes.

### Reproduce the results

From the checkout root, run the automated cases below. Each uses disposable data. The three linked probe notes above include standalone snippets to inspect the exact output on both revisions.

```sh
PYTHONPATH=src python3 -m unittest tests.test_preference_switch tests.test_complete_context tests.test_memory_defaults
PYTHONPATH=src python3 docs/research/memory-core/measure_writes.py
```

To repeat the latency comparison, point the same script at each source tree. Run each iteration in a new directory because the script writes profiles. The recorded order was old, new, new, old, old, new. The command uses the rebased baseline, which includes past-session search.

```sh
root=$PWD
work=$(mktemp -d)
mkdir "$work/old"
git archive a9eb446 src | tar -x -C "$work/old"
for run in old1 new1 new2 old2 old3 new3
do
    case "$run" in
        old*) src="$work/old/src" ;;
        new*) src="$root/src" ;;
    esac
    mkdir "$work/$run"
    (cd "$work/$run" && PYTHONPATH="$src" python3 "$root/docs/research/agent-learning/measurements/measure.py" > result.json)
done
```

For ordinary use, [configure capture and review](../../guide.md#auto-capture-trust) or [edit a shared block](../../guide.md#edit-a-shared-block). For recurring work, [turn on a persistent goal](../../persistent-goals.md). The switch scenarios above need neither a goal nor a background worker.
