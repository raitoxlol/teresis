import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from teresis import agent_models
    from teresis._mmap_native import AgentModel
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc

try:
    from tests.test_agent_models import write_model
except ModuleNotFoundError:
    from test_agent_models import write_model

# Loads a model, then cuts its weights to nothing, as `cp new old` does before
# it writes. Runs apart, since the failure is a signal that ends the process.
REWRITTEN = """
import os, sys
from teresis._mmap_native import AgentModel
model = AgentModel(sys.argv[1])
before = model.encode(["the red port"])
os.truncate(os.path.join(sys.argv[1], "model.safetensors"), 0)
try:
    assert model.encode(["the red port"]) == before
except ValueError:
    pass
"""


class ModelFolderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / "model"
        write_model(self.folder, scoring=False)

    def test_a_pooling_folder_linked_to_nothing_is_refused(self):
        # Loading it would silently switch from mean pooling to the first token.
        os.symlink(self.root / "gone", self.folder / "1_Pooling")
        with self.assertRaisesRegex(ValueError, "unsupported model"):
            AgentModel(str(self.folder))

    def test_weights_cut_short_after_loading_do_not_end_the_process(self):
        source = str(Path(agent_models.__file__).resolve().parent.parent)
        done = subprocess.run([sys.executable, "-c", REWRITTEN, str(self.folder)], capture_output=True,
                              timeout=30, env={**os.environ, "PYTHONPATH": source})
        self.assertEqual(done.returncode, 0, done.stderr[-600:])


if __name__ == "__main__":
    unittest.main()
