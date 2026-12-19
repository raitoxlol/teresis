"""Exercise the v1 snapshot merge, reader visibility, and writer lease."""

from concurrent.futures import ThreadPoolExecutor
import multiprocessing as mp
from pathlib import Path
import tempfile
import threading
import time
import unittest

try:
    from teresis.mmap_store import Evidence, MmapStore, Relation
except ImportError:
    MmapStore = None


def snapshot(store, ids):
    def plan(value):
        return value.goals, [(s.id, s.state, s.inputs, s.conflicts) for s in value.steps]

    def hits(value):
        return [(h.id, h.score) for h in value]

    def edges(value):
        return [(e.source, e.target, e.relation) for e in value]

    return (
        len(store),
        [(n.id, n.key, n.content, n.superseded_by, n.stale_hops) for n in map(store.get, ids)],
        [store.lookup(key) for key in ('fact', 'answer', 'renamed', 'unknown')],
        store.context('third question', 'office'),
        store.context('third question', 'office', replaces=ids[-1], key='answer'),
        [edges(store.walk(id, 4, incoming=direction)) for id in ids for direction in (True, False)],
        [hits(store.hybrid(q, vectors, k=20, include_stale=stale))
         for q in ('delivery schedule', 'telescope', 'renamed', 'question')
         for vectors in ([], [[1, 0]]) for stale in (True, False)],
        [hits(store.search([[1, 1]], k=20, include_stale=stale)) for stale in (True, False)],
        plan(store.resume(ids)), plan(store.focus('telescope delivery', k=5)), plan(store.pending()),
    )


def seed(store):
    fact = store.add('Where is the telescope?', [[1, 0]], key='fact', session='office')
    answer = store.derive('telescope delivery schedule', [fact], key='answer', vectors=[[0, 1]], session='office')
    deep = store.derive('When is the delivery scheduled?', [answer], vectors=[[1, 1]], session='offsite')
    return [fact, answer, deep]


def advance(store, ids):
    fact, answer, deep = ids
    revise = store.add('The telescope is in the shed', [[1, 0]], replaces=fact, key='renamed', session='office')
    conflict = store.add('Question referred to a binocular', session='office',
                         evidence=[Evidence(deep, Relation.CONTRADICTS), Evidence(fact, Relation.SUPPORTS)])
    stale = store.add('old delivery address', evidence=[Evidence(fact, Relation.DERIVES)], session='offsite')
    repaired = store.derive('Updated delivery plan', [revise], repair=answer, session='office')
    return ids + [revise, conflict, stale, repaired]


def writer_process(path, barrier, done, reader_started):
    try:
        with MmapStore(path) as writer:
            barrier.wait(timeout=15)
            for i in range(2, 65):
                node = writer.add(f'committed record {i}', key='latest', session='main')
                assert node == i
                if i == 2:
                    assert reader_started.wait(timeout=15)
                if i % 4 == 0:
                    writer.checkpoint()
                time.sleep(0.001)
    finally:
        done.set()


def reader_process(path, barrier, done, reader_started):
    with MmapStore(path, read_only=True) as reader:
        barrier.wait(timeout=15)
        last = 1
        while True:
            head = reader.lookup('latest')
            assert head >= last
            assert reader.get(head).content == f'committed record {head}'
            assert reader.resume([1]).goals[0][1] >= head
            hits = reader.hybrid('committed record', k=8)
            assert len(hits) == 1 and hits[0].id >= head
            if head >= 2:
                reader_started.set()
            last = head
            if done.is_set() and head == 64:
                break
            if done.wait(0.001):
                assert reader.lookup('latest') == 64


