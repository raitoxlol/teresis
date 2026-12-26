"""Show how a planner catches a change before saving a reminder."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .store import MemoryStore, Weights
from .witness import recall_evidence


def _check_plan() -> dict:
    scope = "project/atlas"
    with MemoryStore(":memory:", embedder=None, reranker=None, weights=Weights()) as store:
        project = store.project(scope)
        venue = store.remember("The field guide team meets at North Pier.", scope=scope, key="venue")
        time = store.remember("Friday at 9 am", scope=scope, key="schedule", meta={"title": "North Pier"})
        evidence = recall_evidence(project, "When does the field guide team meet?")
        notes = {item["id"]: item for item in evidence["items"]}
        if notes.keys() != {venue.id, time.id}:
            raise RuntimeError("could not find both meeting notes")

        moved = store.remember("Saturday at 10 am", scope=scope, key="schedule", meta={"title": "North Pier"})
        check = project.check_citations([notes[venue.id], notes[time.id]])
        place, schedule = check["items"]
        if place["status"] != "current" or schedule["status"] != "replaced" or schedule["current_id"] != moved.id:
            raise RuntimeError("expected only the meeting time to change")
        current = store.get(schedule["current_id"])
        if current is None:
            raise RuntimeError("could not read the new meeting time")
        return {"venue": notes[venue.id]["content"], "before": notes[time.id]["content"],
                "after": current.content, "citation": schedule["status"]}


def _guarded_reminder(before: str, after: str) -> str | None:
    try:
        from .agent_store import AgentStore, Entry
    except ModuleNotFoundError as exc:
        if exc.name != "teresis._mmap_native":
            raise
        return None

    with TemporaryDirectory() as directory:
        path = Path(directory) / "practice.agent"
        with AgentStore(path) as store:
            initial = store.write("original", [Entry("meeting", before)])
            read = store.observe("draft", "planner", ["meeting", "reminder"], version=initial.revision)
            old = store.get("meeting", at=read.revision)
            store.write("reschedule", [Entry("meeting", after)])

        # Reopen to check that the journal remembers what the planner read.
        with AgentStore(path) as store:
            try:
                store.publish("save-draft", "planner", [Entry("reminder", old.text, [old.id])],
                              receipt=read.revision)
            except ValueError as exc:
                if str(exc) != "pending corrections":
                    raise
            else:
                raise RuntimeError("the outdated reminder was accepted")
            state = store.sync("planner")
            if store.get("reminder").id or len(state.pending) != 1 or state.pending[0].now.text != after:
                raise RuntimeError("expected a correction and no saved reminder")
            current = state.pending[0].now
            ack = store.acknowledge("review", "planner", version=max(state.head, state.receipt))
            store.publish("save-revised", "planner", [Entry("reminder", current.text, [current.id])],
                          receipt=ack.revision)
            saved = store.get("reminder")
            if saved.text != after:
                raise RuntimeError("the revised reminder did not match the new time")
            return saved.text


def run(*, as_json: bool) -> None:
    plan = _check_plan()
    plan["reminder"] = _guarded_reminder(plan["before"], plan["after"])
    if as_json:
        print(json.dumps(plan))
        return
    print("Practice meeting (temporary data)")
    print(plan["venue"])
    print(f"The planner drafted a reminder for {plan['before']}.")
    print(f"The organizer moved the meeting to {plan['after']}.")
    print("Teresis rechecked both notes in SQLite. Only the meeting time changed.")
    if plan["reminder"] is None:
        print("Skipped the reminder check. The optional C++ engine is not installed.")
    else:
        print("After reopening its temporary journal, the C++ engine refused to save the old reminder.")
        print(f"After reviewing the change, the planner saved a reminder for {plan['reminder']}.")
