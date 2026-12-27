"""Private native Hermes memory, exercised independently of the SQLite provider."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import teresis
from teresis.hermes import TeresisMemoryProvider
from teresis.hermes_agent import JournalProvider, journal_path, validate_settings
from teresis.hermes_install import activate

NATIVE = find_spec("teresis._mmap_native") is not None
DB = "$HERMES_HOME/teresis/memory.agent"


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "profiles/work"
        self.home.mkdir(parents=True)
        self.path = self.home / "teresis/memory.agent"
        env = patch.dict(os.environ, {"HERMES_HOME": str(self.home), "XDG_DATA_HOME": tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_explicit_path_never_falls_back(self):
        p = TeresisMemoryProvider({"db_path": DB})
        self.assertIsInstance(p, JournalProvider)
        with patch.object(p, "is_available", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "native wheel"):
                p.initialize("s", hermes_home=self.home)
        self.assertFalse(self.path.parent.exists())

    def test_implicit_choice_preserves_existing_data(self):
        with patch("teresis.hermes._load_config", return_value={}):
            self.assertEqual(isinstance(TeresisMemoryProvider(), JournalProvider), NATIVE)
            self.path.parent.mkdir(mode=0o700)
            self.path.with_suffix(".db").touch()
            self.assertNotIsInstance(TeresisMemoryProvider(), JournalProvider)
            self.path.touch(mode=0o600)
            with self.assertRaisesRegex(ValueError, "plugins.teresis.db_path"):
                TeresisMemoryProvider().initialize("s", hermes_home=self.home)
            self.assertNotIsInstance(TeresisMemoryProvider({"db_path": "$HERMES_HOME/teresis/memory.db"}), JournalProvider)

    def test_native_configuration_fails_closed(self):
        for name, value in (("client", "app"), ("scope", "team"), ("share_user_scope", True),
                            ("extra_scopes", "other"), ("embed", "ollama"), ("capture_turns", True),
                            ("auto_extract", "true"), ("prefetch_k", 32), ("prefetch_budget_tokens", -1)):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                validate_settings({name: value})
        self.assertFalse(self.path.parent.exists())

    def test_journal_requires_a_private_profile_directory(self):
        with self.assertRaisesRegex(ValueError, "private"):
            journal_path(self.home, "/shared/memory.agent")
        self.path.parent.mkdir(mode=0o700)
        self.path.parent.chmod(0o755)
        with self.assertRaises(PermissionError):
            journal_path(self.home)
        self.path.parent.chmod(0o700)
        self.path.symlink_to(self.home / "other.agent")
        with self.assertRaises(PermissionError):
            journal_path(self.home)
        self.path.unlink()
        self.path.parent.rmdir()
        self.path.parent.symlink_to(self.home)
        with self.assertRaises(PermissionError):
            journal_path(self.home)

    def test_activation_checks_settings_before_installing(self):
        values = {"plugins.teresis": {"capture_turns": True}}

        def run_cli(args, **_):
            op, *tail = args[4:]
            if op == "path":
                return subprocess.CompletedProcess(args, 0, str(self.home / "config.yaml"), "")
            if op == "get":
                return subprocess.CompletedProcess(args, 0, json.dumps(values.get(tail[0])), "")
            self.assertEqual(op, "set")
            values[tail[0]] = tail[1]
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch("teresis.hermes_install.shutil.which", return_value="/fixture/hermes"), \
                patch("teresis.hermes_install.subprocess.run", side_effect=run_cli):
            with self.assertRaisesRegex(ValueError, "capture_turns" if NATIVE else "native Teresis wheel"):
                activate("work", self.path)
            self.assertFalse((self.home / "plugins").exists())
            self.assertEqual(list(values), ["plugins.teresis"])
            if NATIVE:
                values.clear()
                self.path.parent.mkdir(mode=0o700)
                self.path.write_bytes(b"TRAG0001truncated")
                self.path.chmod(0o600)
                with self.assertRaisesRegex(ValueError, "verification failed"):
                    activate("work", self.path)
                self.assertFalse(values)
                self.assertFalse((self.home / "plugins").exists())
                self.path.unlink()
                result = activate("work", self.path)
                self.assertEqual(result["backend"], "native")
                self.assertEqual(values, {"plugins.teresis.db_path": str(self.path), "memory.provider": "teresis"})
                self.assertTrue(list(Path(result["plugin"]).glob("teresis/_mmap_native.*.so")))
                self.assertFalse(self.path.exists())


@unittest.skipUnless(NATIVE, "native wheel required")
class NativeToolsTests(unittest.TestCase):
    def test_sparse_mirror_guard_across_providers(self):
        from teresis.agent_store import AgentStore, Entry

        store = self.provider._store
        prefix = "@hermes/memory/"
        text = "Shared office in Kyoto"
        unsafe = "password=" + "a1B2" * 8
        with AgentStore(store.path) as external:
            external.write("seed", [Entry("@hermes/user/a", text), Entry(prefix+"unsafe", unsafe)])
            external.write("pad", [Entry(f"note/{i}", "other") for i in range(4200)])
        other = TeresisMemoryProvider({"db_path": DB})
        self.addCleanup(other.shutdown)
        other.initialize("other", hermes_home=self.home)
        head, row = store.find_exact(prefix, text)
        self.assertIsNone(row)
        with self.assertRaises(ValueError):
            store.find_exact(prefix, unsafe)
        gate = Barrier(2, timeout=10)

        def race(provider):
            find = provider._store.find_exact

            def lookup(p, value):
                result = find(p, value)
                if result[0] == head:
                    gate.wait()
                return result

            with patch.object(provider._store, "find_exact", side_effect=lookup):
                provider.on_memory_write("add", "memory", text)

        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(race, [self.provider, other]))
        self.assertEqual(store._store.browse()[1], 4203)
        other.on_memory_write("remove", "memory", text)
        self.assertIsNone(store.find_exact(prefix, text)[1])
        self.assertEqual(store.find_exact("@hermes/user/", text)[1].key, "@hermes/user/a")


    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "profiles/work"
        self.home.mkdir(parents=True)
        self.provider = TeresisMemoryProvider({"db_path": DB})
        self.addCleanup(self.provider.shutdown)
        # MemoryManager caches routes before calling initialize_all.
        self.routes = {tool["name"] for tool in self.provider.get_tool_schemas()}
        self.provider.initialize("s", agent_identity="work", hermes_home=self.home)

    def call(self, name, **args):
        self.assertIn("memory_" + name, self.routes)
        return json.loads(self.provider.handle_tool_call("memory_" + name, args))

    def test_current_ids_corrections_and_forget(self):
        first = self.call("remember", key="desk", content="Office is in Kyoto")["id"]
        self.assertIn("Kyoto", self.provider.prefetch("Office location"))
        self.assertEqual(self.provider.prefetch("/office"), "")
        self.assertIn("error", self.call("remember", key="desk", content="Office is in Paris"))
        self.assertIn("error", self.call("update", id=first, content=None))
        second = self.call("update", id=first, content="Office is in Nagoya")["id"]
        self.assertIn("error", self.call("forget", id=first))
        self.provider.initialize("restart", hermes_home=self.home)
        self.assertEqual(self.call("recall", query="Office")["memories"],
                         [{"id": second, "key": "desk", "content": "Office is in Nagoya"}])
        self.assertEqual(self.call("forget", id=second)["forgotten"], second)
        self.provider.initialize("restart", hermes_home=self.home)
        self.assertFalse(self.call("recall", query="Office")["memories"])
        self.assertEqual(self.provider.backup_paths(), [str(self.home / "teresis/memory.agent")])

    def test_write_guards_and_no_implicit_capture(self):
        self.provider.sync_turn("I prefer apricots", "Okay")
        self.assertIn("error", self.call("remember", content="password=" + "a1B2" * 8))
        self.assertIn("error", self.call("remember", content="Desk by window", key="@hermes/memory/test"))
        self.assertIn("error", self.call("remember", content="Desk by window", scope="other"))
        for options in ({"hermes_home": self.home.parent}, {"agent_identity": "other"}):
            self.assertIn("error", json.loads(self.provider.handle_tool_call(
                "memory_remember", {"content": "Desk by window"}, **options)))
        for context in ("cron", "flush", "subagent"):
            self.provider.initialize("readonly", hermes_home=self.home, agent_context=context)
            self.assertEqual([t["name"] for t in self.provider.get_tool_schemas()], ["memory_recall"])
            self.assertIn("error", self.call("remember", content="Desk by window"))
            self.provider.on_memory_write("add", "user", "Desk by window")
        self.assertEqual(self.provider._store.browse()[1], 0)

    def test_mirror_preserves_distinct_targets_and_readded_original(self):
        write = self.provider.on_memory_write
        a, b = "Office is in Kyoto", "Office is in Nagoya"
        write("add", "user", a)
        write("add", "memory", a)
        write("replace", "memory", b, {"previous_content": a})
        write("add", "memory", a)
        write("add", "memory", a)
        self.assertEqual(self.provider._store.browse()[1], 3)
        write("remove", "memory", a)
        rows, total = self.provider._store.browse()
        self.assertEqual(total, 2)
        self.assertEqual({r.key.split("/")[1]: r.text for r in rows}, {"user": a, "memory": b})
        self.assertIn("error", self.call("forget", id=rows[0].id))

    def test_exact_key_without_body_overlap(self):
        key, content = "travel/destination", "Nagoya"
        self.call("remember", key="unrelated", content="Travel destination planning")
        saved = self.call("remember", key=key, content=content)
        self.assertEqual(self.call("recall", query=key, k=1)["memories"],
                         [{"id": saved["id"], "key": key, "content": content}])
        self.assertIn(content, self.provider.prefetch(key))
        self.assertNotIn(content, self.provider.prefetch("travel"))
        self.call("forget", id=saved["id"])
        self.assertNotIn(content, self.provider.prefetch(key))

    def test_one_slot_exact_key_tracks_external_invalidation(self):
        from teresis.agent_store import AgentStore, Entry

        key = "project/atlas"
        self.provider.shutdown()
        provider = TeresisMemoryProvider({"db_path": DB, "prefetch_k": 1})
        self.addCleanup(provider.shutdown)
        provider.initialize("one", hermes_home=self.home)

        def check(content):
            packet = provider.prefetch(key)
            self.assertIn(content, packet)
            result = json.loads(provider.handle_tool_call("memory_recall", {"query": key, "k": 1}))
            self.assertEqual([r["content"] for r in result["memories"]], [content])

        with AgentStore(provider._store.path) as other:
            seed = other.write("seed", [Entry("city", "Kyoto"), Entry("fallback", "Atlas project notes")])
            other.write("plan", [Entry(key, "Visit Kyoto", inputs=[seed.ids[0]])])
            check("Visit Kyoto")
            other.write("move", [Entry("city", "Osaka")])
            check("Atlas project notes")
            self.assertNotIn("Kyoto", provider.prefetch(key))
            provider.initialize("restart", hermes_home=self.home)
            check("Atlas project notes")

    def test_unsafe_exact_hit_does_not_hide_another_safe_answer(self):
        from teresis.agent_store import AgentStore, Entry

        valid = "Walnut desk by the window"
        unsafe = "password=" + "a1B2" * 8
        with AgentStore(self.provider._store.path) as other:
            other.write("external", [Entry("walnut", unsafe), Entry("desk", valid)])
        result = self.call("recall", query="walnut", k=1)
        self.assertEqual([r["content"] for r in result["memories"]], [valid])
        self.assertNotIn(unsafe, result["result"])
        packet = self.provider.prefetch("walnut")
        self.assertIn(valid, packet)
        self.assertNotIn(unsafe, packet)

    def test_concurrent_mirrors_do_not_create_duplicate_keys(self):
        other = TeresisMemoryProvider({"db_path": DB})
        self.addCleanup(other.shutdown)
        other.initialize("other", hermes_home=self.home)
        gate = Barrier(2, timeout=10)
        content = "Shared office in Kyoto"

        def race(provider):
            find = provider._store.find_exact

            def lookup(prefix, text):
                head, row = find(prefix, text)
                if head == 0:
                    gate.wait()  # Both writers observed the same empty journal.
                return head, row

            with patch.object(provider._store, "find_exact", side_effect=lookup):
                provider.on_memory_write("add", "memory", content)

        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(race, [self.provider, other]))
        rows, total = self.provider._store.browse()
        self.assertEqual(total, 1)
        self.assertEqual(rows[0].text, content)
        other.on_memory_write("replace", "memory", "Desk in Nagoya", {"previous_content": content})
        self.provider.on_memory_write("add", "memory", "Desk in Nagoya")
        self.provider.initialize("restart", hermes_home=self.home)
        self.assertEqual(self.provider._store.browse()[1], 1)
        self.assertEqual(self.provider._store.get(rows[0].key).text, "Desk in Nagoya")

    def test_continuous_unrelated_writes_cannot_starve_mirror_events(self):
        from teresis.agent_store import AgentStore

        store = self.provider._store
        replace = store.replace
        with AgentStore(store.path) as other:
            def race(key, text, **guards):
                attempt = guarded.call_count
                other.replace(f"note/{attempt}", f"Unrelated edit {attempt}", expected_id=0)
                return replace(key, text, **guards)

            with patch.object(store, "replace", side_effect=race) as guarded:
                write = self.provider.on_memory_write
                write("add", "memory", "Office in Kyoto")
                self.assertEqual(other.browse()[0][0].text, "Office in Kyoto")
                write("replace", "memory", "Office in Tokyo", {"previous_content": "Office in Kyoto"})
                self.assertEqual(other.browse()[0][0].text, "Office in Tokyo")
                write("remove", "memory", "Office in Tokyo")
            self.assertEqual(guarded.call_count, 3)
            self.assertEqual(other.browse()[1], 3)

    def test_mirror_exhaustion_preserves_only_original_until_manual_retry(self):
        self._race_correction(start_with_copy=False)

    def test_mirror_exhaustion_preserves_competing_copy_until_manual_retry(self):
        self._race_correction(start_with_copy=True)

    def test_delayed_correction_stops_when_original_readded_on_conflict_31(self):
        self._race_correction(start_with_copy=True, readd=True)

    def _race_correction(self, *, start_with_copy, readd=False):
        from teresis.agent_store import AgentStore
        from teresis.journal_memory import JournalConflict

        old, new = "Private desk in Kyoto", "Private desk in Tokyo"
        prefix = "@hermes/memory/"
        store = self.provider._store
        write = self.provider.on_memory_write
        write("add", "memory", old)
        original = store.find_exact(prefix, old)[1]
        copy_key = prefix + "competing"
        replace = store.replace
        conflicts = []

        def correct():
            write("replace", "memory", new, {"previous_content": old})

        with AgentStore(store.path) as other:
            copy_id = other.replace(copy_key, new, expected_id=0) if start_with_copy else 0
            old_id = original.id

            def race(key, text, **guards):
                nonlocal copy_id, old_id
                self.assertEqual((key, guards["expected_id"]), (original.key, original.id))
                self.assertEqual(guards["match"], (prefix, new, copy_id))
                self.assertEqual(text, None if copy_id else new)
                # Invalidate the exact lookup after every read, before the real commit.
                copy_id = other.replace(copy_key, None if copy_id else new, expected_id=copy_id)
                if readd and len(conflicts) == 30:
                    other.replace(key, None, expected_id=old_id)
                    old_id = other.replace(key, old, expected_id=0)
                    self.assertNotEqual(old_id, original.id)
                try:
                    return replace(key, text, **guards)
                except JournalConflict as exc:
                    conflicts.append(str(exc))
                    raise

            logs = self.assertNoLogs if readd else self.assertLogs
            with patch.object(store, "replace", side_effect=race) as guarded, logs(
                "teresis.hermes", level="WARNING"
            ) as captured:
                correct()
            attempts = 31 if readd else 32
            self.assertEqual(guarded.call_count, attempts)
            self.assertEqual(len(conflicts), attempts)
            if not readd:
                self.assertEqual(captured.output, [
                    "WARNING:teresis.hermes:Teresis memory mirror skipped after concurrent edits"
                ])
                self.assertIsNone(captured.records[0].exc_info)
                self.assertFalse(captured.records[0].args)

        def check(expected):
            rows, total = self.provider._store.browse()
            self.assertEqual(total, len(expected))
            self.assertCountEqual([(r.key, r.id, r.text) for r in rows], expected)

        def reopen():
            self.provider.shutdown()
            self.provider.initialize("fresh", agent_identity="work", hermes_home=self.home)

        expected = [(original.key, old_id, old)]
        if copy_id:
            expected.append((copy_key, copy_id, new))
        check(expected)
        reopen()
        check(expected)  # Opening the journal does not replay a skipped event.
        if readd:
            return

        correct()  # Explicit redelivery with the original still current.
        if copy_id:
            recovered = [(copy_key, copy_id, new)]
        else:
            updated = self.provider._store.find_exact(prefix, new)[1]
            self.assertNotEqual(updated.id, old_id)
            recovered = [(original.key, updated.id, new)]
        check(recovered)
        correct()  # A delayed repeat after recovery has no old row to correct.
        reopen()
        check(recovered)

    def test_concurrent_duplicate_disappears_before_correction(self):
        store = self.provider._store
        write = self.provider.on_memory_write
        write("add", "memory", "Kyoto desk")
        write("add", "memory", "Tokyo desk")
        replace = store.replace
        duplicate = store.find_exact("@hermes/memory/", "Tokyo desk")[1]

        def race(key, text, **guards):
            if guarded.call_count == 1:
                replace(duplicate.key, None, expected_id=duplicate.id)
            return replace(key, text, **guards)

        with patch.object(store, "replace", side_effect=race) as guarded:
            write("replace", "memory", "Tokyo desk", {"previous_content": "Kyoto desk"})
        self.assertEqual(guarded.call_count, 2)
        self.assertEqual([row.text for row in store.browse()[0]], ["Tokyo desk"])

    def test_delayed_correction_never_overwrites_a_readded_entry(self):
        original = "Office in Kyoto"
        write = self.provider.on_memory_write
        write("add", "memory", original)
        other = TeresisMemoryProvider({"db_path": DB})
        self.addCleanup(other.shutdown)
        other.initialize("other", hermes_home=self.home)
        replace = self.provider._store.replace

        def interleave(key, text, **guards):
            other.on_memory_write("remove", "memory", original)
            other.on_memory_write("add", "memory", original)
            return replace(key, text, **guards)

        with patch.object(self.provider._store, "replace", side_effect=interleave) as protected:
            write("replace", "memory", "Old correction", {"previous_content": original})
        protected.assert_called_once()
        rows, total = self.provider._store.browse()
        self.assertEqual(total, 1)
        self.assertEqual(rows[0].text, original)

    def test_mirror_exact_match_handles_existing_journal_and_unsafe_entries(self):
        from teresis.agent_store import AgentStore, Entry

        store = self.provider._store
        text = "Kyoto / 京都"
        unsafe = "password=" + "a1B2" * 8
        with AgentStore(store.path) as external:
            external.write("old", [Entry("@hermes/memory/old", text), Entry("@hermes/user/copy", text),
                                   Entry("@hermes/memory/bad", unsafe), Entry("plain", text)])
            external.index()
        self.provider.initialize("reopen", hermes_home=self.home)
        store = self.provider._store
        with self.assertRaises(ValueError):
            store.find_exact("@hermes/memory/", unsafe)
        with patch.object(store, "browse", side_effect=AssertionError("no Python paging")):
            write = self.provider.on_memory_write
            write("add", "memory", text)
            write("replace", "memory", "Nagoya", {"previous_content": text})
            write("add", "memory", "Osaka")
            write("replace", "memory", "Osaka", {"previous_content": "Nagoya"})
        self.assertFalse(store.get("@hermes/memory/old").id)
        self.assertEqual(store.get("@hermes/user/copy").text, text)
        self.assertEqual(store.get("plain").text, text)
        with AgentStore(store.path) as external:
            rows, total = external.browse()
            self.assertEqual(total, 4)
            self.assertEqual([r.text for r in rows].count("Osaka"), 1)

    def test_fresh_import_and_store_without_sqlite(self):
        code = """
