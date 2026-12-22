"""Packing the standalone agent program. Building it is covered by the agent-program workflow."""
import hashlib
import importlib.util
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "package_agent_program.py"


@unittest.skipUnless(SCRIPT.exists(), "needs a source checkout")
class AgentPackage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("package_agent_program", SCRIPT)
        cls.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.tool)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def fake(self, body):
        program = self.folder / "teresis-agent"
        program.write_text("#!/bin/sh\n" + body)
        program.chmod(0o755)
        return program

    def test_linux_limits(self):
        dump = "  NEEDED               libm.so.6\n  NEEDED               libc.so.6\n" \
               "  NEEDED               ld-linux-aarch64.so.1\n    0x0 0x00 03 GLIBC_2.9\n    0x0 0x00 02 GLIBC_{}\n"
        self.assertEqual(self.tool.linux_problems(dump.format("2.28"), "2.28"), [])
        self.assertEqual(self.tool.linux_problems(dump.format("2.34"), "2.28"), ["needs glibc 2.34"])
        extra = "  NEEDED               libstdc++.so.6\n" + dump.format("2.17")
        self.assertEqual(self.tool.linux_problems(extra, "2.28"), ["needs libstdc++.so.6"])
        self.assertEqual(self.tool.linux_problems("", "2.28"), ["no glibc version found"])

    def test_macos_limits(self):
        system = "x:\n\t/usr/lib/libc++.1.dylib (compatibility version 1.0.0, current version 1.0.0)\n"
        brew = "x:\n\t/opt/homebrew/lib/libx.dylib (compatibility version 1.0.0, current version 1.0.0)\n"
        self.assertEqual(self.tool.macos_problems(system, "    minos 11.0\n      sdk 15.2\n", "11.0"), [])
        self.assertEqual(self.tool.macos_problems(brew, "    minos 15.0\n", "11.0"),
                         ["needs /opt/homebrew/lib/libx.dylib", "needs macOS 15.0"])
        self.assertEqual(self.tool.macos_problems(system, "", "11.0"), ["no minimum macOS found"])

    def test_archive_is_repeatable_and_matches_its_checksum(self):
        program = self.fake("exit 0\n")
        first = self.tool.pack(program, "teresis-agent-1-linux-x86_64", self.folder)
        data = first.read_bytes()
        self.assertEqual(self.tool.pack(program, "teresis-agent-1-linux-x86_64", self.folder).read_bytes(), data)
        self.assertEqual((self.folder / (first.name + ".sha256")).read_text(),
                         f"{hashlib.sha256(data).hexdigest()}  {first.name}\n")
        with tarfile.open(first) as tar:
            self.assertEqual([(m.name, m.mode) for m in tar], [("teresis-agent-1-linux-x86_64/teresis-agent", 0o755),
                                                              ("teresis-agent-1-linux-x86_64/LICENSE", 0o644)])

    def test_refuses_a_program_that_does_not_work(self):
        for body, why in (("echo teresis-agent 0.0.1\n", "0.0.1"), ("echo broken >&2; exit 3\n", "exited 3"),
                          ('[ "$1" = --version ] && echo teresis-agent 9.9.9; exit 0\n', "not found again")):
            with self.subTest(why), self.assertRaisesRegex(SystemExit, why):
                self.tool.check_runs(self.fake(body), "9.9.9")


if __name__ == "__main__":
    unittest.main()
