import tempfile
import unittest
from pathlib import Path

try:
    from teresis._mmap_native import AgentModel
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc

try:
    from tests.test_agent_models import write_model
except ModuleNotFoundError:
    from test_agent_models import write_model


class EscapedKeyTests(unittest.TestCase):
    """A JSON key is the same key however its letters are escaped."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        write_model(self.root, scoring=False)

    def test_a_key_repeated_with_an_escape_is_a_duplicate(self):
        config = self.root / "config.json"
        config.write_text(config.read_text()[:-1] + r', "hidden\u005fsize": 999}')
        with self.assertRaisesRegex(ValueError, "unsupported model"):
            AgentModel(str(self.root))

    def test_an_escaped_key_does_not_hide_a_cased_vocabulary(self):
        (self.root / "tokenizer_config.json").write_text(r'{"do\u005flower_case": false}')
        with self.assertRaisesRegex(ValueError, "unsupported model"):
            AgentModel(str(self.root))


if __name__ == "__main__":
    unittest.main()
