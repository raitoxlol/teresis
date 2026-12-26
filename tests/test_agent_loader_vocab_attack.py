import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from teresis import agent_models
    from teresis._mmap_native import AgentModel  # noqa: F401
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc

try:
    from tests.test_agent_models import write_model
except ModuleNotFoundError:
    from test_agent_models import write_model

LOAD = """
import sys
from teresis._mmap_native import AgentModel
try:
    AgentModel(sys.argv[1])
except ValueError:
    sys.exit(0)
sys.exit(1)
"""

_M, _MASK, _SEED = 0xC6A4A7935BD1E995, (1 << 64) - 1, 0xC70F6907


def colliding_words(count):
    """Distinct 16-byte lines with one and the same libstdc++ std::hash value."""
    inverse = pow(_M, -1, 1 << 64)
    start = (_SEED ^ (16 * _M)) & _MASK
    out, i = [], 0
    while len(out) < count:
        first = b"%08d" % i
        i += 1
        k = struct.unpack("<Q", first)[0] * _M & _MASK
        state = (start ^ ((k ^ k >> 47) * _M & _MASK)) * _M & _MASK
        # A second block that always brings the state back to zero.
        k = state * inverse & _MASK
        second = struct.pack("<Q", (k ^ k >> 47) * inverse & _MASK)
        if b"\n" not in second and b"\r" not in second:
            out.append(first + second)
    return out


class CollidingVocabularyTests(unittest.TestCase):
    """A vocabulary well under the size cap must not stall loading."""

    def test_words_chosen_to_collide_are_refused_in_time(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            write_model(folder, scoring=False)
            # 2.5 MB. The same number of ordinary lines is refused in well under a second.
            (folder / "vocab.txt").write_bytes(b"\n".join(colliding_words(150_000)) + b"\n")
            source = str(Path(agent_models.__file__).resolve().parent.parent)
            try:
                done = subprocess.run([sys.executable, "-c", LOAD, str(folder)], capture_output=True,
                                      timeout=30, env={**os.environ, "PYTHONPATH": source})
            except subprocess.TimeoutExpired:
                self.fail("loading a 2.5 MB vocabulary took more than 30 seconds")
            self.assertEqual(done.returncode, 0, done.stderr[-600:])


if __name__ == "__main__":
    unittest.main()
