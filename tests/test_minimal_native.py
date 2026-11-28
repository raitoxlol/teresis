"""Explicit tool workflow through the real Hermes manager, in disposable processes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PACKAGE = Path(__file__).resolve().parents[1] / 'src' / 'teresis'


def exercise(phase):
    from agent.memory_manager import MemoryManager
    from plugins.memory import load_memory_provider
    manager = MemoryManager()
    provider = load_memory_provider('teresis', register_skills=False)
    assert provider is not None
    manager.add_provider(provider)
    manager.initialize_all('minimal-test', platform='cli')
    db = Path(os.environ['TEST_DB']).resolve()
    assert Path(provider._store.path).resolve() == db
    def call(name, args):
        out = json.loads(manager.handle_tool_call(name, args))
        assert 'error' not in out, out
        return out
    try:
        if phase == 'save':
            first = call('memory_remember', {'content': 'The lantern color is ultramarine.', 'key': 'lantern'})
            duplicate = call('memory_remember', {'content': 'The lantern color is amber.', 'key': 'other'})
            assert call('memory_conflicts', {})['conflicts']
            (Path(os.environ['HERMES_HOME']) / 'ids.json').write_text(json.dumps([first['id'], duplicate['id']]))
        elif phase == 'correct':
            first, duplicate = json.loads((Path(os.environ['HERMES_HOME']) / 'ids.json').read_text())
            updated = call('memory_update', {'id': first, 'content': 'The lantern color is amber.'})
            assert updated['id'] != first, updated
            hist = call('memory_history', {'id': updated['id']})['versions']
            assert [v['content'] for v in hist] == ['The lantern color is ultramarine.', 'The lantern color is amber.'], hist
            hits = call('memory_recall', {'query': 'ultramarine'})['memories']
            assert not any(x['id'] == first for x in hits), hits
            (Path(os.environ['HERMES_HOME']) / 'ids.json').write_text(json.dumps([updated['id'], duplicate]))
        elif phase == 'isolation':
            first, duplicate = json.loads(Path(os.environ['IDS']).read_text())
            assert not call('memory_recall', {'query': 'lantern'})['memories']
            for name in ('memory_history', 'memory_forget', 'memory_update'):
                out = json.loads(manager.handle_tool_call(name, {'id': first, 'content': 'bad'}))
                assert 'error' in out, (name, out)
            assert not call('memory_conflicts', {})['conflicts']
        elif phase == 'forget':
            first, duplicate = json.loads((Path(os.environ['HERMES_HOME']) / 'ids.json').read_text())
            assert call('memory_forget', {'id': first})['forgotten'] == 2
            assert not call('memory_history', {'id': first})['versions']
            assert any(x['id'] == duplicate for x in call('memory_recall', {'query': 'amber'})['memories'])
        elif phase == 'verify':
            first, duplicate = json.loads((Path(os.environ['HERMES_HOME']) / 'ids.json').read_text())
            assert not call('memory_history', {'id': first})['versions']
            assert any(x['id'] == duplicate for x in call('memory_recall', {'query': 'amber'})['memories'])
    finally:
        manager.shutdown_all()


@unittest.skipUnless(os.environ.get('HERMES_NATIVE_SOURCE'), 'requires Hermes source')
class MinimalNativeTests(unittest.TestCase):
    def test_disposable_processes(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            db = root / 'shared.db'
            a, b = root / 'a', root / 'b'
            for home, scope in ((a, 'hermes/a'), (b, 'hermes/b')):
                shutil.copytree(PACKAGE, home / 'plugins' / 'teresis', ignore=shutil.ignore_patterns('__pycache__'))
                (home / 'config.yaml').write_text(
                    f"memory:\n  provider: teresis\nplugins:\n  teresis:\n    db_path: '{db}'\n    scope: '{scope}'\n    extra_scopes: ''\n    capture_turns: false\n    auto_extract: false\n")
            for phase, home in [('save', a), ('correct', a), ('isolation', b), ('forget', a), ('verify', a)]:
                env = {**os.environ, 'HERMES_HOME': str(home), 'TEST_DB': str(db), 'IDS': str(a / 'ids.json'),
                       'PYTHONPATH': os.environ['HERMES_NATIVE_SOURCE']}
                result = subprocess.run([sys.executable, __file__, phase], cwd=home, env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, f'{phase}: {result.stdout}\n{result.stderr}')


if __name__ == '__main__':
    exercise(sys.argv[1])
