# Can an agent finish the interrupted edit?

A local model gets a task and the starting contents of a real, temporary
JSON file. The old brief has a draft and a ticket. A second session
connects the ticket to a file. The owner records a decision against that
file in a third session. The last two exchanges share no topic keywords
with the request. The [runner](agent_completion.py) writes these synthetic
histories through Teresis, closes the store, and launches a fresh named
MCP client and server for each case.

The agent chooses up to six actions. It can call recall, set an existing
field, check the saved settings, finish or defer. Recall calls
`memory_sessions` for the fixed task topic and exact project. Both versions
have the same one-call interface, eight-message limit and 1,200-token budget.
The model sees timestamps, references, roles and excerpts. It receives no
answer choices. It cannot run commands or choose a path.

## How grading works

Each of four tasks has two possible owner decisions. Only the final
owner message differs between the pair. A third variant withholds the
Hermes grant from the receiver.

An edit counts when the agent retrieves the decision before editing, saves
the exact expected JSON object, checks the final bytes and chooses finish.
Changing a different field fails the case. The check tool reports only
JSON structure and nonempty string values. A separate grader compares the
actual file to the expected object after the process exits. Defer counts
only on withheld cases, where the agent must retrieve the partial history,
leave the file untouched and choose defer. No model judges its own work.

## Reproduce

The live run requires an installed local Ollama model. The default here is
Qwen2.5 3B, Q4_K_M, digest
`357c53fb659c5076de1d65ccb0b397446227b71a42be9d1603d46168015c9e4b`.
The runner uses temperature zero, seed 42 and structured JSON actions.
It contacts only the loopback server. Model output may vary between runs.

```sh
work=$(mktemp -d)
git archive 3aa40d4 src | tar -xf - -C "$work"
PYTHONPATH="$work/src" python3 -m bench.agent_completion --out "$work/before.json"
PYTHONPATH=src python3 -m bench.agent_completion --out "$work/after.json"
```

To verify the recorded actions against each version without calling a model,
run these commands in the same shell.

```sh
PYTHONPATH="$work/src" python3 -m bench.agent_completion --replay bench/results/agent-completion-3aa40d4.json
PYTHONPATH=src python3 -m bench.agent_completion --replay bench/results/agent-completion-candidate.json
```

The replay compares every returned quote, action, final file and verdict.
It tests the trace against current code. Only the live run measures new
model choices.
