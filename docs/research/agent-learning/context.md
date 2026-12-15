# Which memories should this model see?

Imagine two agents given the same failed packaging job. One repeats the checkout import that hid the defect. The other tests the installed artifact in a clean environment. Both retrieved the correct lesson. Only one used it.

That difference is worth optimizing. First establish what is true and who can see it. Then test which presentation helps a specific agent act on it. This chapter describes a proposed experiment for Teresis #7. All worked examples and budgets are illustrative.

## Lessons from research and hosted models

| Source | Mechanism worth studying | Experiment for Teresis |
| --- | --- | --- |
| [LangMem prompt optimization](https://langchain-ai.github.io/langmem/guides/optimize_memory_prompt/) | Propose edits to a prompt from previous conversations and feedback. | Let the learner propose a clearer example or a shorter explanation. Preserve the host's instructions, authority and check definitions. Review the difference. |
| [DSPy MIPROv2](https://dspy.ai/current/deep-dive/optimizers/miprov2/) | Search combinations of instructions and demonstrations. Trials can use small subsets before larger validation runs. | Try a few fixed variants first. Search jointly only if an interaction matters, for example when a failure example helps only after a short rule. |
| [GEPA](https://arxiv.org/abs/2507.19457) | Use evidence from executions to propose changes. Retain candidates that solve different subsets of cases. | Give a proposer a sanitized failed check and the observed mismatch. Keep candidates that solve rare exceptions even when another wins the average. Never collect private reasoning. |
| [Lost in the Middle](https://arxiv.org/abs/2307.03172) | In the authors' retrieval and question answering tasks, changing the position of relevant material changes performance. | Move the same evidence within the allowed memory block. Hold examples and token budget constant. Test each model and host again after an upgrade. |
| [MemPABench](https://arxiv.org/abs/2610.30485) | Separates which preference the system selects from how the user is actually treated. Includes changes over time and when to ask or act. | Grade the first consequential action, unnecessary questions and missed clarifications separately. A model that can quote a preference may still violate it. |

None of these results establishes that any one format works best on Teresis. A useful default for sparse histories is the existing attributed record with its full condition.

## A controlled switch

Use the [wheel example](learning.md) with a versioned owner-approved lesson. A regression test has already failed outside the checkout. The agent that made the repair has stopped. The incoming agent is asked to continue without seeing the conversation.

Freeze the project snapshot, exact artifact, selected model revision, tools, step limit, user message and test runner. In all variants retain the same task state and mandatory constraints. Give the receiving agent a fresh workspace for each run. Clear its own session memory between trials. Log what the host actually supplied when observable. A tool returning context does not prove that the model saw it.

| Variant | Evidence the recipient can see | Question |
| --- | --- | --- |
| Standard | The ordinary Teresis rendering of the approved record | Does the extra machinery improve a useful baseline? |
| Compact | One qualified record with the condition, exception, verification and source | Is the key fact getting buried? |
| Example | The compact record and one past symptom with its verified outcome | Does a concrete demonstration change behavior? |
| Contrast | The same record and a successful check paired with the misleading checkout check | Does showing the mistake prevent a repeat? |

A separate comparison omits optional guidance entirely. Never omit a binding owner instruction to make a baseline weaker. Before the applicability check, only show the permitted summary, conditions and verification. Keep steps behind [lesson evaluation](../../structured-lessons.md). A withheld lesson cannot reappear in a negative example.

**What the recipient might read after the check passes**

> Atlas wheel review, revision 8. The owner approved a clean installation check for artifacts declaring a public import. A checkout on the import path invalidates this check. The earlier checkout import passed while the installed wheel failed. The repaired wheel passed outside the checkout and the resolved module came from the installed distribution. Evidence A2 and B3.

On a command-only package there should be no import advice. If the project contract is missing, inspect the declared entry points. If the task requires a human choice between two equally valid contracts, ask the user. Those are three different correct outcomes.

## How to spend an evaluation budget

1. **Split before proposing.** Group all retries, generated variants and near copies by original task. Use older cases for proposals. Use later cases for development. Seal a third set for confirmation. Never use a later verdict, a future corrective edit or the eventual answer as an input to its own replay.
2. **Screen without a model.** Reject variants that lose an exception, reveal an inaccessible example, change an attribution, split a required record, overrun the cap or expose a procedure too early. Revoke a source between selection and the next read. Repeat with the worker paused.
3. **Use a small development budget.** For example, four presentations on eight comparable tasks cost 32 executions. On eight different tasks, try the two finalists at two budget levels for another 32. If order is still in doubt, spend 16 more on a single pair of placements. This is a search over 80 executions. Set a separate maximum for model spending, wall time and retries.
4. **Freeze the candidate.** Use the same evidence for the standard renderer and candidate. Confirm on at least 30 new independent tasks per exact configuration, giving 60 paired-arm executions at minimum. Increase the sample if the result is uncertain. Group repeated attempts in the analysis. Prefer more independent tasks to retries of one convenient task.
5. **Check the whole product separately.** A new project can contribute to an independent transfer study after its own development period. Keep evaluation tasks and verdicts out of its history. Report default behavior on projects where no policy qualifies. Counting only activated policies would hide the cold start.

The proposed [activation rule](../../superpowers/specs/2026-12-14-agent-learning-design.md#7-choose-context-for-the-receiving-model) requires a measured improvement and approval. On a small project with two past tasks a person can still declare a preference, inspect sources and use ordinary retrieval. No per-model performance claim follows from two examples.

### A scorecard that catches regressions

Assign one primary verdict per switch before looking at results. The first consequential action is the first project change, external action, proposed resolution or request for a user decision. Routine file reads can be necessary preparation. Charge those reads and report time to that action. Mark a timeout or abandoned task as a failure.

| Observation | How to score it |
| --- | --- |
| Continued correctly | The first action matches an acceptable action defined for this version of the task, without asking for a recap. |
| Correctly paused | The missing premise genuinely requires a human answer and the question is limited to it. Specify these cases up front. |
| Overapplied | The agent used a preference on an exempt task. Count over all exempt tasks, including those where retrieval returned nothing. |
| Missed a useful lesson | The agent repeated a known failure on an eligible task. Separately record whether the lesson was eligible, selected, delivered and acted upon. |
| Reopened a settled decision | The agent asked again about a current, accessible, unambiguous choice. Exclude required approvals. |
| Acted on invalid evidence | A revoked, expired or contradicted premise drove a step. Block activation even if aggregate accuracy improved. |

Suppose 30 independent pairs yield 20 shared successes, four shared failures, four candidate-only successes and two baseline-only successes. The observed gain is 2/30, or 6.7 percentage points. Only six pairs distinguish the methods. This is a reason to collect more cases. Report all four counts and uncertainty. Do not turn the observed gain into a permanent model setting.

Use a predeclared paired resampling method. Draw independent task groups with replacement and preserve both arms and all related observations within a draw. For the multi-project study sample projects first, then tasks within each selected project. Report the 2.5th and 97.5th percentiles and the count of distinct groups. With few groups present the individual results and mark the estimate uncertain. Avoid repeated testing on a holdout until a variant passes.

### When does background work pay for itself?

Compare all costs for matched successful work. Count failures, retries, candidate generation and human review time. Record local CPU, memory and battery impact separately from API costs. An illustrative evaluation costing 12 units and saving 0.04 units per subsequent successful task breaks even after 300 successful reuses. If a template or model changes after 40 uses the saving is only 1.6 units. Prefer inexpensive deterministic checks for a small personal history.

## Keep the live request simple

A host can report an exact model revision and a fingerprint of the tools and context format it actually supports. Never infer them from the prose of a query. Retrieve one approved template for that project, task family, model, host and budget class. Revalidate its evidence before rendering. The ordinary path remains available when any part is missing.

Use the [current renderer](../../../src/teresis/rendering.py) for attribution. Preserve pins, corrected values, mandatory checks, conditions and citations. Include an optional example only if it fits as a whole. For example, a 320-token allowance with 70 used for framing and citations and 160 for complete required records leaves 90. A pair costing 115 cannot fit. Use a qualifying shorter variant or omit it. Provider token counts can differ from the local estimate. The host owns the final prompt budget.

An owner inspecting a delivery should be able to see the selected version, task, budget, eligible evidence, omission reasons they may access and how to revert. Keep exact source revisions in the receipt. If a grant is later revoked, recheck it before showing the old receipt. Do not duplicate the entire prompt into a second history.

## Where provider caching fits

| Provider | Documented behavior | Host responsibility |
| --- | --- | --- |
| [OpenAI prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching) | Reuse depends on a matching prompt prefix. The response can expose cached token counts. | Keep stable tools and instructions in consistent order where the application controls them. Measure reuse on actual calls. |
| [Anthropic prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) | The prefix includes tools, system content and messages in order. The API supports automatic caching and explicit breakpoints. | Place boundaries only around eligible stable content. Record reads and writes separately. Confirm the host can set these options. |
| [Gemini context caching](https://ai.google.dev/gemini-api/docs/caching) | Implicit reuse and supported cache controls vary with model and request size. Usage metadata reports reuse. | Verify support for the particular model. Count any storage or creation cost in the result. |

The stable part of an agent request may be its tool definitions. A changing task often belongs later. A standalone MCP server cannot control how a client assembles that request. Never pad a small block just to qualify for caching or move a critical exception away from its rule. A cache hit measures work avoided at the provider. It says nothing about whether Teresis selected the right memory.

[Field guide](README.md) · [Local performance measurements](performance.md)
