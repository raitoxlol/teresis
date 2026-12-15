"""Run a local Hermes-to-MCP switch in a disposable project. No model or host installation needed."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from teresis import MemoryStore, clients, goal_runner
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server

SCOPE = "project/atlas"


def run(directory):
    path = Path(directory) / "demo.db"
    inbox = Path(directory) / "preview.json"
    now = 1800000000

    def open_store():
        return MemoryStore(path, clock=lambda: now, embedder=None, reranker=None)

    with open_store() as store:
        for client in ("editor", "writer", "reviewer"):
            clients.grant(store, client, SCOPE, write=True)
        owner = store.project(SCOPE)
        editor = Server(store, SCOPE, client="editor")
        goal = owner.goal("create", outcome="Keep the public guides readable on phones",
                          metric="Zero clipped captions", interval=3600, learning=True)
        gid = goal["id"]
        for guide in ("A", "B"):
            task = store.remember(f"Check the captions in guide {guide}", key="task-"+guide, scope=SCOPE).id
            editor.call_tool("memory_handoff", {"operation": "offer_review", "id": task})
            owner.goal("link", id=gid, task=task, family="public guide")
        # The two choices are independent editor judgments on earlier work.
        for edition in ("winter", "spring"):
            source = store.remember(f"Layout review for the {edition} guide", scope=SCOPE)
            owner.goal("choice", id=gid, source=source.id, event_id=edition, task=edition,
                       family="public guide", facet="layout", selected="one reading column",
                       alternative="card grid", exception="print and dashboard pages")
        proposal, = goal_runner.tick(owner)["proposals"]
        # Simulate an explicit owner approval. An agent cannot perform this step.
        owner.goal("approve", id=gid, proposal=proposal)
        check = dict(subject="Guide B", digest=hashlib.sha256(b"guide B revision one").hexdigest(),
                     check="captions", width=360)
        owner.goal("manifest", id=gid, version=1, release="web", items=[dict(check, task=task)],
                   observe_until=now+86400)
        provider = TeresisMemoryProvider(dict(db_path=str(path), scope=SCOPE, client="writer"))
        provider.initialize("writer-session", hermes_home=directory)
        try:
            provider.handle_tool_call("memory_handoff", dict(operation="accept", id=task))
            provider.handle_tool_call("memory_goal", dict(operation="progress", id=gid, task=task,
                                      event_id="draft", version=1, done="Rewrote guide B",
                                      next_check="Check the 360px preview"))
            initial = provider.prefetch("continue")
            assert "360 px pending" in initial and "one reading column" in initial
            print("Hermes before interruption\n", initial)
        finally:
            provider.shutdown()
        inbox.write_text(json.dumps([dict(check, id=gid, event_id="run-17", origin="preview",
                                          release="web", observed_at=now, widths=[280, 396])]))
        goal_runner.ingest(owner, inbox)
        abandoned = goal_runner.claim(owner)
        assert abandoned and abandoned["kind"] == "preview"

    # Another host reopens the store after the first host stopped without acknowledging the check.
    now += 70
    with open_store() as store:
        owner = store.project(SCOPE)
        result = goal_runner.tick(owner, source=inbox)
        assert len(result["completed"]) == 1 and not result["failed"]
        assert not goal_runner.tick(owner, source=inbox)["completed"]
        followup, = owner.goal("show", id=gid)["followups"]
        assert followup["task"] == task
        new = Server(store, SCOPE, client="reviewer")
        _, before = new.call_tool("memory_resume", {})
        assert any(t["owner"] == "writer" for t in before["goals"][0]["tasks"])
        owner.goal("transfer", id=gid, task=task, to="reviewer", version=2)
        text, report = new.call_tool("memory_resume", {})
        print("\nMCP after the owner transfers guide B\n", text)
        assert report["next"]["id"] == task
        assert report["next"]["action"] == "repair"
        assert "36 px over" in text and "Check the 360px preview" not in text
        assert "submit" not in text
        assert "one reading column" in report["guidance"]["text"]
        owner.goal("steer", id=gid, task=task, version=3, brief="Guide B is now a print edition")
        updated, report = new.call_tool("memory_resume", {})
        assert "Check the 360px preview" not in updated
        assert report["next"]["id"] != task
        print("\nOnly guide B changed\n", updated)
        owner.goal("pause", id=gid, version=1)
        now += 3*86400
        assert not goal_runner.claim(owner)
        owner.goal("activate", id=gid, version=2)
        assert len(goal_runner.tick(owner)["completed"]) == 1
        owner.goal("close", id=gid, version=3)
        assert not goal_runner.claim(owner)
        print("\nOne catch-up after three days. Goal closed.")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        run(folder)
