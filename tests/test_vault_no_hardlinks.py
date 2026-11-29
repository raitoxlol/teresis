"""A vault where managed notes cannot be replaced safely: a failed or interrupted export must never
lead ``vault import --accept-deletes`` to delete a memory.

The failures are real ones, injected into the real CLI in its own process:

* a Linux seccomp filter makes the kernel refuse ``link``/``linkat`` with ``EPERM``, which is what
  filesystems without hard links (vfat, exFAT) return;
* ``SIGKILL`` between moving a note aside and installing its replacement.
"""

from __future__ import annotations

import errno
import json
import os
import platform
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from teresis import vault as V
from teresis.store import MemoryStore

SRC = str(Path(__file__).resolve().parents[1] / "src")
NO_SECCOMP = 96

# Run the CLI with the kernel refusing every hard link. argv: <scratch dir> <cli arguments...>
DENY_LINKS = r'''
import ctypes, errno, os, platform, sys

arch, calls = {"x86_64": (0xC000003E, (86, 265)), "aarch64": (0xC00000B7, (37,))}[platform.machine()]

class Filter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint32)]

class Program(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(Filter))]

LOAD, JEQ, RET = 0x20, 0x15, 0x06
ALLOW, FAIL = 0x7FFF0000, 0x00050000 | errno.EPERM
rules = [(LOAD, 0, 0, 4), (JEQ, 1, 0, arch), (RET, 0, 0, ALLOW), (LOAD, 0, 0, 0)]
for number in calls:
    rules += [(JEQ, 0, 1, number), (RET, 0, 0, FAIL)]
rules.append((RET, 0, 0, ALLOW))
array = (Filter * len(rules))(*(Filter(*r) for r in rules))
libc = ctypes.CDLL(None, use_errno=True)
zero = ctypes.c_ulong(0)
if libc.prctl(38, ctypes.c_ulong(1), zero, zero, zero) != 0 or \
        libc.prctl(22, ctypes.c_ulong(2), ctypes.byref(Program(len(rules), array)), zero, zero) != 0:
    sys.exit(96)
probe = os.path.join(sys.argv[1], "seccomp-probe")
open(probe, "w").close()
try:
    os.link(probe, probe + "-2")
except PermissionError:
    os.unlink(probe)
else:
    sys.exit("the kernel still allows hard links")
from teresis.cli import main
sys.exit(main(sys.argv[2:]))
'''

# Run the CLI and die for real as it is about to install the new text over a moved-aside note.
# argv: <note file name> <cli arguments...>
KILL_MID_REPLACE = r'''
import os, signal, sys
real = os.link

def link(src, dst, *a, **kw):
    if str(src).endswith(".teresis-tmp") and str(dst) == sys.argv[1] and not os.path.exists(
            f"/proc/self/fd/{kw['dst_dir_fd']}/{dst}"):
        os.kill(os.getpid(), signal.SIGKILL)
    return real(src, dst, *a, **kw)

os.link = link
from teresis.cli import main
sys.exit(main(sys.argv[2:]))
'''


