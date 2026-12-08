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

Teresis stores the object in `meta.lesson` and adds the trigger and steps to searchable content. Recall, context, and Hermes prefetch show the fields alongside the summary within their existing budgets. JSON exports and vault notes retain the fields. In a vault note, edit the summary in the body and the lesson fields in the JSON string under `teresis_lesson`. Run `teresis vault import` to apply your edits.
