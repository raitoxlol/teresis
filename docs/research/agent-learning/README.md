# Keeping a goal alive across agent switches

You give an agent an ongoing job. **Keep our public guides readable on a phone after every release.** It fixes one guide, records what failed and waits for another preview. You close the chat. Tomorrow you switch agents and type **continue**.

The useful answer is short. “Guide A passed. Guide B has a clipped caption at 360 px. The new print edition is exempt.” The new agent can show the evidence, tell you which work is already claimed and pick up an eligible task. If yesterday's test arrives late, it belongs to yesterday's artifact. The next release is still part of the same goal.

Start with [the persistent agent field notes](persistence.md), based on LangChain's [Building Persistent Agents](https://www.langchain.com/blog/building-persistent-agents). They walk through a second example using Teresis's own retrieval performance as the ongoing goal.

Three ideas support this responsibility. **#3** learns exactly what you chose. **#4** learns what caught a real mistake. **#7** tests which evidence helps the next agent act correctly. The [reviewed design proposal](../../superpowers/specs/2026-12-14-agent-learning-design.md) specifies the boundaries, integration points and release criteria. Start with [the working handoff and owner guide](../../persistent-goals.md) for the implemented subset. The comparisons and experiments below describe what to try next.

## Reading paths

| If you have… | Start here | What you will learn |
| --- | --- | --- |
| A recurring responsibility | [Persistent agents](persistence.md) | Design the goal, follow-ups, delayed results, interruptions and evidence that survive a change of host. |
| Five minutes | [Run a handoff](lab.md) | Use two named clients, replace a brief and see the suggested next step change today. |
| A product decision | [Cloud memory systems](cloud.md) | Which parts of extraction, consolidation, profiles, retrieval and deletion belong in Teresis. |
| A visual example or a noisy edit history | [Learning taste](taste.md) | Separate what someone liked from everything else in the artifact. Design comparisons that distinguish competing explanations. |
| Logs from completed agent jobs | [Learning from failure](learning.md) | Turn verified outcomes and failed attempts into small, conditional, retractable procedures. |
| Several different consuming models | [Choosing context](context.md) | Make the same meaning work across hosts. Run paired tests, keep exceptions intact and account for caching and cost. |
| A latency problem | [Performance study](performance.md) | Reproduce the measurements, understand two tempting shortcuts and identify where optimization could preserve results. |

## What has already been done elsewhere

