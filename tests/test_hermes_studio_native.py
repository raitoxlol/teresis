"""Real Hermes directory plugin and Studio share a private native journal."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path

FIRST = "The lantern color is cobalt."
SECOND = "The lantern color is violet."
THIRD = "The lantern color is amber."


def exercise_hermes(phase):
    from agent.memory_manager import MemoryManager
    from plugins.memory import load_memory_provider

    manager = MemoryManager()
    provider = load_memory_provider("teresis", register_skills=False)
    assert provider is not None, "Hermes did not load Teresis"
    manager.add_provider(provider)
    manager.initialize_all("studio-test", platform="cli")

    def call(tool, **args):
        result = json.loads(manager.handle_tool_call(tool, args))
        assert "error" not in result, result
        return result

    try:
        assert provider._store.native_journal
        assert provider._store.path == Path.cwd() / "teresis" / "memory.agent"
        if phase == "mirror":
            from tools.memory_tool import MemoryStore, memory_tool

            builtin = MemoryStore()
            builtin.load_from_disk()

            def commit(**args):
                result = memory_tool(store=builtin, **args)
                assert json.loads(result)["success"], result
                manager.notify_memory_tool_write(result, args)
                return result, args

            commit(action="add", content=FIRST)
            correction = commit(action="replace", old_text=FIRST, content=SECOND)
            assert provider._store.browse()[0][0].text == SECOND
            deletion = commit(action="remove", old_text=SECOND)
            assert provider._store.browse()[1] == 0
            commit(action="add", content=FIRST)
            current = provider._store.browse()[0][0]
            manager.notify_memory_tool_write(*correction)
            assert provider._store.browse()[0][0].id == current.id
            commit(action="replace", old_text=FIRST, content=SECOND)
            manager.notify_memory_tool_write(*deletion)
            assert provider._store.browse()[0][0].text == SECOND
            commit(operations=[{"action": "replace", "old_text": SECOND, "content": FIRST},
                               {"action": "replace", "old_text": FIRST, "content": THIRD}])
            rows, total = provider._store.browse()
            assert total == 1 and rows[0].text == THIRD
        elif phase == "create":
            call("memory_remember", key="lantern", content=FIRST)
        else:
            rows = call("memory_recall", query="lantern")["memories"]
            expected = SECOND if phase == "update" else THIRD
            assert [(row["key"], row["content"]) for row in rows] == [("lantern", expected)], rows
            if phase == "update":
                call("memory_update", id=rows[0]["id"], content=THIRD)
    finally:
        manager.shutdown_all()


@unittest.skipUnless(os.environ.get("HERMES_NATIVE_SOURCE"), "requires a Hermes checkout")
class HermesStudioNativeTests(unittest.TestCase):
    def _profile(self):
        # Only the Studio process imports teresis directly. The Hermes subprocess
        # discovers the copied directory plugin under its own package name.
        if find_spec("teresis._mmap_native") is None:
            self.skipTest("native extension required")
        from teresis.hermes_setup import install

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        journal = home / "teresis" / "memory.agent"
        install(home)
        (home / "config.yaml").write_text(
            "memory:\n  provider: teresis\nplugins:\n  teresis:\n    db_path: '$HERMES_HOME/teresis/memory.agent'\n"
        )
        env = {**os.environ, "HOME": str(home), "HERMES_HOME": str(home), "XDG_DATA_HOME": str(home / "data"),
               "PYTHONPATH": str(Path(os.environ["HERMES_NATIVE_SOURCE"]).resolve())}
        env.pop("TERESIS_DB", None)

        def hermes(phase):
            result = subprocess.run([sys.executable, __file__, phase], cwd=home, env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, f"{phase}: {result.stdout}\n{result.stderr}")

        return home, journal, hermes

    def test_builtin_memory_delayed_events_and_batches(self):
        _, _, hermes = self._profile()
        hermes("mirror")

    def test_restarted_hermes_edits_studio_revision_and_rejects_stale_save(self):
        from teresis.journal_memory import JournalMemory
        from teresis.ui import make_handler

        home, journal, hermes = self._profile()
        hermes("create")
        self.assertTrue(journal.is_file())
        self.assertFalse(journal.read_bytes().startswith(b"SQLite format 3"))
        store = JournalMemory(journal)
        self.addCleanup(store.close)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, "studio-test"))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.shutdown)

        def studio(path, body=None, status=200):
            client = HTTPConnection(*server.server_address, timeout=10)
            try:
                client.request("GET" if body is None else "POST", path,
                               None if body is None else json.dumps(body),
                               {"Authorization": "Bearer studio-test", "Content-Type": "application/json"})
                response = client.getresponse()
                data = response.read()
                self.assertEqual(response.status, status, data)
                return json.loads(data)
            finally:
                client.close()

        first, = studio("/api/recall?q=lantern")
        self.assertEqual(first["content"], FIRST)
        second = studio("/api/memories/" + first["id"], {"content": SECOND, "expected_revision": first["revision"]})
        hermes("update")
        studio("/api/memories/" + second["id"], {"content": FIRST, "expected_revision": second["revision"]}, 409)
        third, = studio("/api/recall?q=lantern")
        history = studio("/api/memories/" + third["id"])["history"]
        self.assertEqual([r["content"] for r in history], [FIRST, SECOND, THIRD])
        hermes("verify")
        for folder in (journal.parent, home / "data" / "teresis"):
            self.assertEqual(list(folder.glob("*.db*")), [])
            self.assertEqual(list(folder.glob("*.sqlite*")), [])


if __name__ == "__main__":
    exercise_hermes(sys.argv[1])
