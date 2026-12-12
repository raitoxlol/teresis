"""Try a project interruption and recovery in a temporary offline database."""

from pathlib import Path
from tempfile import TemporaryDirectory

from teresis import MemoryStore

SCOPE = "project/atlas"


def run(path: Path) -> None:
    with MemoryStore(path, embedder=None, reranker=None) as store:
        original = store.remember("We meet at North Pier on Friday.", key="meeting", scope=SCOPE)
        store.project(SCOPE).checkpoint("before-trip")

    with MemoryStore(path, embedder=None, reranker=None) as store:
        store.remember("We meet at North Pier on Saturday.", key="meeting", scope=SCOPE)
        store.remember("The last ferry leaves at 6 pm.", scope=SCOPE)
        project = store.project(SCOPE)
        changes = project.resume(since="before-trip")["changes"]
        for row in changes["items"]:
            print(row["change"], row["content"])
        answer = project.ask("Where do we meet?")
        print(answer["text"])

        # In a real app, show both versions and wait for the user to confirm.
        plan = project.preview_restore(original.id)
        print("Replacing", plan["current"]["content"], "with", plan["source"]["content"])
        result = project.restore(original.id, plan["token"])
        print("Versions kept", len(store.history(result["id"])))
        report = project.check_citations(answer["items"])
        print("Previous citation", report["items"][0]["status"])
        print(project.ask("Where do we meet?")["text"])


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory) / "atlas.db")