import sys, json
class Block:
    def find_spec(self, fullname, *args):
        if fullname in {"sqlite3", "_sqlite3", "teresis.store", "teresis.mcp"}:
            raise AssertionError(fullname)
sys.meta_path.insert(0, Block())
from teresis.hermes import TeresisMemoryProvider
p = TeresisMemoryProvider()
p.initialize("fixture")
assert p._store.native_journal
assert "id" in json.loads(p.handle_tool_call("memory_remember", {"content": "Sky is blue"}))
p.shutdown()
"""
        root = Path(teresis.__file__).resolve().parents[1]
        env = {"HERMES_HOME": str(self.home / "other"), "PYTHONPATH": str(root),
               "XDG_DATA_HOME": str(self.home / "data")}
        result = subprocess.run([sys.executable, "-c", code], cwd=self.home, env=env, text=True,
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reopen_only_recovers_a_confirmed_hermes_correction(self):
        from teresis.journal_memory import JournalConflict

        old, new = "Kyoto desk", "Osaka desk"
        folder = self.home / "memories"
        folder.mkdir(mode=0o700)
        source = folder / "MEMORY.md"
        (folder / "MEMORY.md.lock").touch(mode=0o600)
        source.write_text(old)
        write = self.provider.on_memory_write
        write("add", "memory", old)
        source.write_text(new + "\n§\nUnrelated private note")
        with patch.object(self.provider._store, "replace", side_effect=JournalConflict) as save, \
                self.assertLogs("teresis.hermes", level="WARNING"):
            write("replace", "memory", new, {"previous_content": old})
        self.assertEqual(save.call_count, 32)
        self.provider.initialize("reader", agent_context="subagent", hermes_home=self.home)
        self.assertEqual(self.provider._store.browse()[0][0].text, old)
        self.provider.initialize("writer", hermes_home=self.home)
        rows, total = self.provider._store.browse()
        self.assertEqual(total, 1)
        self.assertEqual(rows[0].text, new)
        self.provider.initialize("again", hermes_home=self.home)
        self.assertEqual(self.provider._store.browse()[0][0].id, rows[0].id)

    def test_mirror_ignores_delayed_write_and_remove_after_identical_readd(self):
        old, new = "Kyoto desk", "Osaka desk"
        folder = self.home / "memories"
        folder.mkdir(mode=0o700)
        (folder / "MEMORY.md.lock").touch(mode=0o600)
        source = folder / "MEMORY.md"
        source.write_text(old)
        write = self.provider.on_memory_write
        write("add", "memory", old)
        source.write_text("")
        write("remove", "memory", old)
        source.write_text(old)
        write("add", "memory", old)
        row = self.provider._store.browse()[0][0]
        self.provider.initialize("fresh", hermes_home=self.home)
        write("replace", "memory", new, {"previous_content": old})
        write("remove", "memory", old)
        self.assertEqual(self.provider._store.browse()[0][0].id, row.id)
        source.write_text(new)
        write("replace", "memory", new, {"previous_content": old})
        self.assertEqual(self.provider._store.browse()[0][0].text, new)

    def test_exhausted_callback_cannot_correct_a_different_record_on_retry(self):
        from teresis.journal_memory import JournalConflict

        write = self.provider.on_memory_write
        old, new = "Kyoto desk", "Osaka desk"
        write("add", "memory", old)
        with patch.object(self.provider._store, "replace", side_effect=JournalConflict), \
                self.assertLogs("teresis.hermes", level="WARNING"):
            write("replace", "memory", new, {"previous_content": old})
        write("remove", "memory", old)
        write("add", "memory", old)
        record_id = self.provider._store.browse()[0][0].id
        self.provider.initialize("fresh", hermes_home=self.home)
        write("replace", "memory", new, {"previous_content": old})
        self.assertEqual(self.provider._store.browse()[0][0].id, record_id)

    def test_recovery_uses_latest_source_after_another_edit_or_readd(self):
        from teresis.journal_memory import JournalConflict

        folder = self.home / "memories"
        folder.mkdir(mode=0o700)
        source = folder / "USER.md"
        (folder / "USER.md.lock").touch(mode=0o600)
        write = self.provider.on_memory_write
        for readd in (False, True):
            old, new, last = [f"{place} office {readd}" for place in ("Kyoto", "Osaka", "Tokyo")]
            source.write_text(old)
            write("add", "user", old)
            source.write_text(new)
            with patch.object(self.provider._store, "replace", side_effect=JournalConflict), \
                    self.assertLogs("teresis.hermes", level="WARNING"):
                write("replace", "user", new, {"previous_content": old})
            if readd:
                source.write_text(new + "\n§\n" + old)
                write("add", "user", old)
            else:
                source.write_text(last)
                write("replace", "user", last, {"previous_content": new})
            self.provider.initialize("fresh", hermes_home=self.home)
            records = {r.text for r in self.provider._store.browse()[0]}
            self.assertEqual(records & {old, new, last}, {old, new} if readd else {last})

    def test_mirror_rejects_untrusted_profile_source_and_preserves_paragraphs(self):
        write = self.provider.on_memory_write
        with self.assertLogs("teresis.hermes", level="WARNING"):
            write("add", "memory", "Kyoto office", {"tool_name": "memory"})
        self.assertEqual(self.provider._store.browse()[1], 0)
        folder = self.home / "memories"
        folder.mkdir(mode=0o700)
        source = folder / "MEMORY.md"
        (folder / "MEMORY.md.lock").touch(mode=0o600)
        other = self.home / "outside"
        other.write_text("Kyoto office")
        source.symlink_to(other)
        with self.assertLogs("teresis.hermes", level="WARNING"):
            write("add", "memory", "Kyoto office")
        self.assertEqual(self.provider._store.browse()[1], 0)
        source.unlink()
        source.write_bytes(b"Kyoto office\r\n\r\nSecond floor")
        write("add", "memory", "Kyoto office\r\n\r\nSecond floor")
        self.assertEqual(self.provider._store.browse()[0][0].text, "Kyoto office\n\nSecond floor")