[Zep Agent Skills](https://help.getzep.com/agent-skills) already learns cited procedures from runs. [Midjourney](https://docs.midjourney.com/hc/en-us/articles/32433330574221-Personalization) gives people distinct, evolving taste profiles. [AWS](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-user-prompt.html) publishes separate instructions for extracting preferences and reconciling them with existing memory. [Hindsight](https://github.com/hindsightai/hindsight/blob/main/skills/hindsight-docs/references/developer/api/operations.md) revisits conclusions when supporting material disappears.

The opportunity worth testing is **transfer with exceptions**. Can one person's approved decisions improve a different model's work on an unfamiliar task, stay out of the wrong task and stop influencing future work when withdrawn? A positive result needs comparisons against the strongest alternatives under the same conditions. These notes draw from public documentation, source and studies. We did not run head-to-head trials against hosted products.

## Ten decisions ranked by impact on a mid-task switch

This ranks mechanisms inside the three selected ideas. The order reflects the cost of failure for the receiving agent. Items near the top can make a correct continuation impossible. Each row has a test that can overturn the recommendation.

| Rank | Decision | What to borrow | Test it by changing one thing |
| ---: | --- | --- | --- |
| 1 | Carry the goal, waiting conditions and current task across hosts. | [Teresis project resume](../../../src/teresis/project.py) and [versioned task offers](../../../src/teresis/handoff.py). | Crash the worker. The new agent sees the goal and pending check without repeating the last action. |
| 2 | Let corrections interrupt active work. | [Hindsight consolidation](learning.md) and [decision support](../../guide.md#rechecking-decisions-after-a-source-changes). | Replace the edition during a run. The late result cannot certify the replacement. |
| 3 | Preserve what someone chose, what they rejected and the unknowns. | [Midjourney, Adobe and Spotify](taste.md). | Keep the typeface and vary density alone. A choice about type must leave density open. |
| 4 | Turn a verified failure and repair into one reusable check. | [Zep, Letta and ReasoningBank](learning.md). | Change the packaging backend. The useful check should travel farther than the original repair command. |
| 5 | Distinguish who made a judgment from who recorded it. | [Honcho perspectives and AWS preference extraction](taste.md). | Let two agents quote one editor's correction ten times. Count one choice. |
| 6 | Learn when the same advice would be wrong. | [Structured lessons](../../structured-lessons.md) and [interaction preference tests](https://arxiv.org/abs/2610.30485). | Give nearly identical prompts for a guide and a dashboard. Inspect the first edit on each. |
| 7 | Make the evidence visible at review time. | [Profile history and memory controls](taste.md). | Remove the example that supplied one clause. The explanation, template and next delivery must lose that clause. |
| 8 | Optimize the receiving model's first action. | [DSPy, GEPA and LangMem](context.md). | Hold the records fixed and change only their presentation. Compare the resulting artifacts blindly. |
| 9 | Wake on a relevant event and review progress between runs. | [Persistent agent scheduling](persistence.md) and [profile refresh](cloud.md). | Deliver one event twice, then miss three check-ins. Expect one event and one catch-up. |
| 10 | Spend fewer tokens and milliseconds where the result is equally good. | [Provider caching](context.md) and the [local profiles](performance.md). | Change model revision, use a cold store and repeat with new prompts. Count the full cost through a successful action. |

Performance work starts immediately because it needs a clean baseline. Its position here reflects a constraint on the result. A fast handoff that loses the user's latest instruction fails the test.

## One example, from observation to correction

Suppose an editor works on Atlas. The following is a hypothetical review history. It illustrates what a maintainer should be able to reconstruct from stored evidence.

| Event | What Teresis may conclude | What it must leave undecided |
| --- | --- | --- |
| A. The editor chooses a cover with a serif title and fewer cards. | That cover won this comparison. | Which difference mattered. |
| B. A second review changes only the title. The editor picks the serif face for public guides. | The editor has identified an attribute and a boundary. | Whether dashboards or every future publication should inherit it. |
| C. A reviewer asks to keep a dense dashboard grid. | This dashboard needs a grid. | Whether that reviewer speaks for the editor's personal taste. |
| D. A mobile caption check fails on draft 4 and passes on draft 5 after two edits. | The check detected a problem and the later artifact passed. | Which edit fixed it and whether the check helps other work. |
| E. The owner approves a condition and the check passes on relevant earlier cases. | The bounded lesson is eligible for the ordinary renderer after its preconditions are confirmed. | Whether an example is worth sending to this model. |
| F. A new host has no verifiable model version. | Use current approved records and the task's pending check in the standard presentation. | Which format would improve that host's output. |
| G. The editor switches the edition to print. | Recheck the dependent task and withhold the web procedure. | A new print procedure. No evidence has established one. |

An owner-facing explanation after F could say, “You selected serif titles for Atlas public guides in review B. The narrow-screen check caught a clipped caption in D. This client received the standard text because its model version was unavailable.” After G the receipt describes a past delivery. It cannot authorize another one.

Now delete B. The initial cover choice in A still exists. The attribution to the typeface must disappear from derived guidance because A also changed the layout. Retaining the same claim with lower confidence would preserve the very inference the deletion removed.

## How to find out whether this beats simpler memory

Use the same receiving agent, initial workspace and user prompt across conditions. For the switch, measure a correct first action without a recap. For the ongoing responsibility, count eligible releases that pass all required checks and record missing results. Also measure time until that action, corrections before acceptance, unwanted interventions, repeated failures, total spending per successful task and decisions that should have been withheld.

1. Run the work with ordinary task state alone, current Teresis, a short owner-written profile and the proposed system. Keep binding user requirements in every condition.
2. Remove learned preferences, procedures and model-specific formatting one at a time. If a handwritten paragraph performs equally well, identify the cases where automation saves review effort before adding complexity.
3. Separate tasks seen before from new work. Include near-identical requests that require opposite actions. Switch in both directions. Include unknown models, revoked sources, changed code and ambiguous tasks.
4. Compare hosted alternatives only with a consented or synthetic dataset, equivalent evidence, matched tool budgets and recorded product configurations. Publish missing capabilities and failures. Compare quality, cost and time separately.
5. Keep the original and the rejected candidates. Publish the split, scoring instructions and anonymized cases when permitted. A negative result is useful if it shows which feature to drop.

A particularly valuable result would be fewer corrections on new tasks **and** fewer misplaced preferences on the exceptions. The [profile experiment](performance.md) provides an engineering starting point. The cross-model outcome study still needs to be run.
