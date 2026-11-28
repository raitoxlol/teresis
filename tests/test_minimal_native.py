"""Explicit tool workflow through the real Hermes manager, in disposable processes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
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
        if phase == 'defaults':
            assert not provider._config['capture_turns'] and not provider._config['auto_extract']
            assert 'memory_review' not in {x['name'] for x in manager.get_all_tool_schemas()}
            assert 'memory_review' not in provider.system_prompt_block()
            candidate = provider._store.remember('The old candidate uses copper.', scope=provider._scope,
                kind='candidate', meta={'candidate_kind': 'fact', 'seen': []})
            # A legacy offer file in the sidecar format older versions wrote.
            offer_path = Path(str(db) + '.review.json')
            key = json.dumps([provider._scope, 'minimal-test'])
            offer_path.write_text(json.dumps({'offers': {key: {
                'scope': provider._scope, 'session': 'minimal-test', 'at': time.time(), 'ids': [candidate.id]}}}))
            before = Path(offer_path).read_bytes()
            for reply in ('keep 1', 'drop 1', 'keep all'):
                manager.on_turn_start(1, reply)
                assert 'Memory review' not in manager.prefetch_all(reply, session_id='minimal-test')
            assert provider._store.get(candidate.id).kind == 'candidate'
            assert provider._store.get(candidate.id).deleted_at is None
            assert Path(offer_path).read_bytes() == before
            assert 'error' in json.loads(provider.handle_tool_call('memory_review', {}))
            manager.sync_all('For future reference, I prefer violet lanterns.', 'Understood.')
            assert manager.flush_pending(timeout=10)
            provider.on_pre_compress([{'role': 'user', 'content': 'private compaction text'}])
            provider.on_delegation('private delegation task', 'private delegation result')
            rows = list(provider._store.export())
            assert len(rows) == 1 and rows[0]['id'] == candidate.id, rows
        elif phase == 'parent':
            parent = provider._store.remember('Secret parent sapphire lantern.', scope='hermes', pinned=True)
            own = provider._store.remember('Own sapphire lantern.', scope='hermes/a')
            for name, args in [('memory_recall', {'query': 'sapphire'}),
                               ('memory_recall', {'scope': 'hermes/a', 'query': 'sapphire'}),
                               ('memory_context', {'query': 'sapphire'}),
                               ('memory_context', {'scope': 'hermes/a', 'query': 'sapphire'})]:
                out = call(name, args)
                assert 'Secret parent' not in json.dumps(out), (name, out)
            assert 'Secret parent' not in manager.prefetch_all('sapphire lantern', session_id='minimal-test')
            for name in ('memory_history', 'memory_update', 'memory_forget', 'memory_why', 'memory_feedback'):
                assert 'error' in json.loads(manager.handle_tool_call(name, {'id': parent.id, 'content': 'bad'}))
            timed = call('memory_remember', {'content': 'Temporary cobalt umbrella.', 'ttl_days': 1})
            expires = provider._store.get(timed['id']).expires_at
            updated = call('memory_update', {'id': timed['id'], 'content': 'Temporary copper umbrella.'})
            assert provider._store.get(updated['id']).expires_at == expires
            provider._store.clock = lambda: expires + 1
            assert not call('memory_recall', {'query': 'copper umbrella'})['memories']
        elif phase == 'parent_allowed':
            provider._store.remember('Shared parent sapphire beacon.', scope='hermes', pinned=True)
            assert 'Shared parent' in json.dumps(call('memory_recall', {'query': 'sapphire beacon'}))
            assert 'Shared parent' in call('memory_context', {'query': 'sapphire beacon'})['context']
        elif phase == 'scopes':
            for scope in ('hermes/a', 'user', 'global', 'hermes/b', 'project/hidden'):
                for color in ('ultramarine', 'amber'):
                    provider._store.remember(f'The {scope} lantern color is {color}.', scope=scope)
            pairs = call('memory_conflicts', {})['conflicts']
            scopes = {p['newer']['scope'] for p in pairs}
            assert scopes == {'hermes/a', 'user', 'global'}, scopes
            assert {p['newer']['scope'] for p in call('memory_conflicts', {'scope': 'project/hidden'})['conflicts']} == {'project/hidden'}
            assert 'error' in json.loads(manager.handle_tool_call('memory_conflicts', {'scope': 'hermes/b'}))
        elif phase == 'save':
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
    def test_default_and_scope_behavior(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            for phase in ('defaults', 'scopes', 'parent', 'parent_allowed'):
                home = root / phase
                db = home / 'memory.db'
                shutil.copytree(PACKAGE, home / 'plugins' / 'teresis', ignore=shutil.ignore_patterns('__pycache__'))
                (home / 'config.yaml').write_text(
                    f"memory:\n  provider: teresis\nplugins:\n  teresis:\n    db_path: '{db}'\n    scope: 'hermes/a'\n    extra_scopes: '{'' if phase == 'parent' else 'hermes' if phase == 'parent_allowed' else 'user'}'\n")
                env = {**os.environ, 'HERMES_HOME': str(home), 'TEST_DB': str(db),
                       'PYTHONPATH': os.environ['HERMES_NATIVE_SOURCE']}
                result = subprocess.run([sys.executable, __file__, phase], cwd=home, env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, f'{phase}: {result.stdout}\n{result.stderr}')

    def test_disposable_processes(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            db = root / 'shared.db'
            a, b = root / 'a', root / 'b'
            for home, scope in ((a, 'hermes/a'), (b, 'hermes/b')):
                shutil.copytree(PACKAGE, home / 'plugins' / 'teresis', ignore=shutil.ignore_patterns('__pycache__'))
                (home / 'config.yaml').write_text(
                    f"memory:\n  provider: teresis\nplugins:\n  teresis:\n    db_path: '{db}'\n    scope: '{scope}'\n    extra_scopes: '{'user' if scope == 'hermes/a' else ''}'\n")
            for phase, home in [('save', a), ('correct', a), ('isolation', b), ('forget', a), ('verify', a)]:
                env = {**os.environ, 'HERMES_HOME': str(home), 'TEST_DB': str(db), 'IDS': str(a / 'ids.json'),
                       'PYTHONPATH': os.environ['HERMES_NATIVE_SOURCE']}
                result = subprocess.run([sys.executable, __file__, phase], cwd=home, env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, f'{phase}: {result.stdout}\n{result.stderr}')


if __name__ == '__main__':
    exercise(sys.argv[1])
