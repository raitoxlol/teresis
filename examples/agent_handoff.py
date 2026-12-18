"""Pass revision IDs between agents, not cached instructions or contact details."""

from pathlib import Path
from tempfile import TemporaryDirectory

from teresis import MemoryStore, clients
from teresis.witness import recall_evidence

SCOPE = "project/atlas"
QUESTION = "Who approves the Nightingale rollout?"


def handoff(project):
    evidence = recall_evidence(project, QUESTION)
    for item in evidence["items"]:
        print(item["id"], item["content"])
    return [{key: item[key] for key in ("scope", "id", "revision")} for item in evidence["items"]]


def run(path: Path):
    with MemoryStore(path, embedder=None, reranker=None) as writer:
        clients.grant(writer, "reviewer", SCOPE, write=False)
        writer.remember("The Nightingale rollout requires sign-off from Blue Otter.",
                        scope=SCOPE, key="release")
        writer.remember("Priya is on call.", scope=SCOPE, key="contact", meta={"title": "Blue Otter"})
        refs = handoff(writer.project(SCOPE))
        writer.remember("Kai is on call.", scope=SCOPE, key="contact", meta={"title": "Blue Otter"})

    with MemoryStore(path, read_only=True, embedder=None, reranker=None) as reader:
        project = reader.project(SCOPE, client="reviewer")
        if not refs or not project.check_citations(refs)["all_current"]:
            print("Handoff changed. Refreshing before acting:")
            refs = handoff(project)
        with MemoryStore(path, embedder=None, reranker=None) as writer:
            writer.forget(scope=SCOPE, key="contact")
        if not refs or not project.check_citations(refs)["all_current"]:
            print("Evidence changed again. Ask for confirmation rather than using the old contact:")
            handoff(project)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory) / "handoff.db")
