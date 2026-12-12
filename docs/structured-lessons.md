# Structured lessons

Set `kind` to `lesson` to record a procedure you learned. Give it a short summary you can recognize in recall.

```sh
teresis remember 'Recover the pump' --kind lesson \
  --trigger 'Amber indicator flashes' \
  --step 'Read the tachometer' \
  --step 'Close the bypass' \
  --check 'Confirm pressure is steady' \
  --why 'This isolates the return loop' \
  --dead-end 'Resetting the panel only clears the indicator'
teresis recall tachometer
```

For MCP, pass the optional `lesson` object to `memory_remember` with `kind: "lesson"`.

```json
{
  "content": "Recover the pump",
  "kind": "lesson",
  "lesson": {
    "trigger": "Amber indicator flashes",
    "steps": ["Read the tachometer", "Close the bypass"],
    "checks": ["Confirm pressure is steady"],
    "why": "This isolates the return loop",
    "dead_ends": ["Resetting the panel only clears the indicator"]
  }
}
```

Every field is optional. Repeat `--step`, `--check`, and `--dead-end` to add entries in order. Include the reason you rejected each approach in its dead-end entry. A plain lesson needs only `content` and `kind`.

Teresis stores the object in `meta.lesson` and indexes the trigger and steps alongside the summary. Recall, context, and Hermes prefetch show the fields within their existing budgets. JSON exports and vault notes retain the fields. When a structured lesson is too large for an MCP reply, the reply keeps the memory and reports `lesson_omitted`. The `omitted` count reports whole results left out of the reply.

In a vault note, edit the summary in the body and the lesson fields in the JSON string under `teresis_lesson`. To clear all lesson fields, remove that property or set it to `"{}"`. Run `teresis vault import` to apply your edits. A managed lesson note can still be restored from its Markdown file after you clear all its fields.

Named MCP and Hermes launches use the owner's scope grants for lessons. For direct CLI use, put
`--client ID` before the command. A named client needs read access to recall or export lessons,
and write access to save, revise, forget, or import them. Named vault commands require
`--scope`; the scope and its descendants define the part of the vault covered by the command.

## Accountable lessons

Use `when`, `how`, `check`, and `source` in the lesson object to require an applicability
check. Use `exception` for a condition that blocks the procedure. The CLI uses
`--when`, repeated `--how` and `--check`, `--lesson-source`, and `--exception`.
Accountable lessons and the original trigger-and-steps format are both supported.

```sh
teresis remember 'Recover the pump' --kind lesson \
  --when 'Amber indicator flashes' --how 'Open the return valve' \
  --check 'Confirm pressure is steady' --lesson-source 'Pump log entry 14' \
  --exception 'Pressure is below the minimum'
teresis lesson evaluate ID --observed 'Amber indicator flashes' --no-exception-present
teresis lesson revoke ID
```

The evaluation compares the confirmed observation with `when`, ignoring case and repeated
whitespace. If the lesson declares an exception, explicitly confirm its absence. The CLI and
the MCP `memory_lesson` tool return the procedure with `apply`. A mismatch, pending review,
or an unchecked exception returns `not_applicable`. Revocation requires write access and
returns `revoked` on subsequent evaluations of that ID. Recalls show the condition and
verification. Use the apply result to retrieve the procedure.
