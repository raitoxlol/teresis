# Try a handoff that changes its mind

This exercise runs against the existing CLI. An editor offers the last step of a web guide to another client. A print edition replaces the web brief before the new agent starts. Watch the suggested action change from accepting the task to inspecting the decision. Both clients use the same local store.

Run the block from the repository root in Bash. It creates a temporary database with two test identities. The parentheses keep your shell's configuration unchanged. It sends no data to a model. The task, evidence and lesson are fictional and written by hand. I ran this exercise on revision `44122a0`.

```bash
(
set -euo pipefail
lab=$(mktemp -d)
export TERESIS_DB="$lab/atlas.db" HOME="$lab" PYTHONPATH="$PWD/src"
export PYTHONDONTWRITEBYTECODE=1
unset TERESIS_WEIGHTS TERESIS_EMBED TERESIS_RERANK
atlas_memory() { python3 -m teresis "$@"; }
atlas_id() { python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'; }
scope=project/atlas

atlas_memory clients grant editor "$scope" --write
atlas_memory clients grant next-agent "$scope" --write
brief=$(atlas_memory remember 'This edition is a web guide with one reading column.' \
  --key edition --kind preference -s "$scope" --json | atlas_id)
task=$(atlas_memory remember 'Continue the web guide. The introduction is ready. Review the captions.' \
  -s "$scope" --json | atlas_id)
lesson=$(atlas_memory remember 'Check captions in a narrow view.' --kind lesson \
  --when 'Editing a web guide' --how 'Review the draft at 360 pixels' \
  --check 'Every caption fits' --lesson-source 'Guide review 17' \
  --exception 'This edition is for print' -s "$scope" --json | atlas_id)

atlas_memory handoff offer_review "$task" --client editor -s "$scope"
basis=$(printf '[[{"source_id":"%s","rule":"receipt"}]]' "$brief")
atlas_memory decision record "$task" --basis "$basis" --client editor -s "$scope"
atlas_memory resume --client next-agent -s "$scope"
atlas_memory --client next-agent lesson evaluate "$lesson" --observed 'Editing a web guide'
atlas_memory --client next-agent lesson evaluate "$lesson" --observed 'Editing a web guide' --no-exception-present

atlas_memory remember 'The new edition is for print. Follow the print specification.' \
  --key edition --kind preference -s "$scope"
atlas_memory resume --client next-agent -s "$scope"
atlas_memory --client next-agent lesson evaluate "$lesson" --observed 'Editing a print guide' --exception-present
printf 'Disposable database in %s\n' "$lab"
)
```

## Four observations

1. **The first resume offers a next action.** The second client can accept the task. Reading the report leaves ownership unchanged. This is an existing capability of [project resume](../../guide.md#return-to-a-project).
2. **Knowing the condition is insufficient.** The first lesson evaluation returns `not_applicable` because nobody cleared the exception. The second returns `apply` with a step, a check and the source. In a real job the observer must inspect the brief before claiming the exception is absent.
3. **The second resume recommends inspection.** Replacing the keyed brief breaks the original receipt supporting this handoff. The original offer stays available for inspection. The new brief is visible. The former suggested action cannot proceed until the basis is supported.
4. **Task support and lesson applicability are separate.** The lesson may still appear by title. Evaluation on a print guide withholds the procedure. The two checks answer different questions. Is this handoff still supported? Does this lesson apply to the current work?

## Experiments to try

| Change to the exercise | What it tests |
| --- | --- |
| Omit the `decision record` command. | Can the store infer that this task depended on the edition? Existing handoff support depends on an explicit link. |
| Keep the web brief but declare the exception present during evaluation. | Can a task stay valid while the suggested procedure is unsuitable? |
| Revoke the receiving client's only project grant before the last resume. | The named client should lose project access. The local database owner retains control. |
| Change the lesson to refer to a particular build. | Does a successful check on the previous build prove the new one passed? A text match alone cannot establish artifact identity. |

The design for #3, #4 and #7 begins where this exercise stops. It asks how Teresis could derive an edition preference from actual choices, propose the caption check from verified work and test which presentation helps a different model follow it. The authoritative handoff and the owner's ability to correct it already have a place in the product.

[Field guide](README.md) · [Structured lessons](../../structured-lessons.md) · [Decision support](../../guide.md#rechecking-decisions-after-a-source-changes)