class _Vault(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.vault = self.tmp / "vault"
        self.db = str(self.tmp / "m.db")
        self.s = MemoryStore(self.db, embedder=None, reranker=None)
        self.addCleanup(self.s.close)

    def seed(self, *texts: str) -> list[str]:
        ids = [self.s.remember(t, scope="work").id for t in texts]
        V.export(self.s, self.vault)
        return ids

    def note(self, mid: str) -> Path:
        (n,) = [n for n in V.scan(self.vault) if n.mem_id == mid]
        return n.path

    def files(self) -> dict[str, bytes]:
        return {p.relative_to(self.vault).as_posix(): p.read_bytes() for p in self.vault.rglob("*") if p.is_file()}

    def manifest(self) -> dict:
        return json.loads((self.vault / V.MANIFEST).read_text())["notes"]

    def run_python(self, script: str, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONPATH": SRC, "HOME": str(self.tmp)}
        env.pop("TERESIS_EMBED", None)
        return subprocess.run([sys.executable, "-c", script, *args], env=env, capture_output=True,
                              text=True, timeout=60)

    def cli(self, *args: str) -> dict:
        res = self.run_python("import sys; from teresis.cli import main; sys.exit(main(sys.argv[1:]))",
                              "--db", self.db, "--json", *args)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return json.loads(res.stdout)

    def accept_deletes(self) -> dict:
        return self.cli("vault", "import", str(self.vault), "--accept-deletes")

    def assert_active(self, *ids: str) -> None:
        for mid in ids:
            m = self.s.get(mid)
            self.assertIsNotNone(m, mid)
            self.assertIsNone(m.deleted_at, m.content)


@unittest.skipUnless(sys.platform == "linux" and platform.machine() in ("x86_64", "aarch64"),
                     "needs Linux seccomp")
class KernelRefusesHardLinks(_Vault):
    def denied(self, *args: str) -> dict:
        res = self.run_python(DENY_LINKS, str(self.tmp), "--db", self.db, "--json", *args)
        if res.returncode == NO_SECCOMP:
            self.skipTest("seccomp filters are not allowed here")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return json.loads(res.stdout)

    def test_failed_export_moves_nothing_and_import_deletes_nothing(self):
        pinned, edited, same = self.seed("Deploys happen on Tuesdays", "The wiki lives on the NAS",
                                         "Standup is at ten")
        self.s.update(pinned, importance=0.9)  # same id: the note is rewritten in place
        newer = self.s.update(edited, "The wiki lives in the cloud").id  # a new version
        extra = self.s.remember("Retro is on Fridays", scope="work").id  # a new note
        before = self.files()

        rep = self.denied("vault", "export", str(self.vault))

        self.assertEqual(rep["written"], [])
        self.assertEqual(len(rep["skipped"]), 3, rep)
        self.assertTrue(all("without hard links" in s["reason"] for s in rep["skipped"]), rep)
        self.assertEqual(self.files(), before)  # no note or manifest moved, no leftover of any kind
        for run in (lambda: self.denied("vault", "import", str(self.vault), "--accept-deletes"),
                    self.accept_deletes):
            plan = run()
            self.assertEqual((plan["deletes"], plan["conflicts"], plan["updates"], plan["creates"]),
                             ([], [], [], []), plan)
            self.assert_active(pinned, newer, same, extra)

    def test_repeated_failed_exports_stay_harmless(self):
        (mid,) = self.seed("Deploys happen on Tuesdays")
        self.s.update(mid, importance=0.9)
        before = self.files()
        for _ in range(3):
            self.denied("vault", "export", str(self.vault))
            self.assertEqual(self.accept_deletes()["deletes"], [])
        self.assertEqual(self.files(), before)
        self.assert_active(mid)

    def test_forgotten_note_is_not_moved_and_is_reported(self):
        gone, kept = self.seed("The badge code is 4417", "Standup is at ten")
        path = self.note(gone)
        data = path.read_bytes()
        self.s.forget(gone, hard=True)

        rep = self.denied("vault", "export", str(self.vault))

        self.assertEqual(rep["removed"], [])
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual([p.name for p in path.parent.iterdir() if p.name.startswith(".")], [])
        (skip,) = [s for s in rep["skipped"] if s.get("id") == gone]
        self.assertIn("delete it yourself", skip["reason"])
        plan = self.accept_deletes()
        self.assertEqual((plan["deletes"], plan["creates"]), ([], []), plan)
        self.assertIsNone(self.s.get(gone))
        self.assert_active(kept)
        self.assertEqual(self.cli("vault", "export", str(self.vault))["removed"],
                         [path.relative_to(self.vault).as_posix()])

    def test_a_note_the_user_deleted_is_still_a_delete(self):
        (mid,) = self.seed("Standup is at ten")
        self.note(mid).unlink()
        plan = self.denied("vault", "import", str(self.vault), "--accept-deletes")
        self.assertEqual([d["id"] for d in plan["deletes"]], [mid])
        self.assertIsNotNone(self.s.get(mid).deleted_at)


@unittest.skipUnless(hasattr(signal, "SIGKILL") and os.path.isdir("/proc/self/fd"), "needs Linux")
class InterruptedExport(_Vault):
    """The probe passed, then the export stopped with a note moved aside."""

    def kill_mid_replace(self, path: Path) -> Path:
        res = self.run_python(KILL_MID_REPLACE, path.name, "--db", self.db, "vault", "export", str(self.vault))
        self.assertEqual(res.returncode, -signal.SIGKILL, res.stdout + res.stderr)
        self.assertFalse(path.exists())
        (bak,) = path.parent.glob(f".{path.name}.*.teresis-bak")
        return bak

    def assert_held(self, mid: str, bak: Path) -> None:
        for _ in range(2):
            plan = self.accept_deletes()
            self.assertEqual(plan["deletes"], [], plan)
            (skip,) = [s for s in plan["skipped"] if s.get("id") == mid]
            self.assertIn(bak.relative_to(self.vault).as_posix(), skip["reason"])
            self.assert_active(mid)

    def test_killed_export_does_not_become_a_delete(self):
        (mid,) = self.seed("Deploys happen on Tuesdays")
        path = self.note(mid)
        old = path.read_bytes()
        self.s.update(mid, importance=0.9)
        bak = self.kill_mid_replace(path)
        self.assertIn(mid, self.manifest())  # the export died before it could rewrite the manifest
        self.assertEqual(bak.read_bytes(), old)
        self.assert_held(mid, bak)
        bak.rename(path)
        self.assertEqual(self.accept_deletes()["deletes"], [])
        self.assert_active(mid)

    def test_removing_the_copy_too_makes_it_a_delete(self):
        (mid,) = self.seed("Deploys happen on Tuesdays")
        path = self.note(mid)
        self.s.update(mid, importance=0.9)
        self.kill_mid_replace(path).unlink()
        self.assertEqual([d["id"] for d in self.accept_deletes()["deletes"]], [mid])

    def test_note_the_user_moved_is_matched_by_its_id(self):
        (mid,) = self.seed("Deploys happen on Tuesdays")
        moved = self.vault / "inbox" / "renamed.md"
        moved.parent.mkdir()
        self.note(mid).rename(moved)
        self.s.update(mid, importance=0.9)
        bak = self.kill_mid_replace(moved)
        self.assert_held(mid, bak)

    def test_link_failure_after_the_probe_does_not_become_a_delete(self):
        (mid,) = self.seed("Deploys happen on Tuesdays")
        path = self.note(mid)
        old = path.read_bytes()
        manifest = (self.vault / V.MANIFEST).read_bytes()
        self.s.update(mid, importance=0.9)
        real = os.link

        def link(src, dst, *a, **kw):
            if dst == path.name:  # both the install and the restore, but not the probe
                raise OSError(errno.EIO, os.strerror(errno.EIO))
            return real(src, dst, *a, **kw)

        with mock.patch.object(V.os, "link", link):
            rep = V.export(self.s, self.vault)
        self.assertEqual(rep["written"], [])
        (bak,) = path.parent.glob(f".{path.name}.*.teresis-bak")
        self.assertEqual(bak.read_bytes(), old)
        self.assertEqual(self.accept_deletes()["deletes"], [])
        self.assert_active(mid)
        (self.vault / V.MANIFEST).write_bytes(manifest)  # even with the entry still listed
        self.assert_held(mid, bak)


if __name__ == "__main__":
    unittest.main()