@unittest.skipIf(MmapStore is None, 'native extension not installed')
class MultiReaderTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.path = self.root / 'shared.teresis'

    def test_delta_matches_uncheckpointed_graph_and_retrieval(self):
        with MmapStore(self.path) as mapped, MmapStore(self.root / 'owned.teresis') as owned:
            ids = seed(owned)
            self.assertEqual(seed(mapped), ids)
            mapped.checkpoint()
            with MmapStore(self.path, read_only=True) as observer:
                self.assertEqual(snapshot(observer, ids), snapshot(owned, ids))
                mapped_ids = advance(mapped, ids)
                self.assertEqual(mapped_ids, advance(owned, ids))
                expected = snapshot(owned, mapped_ids)
                self.assertEqual(snapshot(mapped, mapped_ids), expected)
                self.assertEqual(snapshot(observer, mapped_ids), expected)  # replay into a mapped base
                old_inode = self.path.stat().st_ino
                mapped.checkpoint()
                self.assertNotEqual(self.path.stat().st_ino, old_inode)
                self.assertEqual(self.path.read_bytes().count(b'TRSIDX01'), 1)
                self.assertEqual(snapshot(mapped, mapped_ids), expected)
                self.assertEqual(snapshot(observer, mapped_ids), expected)
                # Sessions and graph deltas still work after a second remap.
                a = owned.add('New telescope answer', key='answer', session='office')
                b = mapped.add('New telescope answer', key='answer', session='office')
                self.assertEqual(a, b)
                self.assertEqual(snapshot(observer, mapped_ids + [b]), snapshot(owned, mapped_ids + [a]))

    def test_process_readers_follow_writer_and_checkpoints(self):
        with MmapStore(self.path) as seed_store:
            seed_store.add('committed record 1', key='latest', session='main')
            seed_store.checkpoint()
        ctx = mp.get_context('spawn')
        barrier, done, reader_started = ctx.Barrier(5), ctx.Event(), ctx.Event()
        children = [ctx.Process(target=fn, args=(self.path, barrier, done, reader_started))
                    for fn in [writer_process] + [reader_process] * 4]
        for child in children:
            child.start()
        try:
            for child in children:
                child.join(20)
                self.assertEqual(child.exitcode, 0)
        finally:
            for child in children:
                if child.is_alive():
                    child.kill()
                child.join(5)

    def test_writers_revalidate_the_head_after_taking_the_lease(self):
        with MmapStore(self.path) as first, MmapStore(self.path) as second:
            old = first.add('old fact', key='fact')
            first.checkpoint()
            next_id = second.add('new fact', key='fact')
            with self.assertRaisesRegex(ValueError, 'conflicting replacement ids'):
                first.add('must not overwrite', key='fact', replaces=old)
            self.assertEqual(first.get(old).superseded_by, next_id)
            self.assertEqual(first.add('latest fact', key='fact'), next_id + 1)
            self.assertEqual(second.lookup('fact'), next_id + 1)

    def test_checkpoint_pressure_folds_tail(self):
        with MmapStore(self.path) as writer:
            writer.add('kept', key='latest')
            writer.checkpoint()
            inode = self.path.stat().st_ino
            with MmapStore(self.path, read_only=True) as reader:
                for i in range(2, 4100):
                    self.assertEqual(writer.add('revision', key='latest'), i)
                self.assertNotEqual(self.path.stat().st_ino, inode)
                self.assertEqual(reader.lookup('latest'), 4099)
                self.assertEqual(reader.resume([1]).goals, [(1, 4099)])
            self.assertEqual(self.path.read_bytes().count(b'TRSIDX01'), 1)

    def test_read_only_open_does_not_create_or_repair(self):
        with self.assertRaises(RuntimeError):
            MmapStore(self.path, read_only=True)
        self.assertEqual(list(self.root.iterdir()), [])
        with MmapStore(self.path) as writer:
            writer.add('kept')
            writer.checkpoint()
        self.path.with_suffix('.teresis.lock').unlink()  # offline, with all handles closed
        with self.path.open('ab') as stream:
            stream.write(b'TRS')
        previous = self.path.read_bytes()
        with MmapStore(self.path, read_only=True) as reader:
            self.assertEqual(len(reader), 1)
            with self.assertRaisesRegex(RuntimeError, 'read-only'):
                reader.add('not written')
            with self.assertRaisesRegex(RuntimeError, 'read-only'):
                reader.checkpoint()
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_gil_and_callback_exception_on_shared_handle(self):
        with MmapStore(self.path) as store, ThreadPoolExecutor(2) as pool:
            basis = store.add('basis')
            enter = threading.Event()
            waiting = threading.Event()

            def callback(nodes):
                self.assertEqual(nodes[0].id, basis)
                self.assertEqual(store.get(basis).content, 'basis')
                enter.set()
                self.assertTrue(waiting.wait(5))
                with self.assertRaisesRegex(RuntimeError, 'tool callback'):
                    store.add('not allowed')
                raise ValueError('tool raised')

            def read():
                assert enter.wait(5)
                waiting.set()
                return store.get(basis).content

            write = pool.submit(store.compute, 'goal', [basis], callback)
            read_result = pool.submit(read)
            with self.assertRaisesRegex(ValueError, 'tool raised'):
                write.result(timeout=10)
            self.assertEqual(read_result.result(timeout=10), 'basis')
            self.assertEqual(store.lookup('goal'), 0)
            self.assertEqual(store.compute('goal', [basis], lambda nodes: nodes[0].content + '!'), 2)
