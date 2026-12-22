import hashlib
import io
import json
import math
import random
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from teresis import agent_models
    from teresis._mmap_native import AgentModel
    from teresis.agent_store import AgentStore, Entry
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc

WORDS = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "the", "port", "is", "##s", "what", "?", ".", "cafe", "red", "blue",
         "8", "##0", "中", "ß", "ss"]
H, HEADS, INNER, LAYERS = 8, 2, 12, 2


def write_model(folder, *, scoring, seed=1, pad=0, positions=40):
    """A random BERT small enough to check by hand."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    tensors = {}

    def add(name, *shape):
        tensors[name] = (shape, [rng.gauss(0, 0.6) for _ in range(math.prod(shape))])

    def dense(name, rows, columns):
        add(name + ".weight", columns, rows)
        add(name + ".bias", columns)

    p = "bert." if scoring else ""
    add(p + "embeddings.word_embeddings.weight", len(WORDS), H)
    add(p + "embeddings.position_embeddings.weight", positions, H)
    add(p + "embeddings.token_type_embeddings.weight", 2, H)
    norms = ["embeddings.LayerNorm"]
    for i in range(LAYERS):
        at = f"encoder.layer.{i}."
        for part in ("query", "key", "value"):
            dense(p + at + "attention.self." + part, H, H)
        dense(p + at + "attention.output.dense", H, H)
        dense(p + at + "intermediate.dense", H, INNER)
        dense(p + at + "output.dense", INNER, H)
        norms += [at + "attention.output.LayerNorm", at + "output.LayerNorm"]
    for name in norms:
        add(p + name + ".weight", H)
        add(p + name + ".bias", H)
    if scoring:
        dense(p + "pooler.dense", H, H)
        dense("classifier", H, 1)
    header, body = {}, b""
    for name, (shape, values) in tensors.items():
        raw = struct.pack(f"<{len(values)}f", *values)
        header[name] = dict(dtype="F32", shape=list(shape), data_offsets=[len(body), len(body) + len(raw)])
        body += raw
    text = json.dumps(header).encode()
    text += b" " * (-len(text) % 8 + pad)
    (folder / "model.safetensors").write_bytes(struct.pack("<Q", len(text)) + text + body)
    (folder / "vocab.txt").write_text("\n".join(WORDS) + "\n", encoding="utf-8")
    (folder / "config.json").write_text(json.dumps(dict(
        model_type="bert", hidden_act="gelu", hidden_size=H, num_attention_heads=HEADS, intermediate_size=INNER,
        num_hidden_layers=LAYERS, vocab_size=len(WORDS), max_position_embeddings=positions, layer_norm_eps=1e-12)))
    return {name: (shape, struct.unpack(f"<{len(v)}f", struct.pack(f"<{len(v)}f", *v)))
            for name, (shape, v) in tensors.items()}


def reference(tensors, ids, split, *, scoring):
    p = "bert." if scoring else ""

    def row(name, i):
        return tensors[p + name][1][i * H:(i + 1) * H]

    def dense(name, x, prefix=p):
        (out, n), w = tensors[prefix + name + ".weight"]
        bias = tensors[prefix + name + ".bias"][1]
        return [[sum(w[o * n + i] * r[i] for i in range(n)) + bias[o] for o in range(out)] for r in x]

    def norm(name, x):
        w, b = tensors[p + name + ".weight"][1], tensors[p + name + ".bias"][1]
        out = []
        for r in x:
            mean = sum(r) / H
            scale = math.sqrt(sum((v - mean) ** 2 for v in r) / H + 1e-12)
            out.append([(v - mean) / scale * w[i] + b[i] for i, v in enumerate(r)])
        return out

    x = [[a + b + c for a, b, c in zip(row("embeddings.word_embeddings.weight", t),
                                       row("embeddings.position_embeddings.weight", i),
                                       row("embeddings.token_type_embeddings.weight", int(i >= split)))]
         for i, t in enumerate(ids)]
    x = norm("embeddings.LayerNorm", x)
    size = H // HEADS
    for n in range(LAYERS):
        at = f"encoder.layer.{n}."
        q, k, v = (dense(at + "attention.self." + part, x) for part in ("query", "key", "value"))
        mixed = [[] for _ in x]
        for h in range(HEADS):
            s = slice(h * size, (h + 1) * size)
            for i in range(len(x)):
                raw = [sum(a * b for a, b in zip(q[i][s], other[s])) / math.sqrt(size) for other in k]
                weights = [math.exp(r - max(raw)) for r in raw]
                mixed[i] += [sum(w * o[s][c] for w, o in zip(weights, v)) / sum(weights) for c in range(size)]
        x = norm(at + "attention.output.LayerNorm",
                 [[a + b for a, b in zip(r, o)] for r, o in zip(x, dense(at + "attention.output.dense", mixed))])
        up = [[a * 0.5 * (1 + math.erf(a / math.sqrt(2))) for a in r] for r in dense(at + "intermediate.dense", x)]
        x = norm(at + "output.LayerNorm", [[a + b for a, b in zip(r, o)] for r, o in zip(x, dense(at + "output.dense", up))])
    if not scoring:
        length = math.sqrt(sum(v * v for v in x[0]))
        return [v / length for v in x[0]]
    return dense("classifier", [[math.tanh(v) for v in dense("pooler.dense", x[:1])[0]]], "")[0][0]


class ModelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_tokens(self):
        write_model(self.root, scoring=True)
        tokens = AgentModel(str(self.root)).tokens
        self.assertEqual(tokens("What IS the ports?"), [8, 6, 4, 5, 7, 9])
        self.assertEqual(tokens("CAFÉ cafe\u0301 80."), [11, 11, 14, 15, 10])
        self.assertEqual(tokens("red中blue\tß nope \u200bred"), [12, 16, 13, 17, 1, 12])
        self.assertEqual(tokens("the" * 40), [1])
        self.assertEqual(tokens(""), [])

    def test_matches_a_plain_implementation(self):
        for pad in (0, 1):
            with self.subTest(header_padding=pad):
                tensors = write_model(self.root / f"r{pad}", scoring=True, pad=pad)
                reader = AgentModel(str(self.root / f"r{pad}"))
                passages = ["the port is 80.", "red", "", "blue cafe the red port is what ? 80 80"]
                scores = reader.score("what port?", passages, threads=3)
                for text, score in zip(passages, scores):
                    question = [2, *reader.tokens("what port?"), 3]
                    ids = question + reader.tokens(text) + [3]
                    self.assertAlmostEqual(score, reference(tensors, ids, len(question), scoring=True), places=4)
        tensors = write_model(self.root / "e", scoring=False)
        encoder = AgentModel(str(self.root / "e"))
        self.assertFalse(encoder.reads)
        for text, vector in zip(["the red port", ""], encoder.encode(["the red port", ""])):
            ids = [2, *encoder.tokens(text), 3]
            for a, b in zip(vector, reference(tensors, ids, len(ids), scoring=False), strict=True):
                self.assertAlmostEqual(a, b, places=5)

    def test_long_input_is_cut_to_the_position_table(self):
        tensors = write_model(self.root, scoring=True)
        reader = AgentModel(str(self.root))
        question = [2, *reader.tokens("what port?"), 3]
        ids = question + [12] * (40 - len(question) - 1) + [3]
        self.assertAlmostEqual(reader.score("what port?", ["red " * 500])[0],
                               reference(tensors, ids, len(question), scoring=True), places=4)
        self.assertEqual(len(reader.score("what " * 500, ["red " * 500, "red"])), 2)

    def test_wrong_role_and_name(self):
        write_model(self.root / "r", scoring=True)
        write_model(self.root / "e", scoring=False)
        write_model(self.root / "e2", scoring=False, seed=2)
        reader, encoder = AgentModel(str(self.root / "r")), AgentModel(str(self.root / "e"))
        with self.assertRaisesRegex(ValueError, "scores passages"):
            reader.encode(["a"])
        with self.assertRaisesRegex(ValueError, "scoring head"):
            encoder.score("a", ["b"])
        with self.assertRaisesRegex(ValueError, "reader"):
            agent_models.LocalEncoder(self.root / "r")
        with self.assertRaisesRegex(ValueError, "scores passages"):
            AgentStore(self.root / "x.agent", reader=encoder)
        self.assertEqual(encoder.name, AgentModel(str(self.root / "e")).name)
        self.assertNotEqual(encoder.name, AgentModel(str(self.root / "e2")).name)

    def test_damaged_files_are_refused(self):
        write_model(self.root, scoring=True)
        weights = self.root / "model.safetensors"
        good, config = weights.read_bytes(), (self.root / "config.json").read_text()
        for bad in (b"", b"abc", good[:9], good[:200], good[:-4], struct.pack("<Q", 1 << 60) + good[8:],
                    good.replace(b'"F32"', b'"F16"'), good.replace(b"[8, 8]", b"[8, 9]", 1),
                    good.replace(b"classifier.bias", b"classifier.bios")):
            weights.write_bytes(bad)
            with self.subTest(size=len(bad)), self.assertRaisesRegex(ValueError, "unsupported model"):
                AgentModel(str(self.root))
        weights.write_bytes(good)
        for old, new in (('"bert"', '"gpt2"'), ('"gelu"', '"relu"'), ('"hidden_size": 8', '"hidden_size": 0'),
                         ('"num_attention_heads": 2', '"num_attention_heads": 3'), ("}", "")):
            (self.root / "config.json").write_text(config.replace(old, new))
            with self.subTest(new=new), self.assertRaisesRegex(ValueError, "unsupported model"):
                AgentModel(str(self.root))

    def test_download_checks_every_file(self):
        content = {"config.json": b"{}", "vocab.txt": b"a"}
        files = {n: hashlib.sha256(b).hexdigest() for n, b in content.items()}
        asked = []

        def serve(url, timeout):
            asked.append(url)
            return io.BytesIO(content[url.rsplit("/", 1)[1]])

        with mock.patch.object(agent_models, "_FILES", {"embed": ("org/name", "abc", files)}), \
                mock.patch("urllib.request.urlopen", serve):
            root = agent_models.fetch(self.root / "models")
            self.assertEqual((root / "embed/vocab.txt").read_bytes(), b"a")
            self.assertIn("https://huggingface.co/org/name/resolve/abc/vocab.txt", asked)
            agent_models.fetch(root)
            self.assertEqual(len(asked), 2)
            (root / "embed/vocab.txt").write_bytes(b"changed")
            content["vocab.txt"] = b"evil"
            with self.assertRaisesRegex(ValueError, "checksum"):
                agent_models.fetch(root)
            self.assertEqual((root / "embed/vocab.txt").read_bytes(), b"changed")
            self.assertEqual(sorted(p.name for p in (root / "embed").iterdir()), ["config.json", "vocab.txt"])
        with self.assertRaisesRegex(ValueError, "teresis agent-models"):
            agent_models.load(self.root / "absent")


class Words:
    """Places a text by which of a few topics it mentions."""
    name = "test:topics"
    topics = ("port", "deploy", "lunch", "color")

    def embed(self, texts):
        return [[0.05] + [float(t in text.lower()) for t in self.topics] for text in texts]


class RecallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "x.agent"
        write_model(self.root / "reader", scoring=True)
        self.reader = AgentModel(str(self.root / "reader"))

    def test_lists_are_not_cut_before_they_are_combined(self):
        with AgentStore(self.path, embedder=Words()) as s:
            s.write("a", [Entry(f"n{i}", "color " + "x " * i) for i in range(30)] + [Entry("both", "color of the port")])
            self.assertEqual(s.recall("port color", k=1)[0].key, "both")
            self.assertEqual(len(s.recall("port color", k=3)), 3)
            hits = s.recall("port color", k=31)
            self.assertEqual(len({h.key for h in hits}), 31)
            self.assertEqual([h.score for h in hits], sorted((h.score for h in hits), reverse=True))

    def test_a_match_vouches_for_its_own_thread_only(self):
        with AgentStore(self.path, embedder=Words()) as s:
            s.write("a", [Entry(f"old/{i}", "lunch") for i in range(20)])
            s.write("b", [Entry("chat/1", "which gateway port"), Entry("other/1", "deploy port"),
                          Entry("chat/2", "deploy port")])
            scores = {h.key: h.score for h in s.recall("gateway port", k=30)}
            self.assertGreater(scores["chat/2"], scores["other/1"])
            s.write("c", [Entry("chat/1", erase=True)])
            scores = {h.key: h.score for h in s.recall("gateway port", k=30)}
            self.assertNotIn("chat/1", scores)
            self.assertEqual(scores["chat/2"], scores["other/1"])

    def test_reader_sees_the_live_line_before(self):
        def read(store, **options):
            return {h.key: h.score for h in store.recall("the port", k=5, **options)}

        entries = [Entry("chat/1", "red"), Entry("chat/2", "the port is 80"), Entry("solo", "port blue"),
                   Entry("solo2", "the port what")]
        with AgentStore(self.path, reader=self.reader) as s:
            first = s.write("a", entries)
            before = read(s)
            s.write("b", [Entry("chat/1", erase=True)])
            erased = read(s)
            self.assertNotEqual(before, erased)
            self.assertEqual(read(s, at=first.revision), before)
        with AgentStore(self.root / "y.agent", reader=self.reader) as s:
            s.write("a", entries[1:])
            never = read(s)
        self.assertEqual(erased.keys(), never.keys())
        for key, score in never.items():
            # Same model input. Word statistics come from the live view too.
            self.assertAlmostEqual(erased[key], score, places=6)

    def test_reader_edges(self):
        with AgentStore(self.path, reader=self.reader) as s:
            self.assertEqual(s.recall("port"), [])
            s.write("a", [Entry("k", "port " + "é" * 300), Entry("k:1", "é" * 300), Entry("k:2", "port")])
            self.assertEqual({h.key for h in s.recall("port")}, {"k", "k:2"})
            self.assertEqual(s.recall("port", k=0), [])
            self.assertEqual(len(s.recall("port", k=1)), 1)
            s.write("b", [Entry(f"m{i}", f"port {i}") for i in range(60)])
            hits = s.recall("port", k=60)
            self.assertEqual(len({h.key for h in hits}), 60)
            self.assertEqual([h.score for h in hits], sorted((h.score for h in hits), reverse=True))
            with self.assertRaisesRegex(ValueError, "empty"):
                s.recall("  ")
        with AgentStore(self.path, reader=self.reader) as again:
            self.assertEqual([(h.key, h.score) for h in again.recall("port", k=60)], [(h.key, h.score) for h in hits])


class Fixed(Words):
    """Stores ordinary vectors and answers queries with whatever it was given."""

    def __init__(self, answer):
        self.answer = answer

    def embed_query(self, texts):
        return [self.answer]


class HostileRecallTests(unittest.TestCase):
    MODES = ("words", "embedder", "reader", "both")
    KS = (0, 1, 19, 20, 21, 50, 51, 10000)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        write_model(self.root / "reader", scoring=True)
        self.reader = AgentModel(str(self.root / "reader"))

    def open(self, name, mode, **options):
        if mode in ("embedder", "both"):
            options.setdefault("embedder", Words())
        if mode in ("reader", "both"):
            options.setdefault("reader", self.reader)
        store = AgentStore(self.root / f"{name}.agent", **options)
        self.addCleanup(store.close)
        return store

    def check(self, hits, k):
        self.assertLessEqual(len(hits), k)
        keys = [h.key for h in hits]
        self.assertEqual(len(set(keys)), len(keys))
        scores = [h.score for h in hits]
        self.assertTrue(all(map(math.isfinite, scores)), scores)
        self.assertEqual(scores, sorted(scores, reverse=True))
        return [(h.key, h.text, h.score) for h in hits]

    def recall(self, store, query="port", k=5, **options):
        return self.check(store.recall(query, k=k, **options), k)

    def assertSame(self, left, right):
        self.assertEqual([r[:2] for r in left], [r[:2] for r in right])
        for a, b in zip(left, right):
            self.assertAlmostEqual(a[2], b[2], places=6)

    def test_every_k_with_equal_scores(self):
        for mode in self.MODES:
            with self.subTest(mode=mode):
                store = self.open(mode, mode)
                for k in self.KS:
                    self.assertEqual(store.recall("port", k=k), [])
                # Sixty records that cannot be told apart, then a few that can.
                store.write("a", [Entry(f"same{i}", "port") for i in range(60)])
                store.write("b", [Entry(f"other{i}", "port " + "blue " * i) for i in range(1, 6)])
                first = {}
                for k in self.KS:
                    first[k] = self.recall(store, k=k)
                    self.assertEqual(len(first[k]), min(k, 65))
                    self.assertEqual(self.recall(store, k=k), first[k])
                store.checkpoint()
                store.index()
                store.close()
                again = self.open(mode, mode)
                for k in self.KS:
                    self.assertEqual(self.recall(again, k=k), first[k])
                again.compact(keep_revisions=1)
                for k in self.KS:
                    self.assertSame(self.recall(again, k=k), first[k])

    def test_k_zero_fails_like_any_other_k(self):
        class Renamed(Words):
            name = "test:other"

        seeded = self.open("x", "both")
        seeded.write("a", [Entry("k", "port")])
        seeded.write("b", [Entry("k2", "port")])
        seeded.compact(keep_revisions=1)
        cases = [("branch", mode, dict(branch="nowhere"), {}) for mode in self.MODES]
        cases += [("future", mode, {}, dict(at=1000)) for mode in self.MODES]
        cases += [("expired", mode, {}, dict(at=1)) for mode in self.MODES]
        cases += [("model", "embedder", dict(embedder=Renamed()), {}),
                  ("short", "embedder", dict(embedder=Fixed([1.0, 0.0])), {}),
                  ("nan", "both", dict(embedder=Fixed([math.nan] * 5)), {}),
                  ("empty", "embedder", dict(embedder=Fixed([])), {})]
        for name, mode, opening, options in cases:
            with self.subTest(case=name, mode=mode):
                store = self.open("x", mode, **opening)
                raised = []
                for k in (5, 0):
                    with self.assertRaises((ValueError, IndexError)) as caught:
                        store.recall("port", k=k, **options)
                    raised.append(type(caught.exception))
                self.assertEqual(raised[1], raised[0])
                if name != "branch":
                    self.assertIs(raised[0], ValueError)
        for mode in self.MODES:
            store = self.open("x", mode)
            self.assertEqual(store.recall("port", k=0), [])
            store.close()
            for k in (0, 5):
                with self.subTest(closed=mode, k=k), self.assertRaisesRegex(RuntimeError, "closed"):
                    store.recall("port", k=k)

    def test_bad_query_text(self):
        for mode in self.MODES:
            store = self.open(mode, mode)
            store.write("a", [Entry("k", "port"), Entry("k2", "the port")])
            for query in ("", " ", "\t\r\n", "\u3000\u00a0\u2028", "\ud800", "port \udfff", "\udc80port",
                          "\ud83d\ude00"):
                for k in (0, 5):
                    with self.subTest(mode=mode, query=ascii(query), k=k), self.assertRaises(ValueError):
                        store.recall(query, k=k)
            self.assertEqual(len(self.recall(store)), 2)

    def test_hostile_query_vectors(self):
        seeded = self.open("x", "embedder")
        seeded.write("a", [Entry("p", "port"), Entry("d", "deploy port"), Entry("l", "lunch port"),
                           Entry("c", "color port")])

        def ask(vector, mode):
            return self.recall(self.open("x", mode, embedder=Fixed(vector)), k=10)

        unit = [0.0, 1.0, 1.0, 0.0, 0.0]
        for mode in ("embedder", "both"):
            expected = ask(unit, mode)
            # The same direction is the same question, from denormal to nearly the largest float.
            for scale in (2.0 ** -140, 2.0 ** -100, 2.0 ** 100, 2.0 ** 127):
                with self.subTest(mode=mode, scale=scale):
                    self.assertEqual(ask([v * scale for v in unit], mode), expected)
            bad = {"nan": [math.nan] * 5, "one nan": [1.0, math.nan, 0, 0, 0], "inf": [math.inf, 0, 0, 0, 0],
                   "-inf": [1.0, -math.inf, 0, 0, 0], "zero": [0.0] * 5, "negative zero": [-0.0] * 5,
                   "empty": [], "short": [1.0] * 4, "long": [1.0] * 6, "enormous": [1.0] * 20000}
            for name, vector in bad.items():
                with self.subTest(mode=mode, vector=name), self.assertRaises(ValueError):
                    ask(vector, mode)
            for name, vector in (("1e300", [1e300, 0, 0, 0, 0]), ("1e39", [1e39] * 5),
                                 ("big int", [10 ** 400, 0, 0, 0, 0]), ("1e-320", [1e-320] * 5),
                                 ("mixed", [3e38, 1e-45, -3e38, 0, 0])):
                with self.subTest(mode=mode, vector=name):
                    try:
                        ask(vector, mode)
                    except ValueError:
                        pass
        for count in (0, 2):
            class Many(Words):
                def embed_query(self, texts):
                    return [unit] * count

            with self.subTest(vectors=count), self.assertRaises(ValueError):
                self.open("x", "embedder", embedder=Many()).recall("port")

    def test_reader_with_impossible_weights_never_leaks_them(self):
        for name, value in (("nan", math.nan), ("inf", math.inf), ("overflow", 3e38)):
            folder = self.root / name
            write_model(folder, scoring=True)
            weights = folder / "model.safetensors"
            data = bytearray(weights.read_bytes())
            start = 8 + struct.unpack_from("<Q", data)[0]
            header = json.loads(data[8:start])
            for tensor in ("classifier.weight", "classifier.bias"):
                low, high = header[tensor]["data_offsets"]
                data[start + low:start + high] = struct.pack("<f", value) * ((high - low) // 4)
            weights.write_bytes(data)
            for mode in ("reader", "both"):
                with self.subTest(weights=name, mode=mode):
                    try:
                        store = self.open(f"{name}-{mode}", mode, reader=AgentModel(str(folder)))
                        store.write("a", [Entry(f"k{i}", f"port {i}") for i in range(25)])
                        hits = store.recall("port", k=25)
                    except Exception:
                        continue  # Refusing the model is right. Which error is the loader's business.
                    self.assertEqual(len(self.check(hits, 25)), 25)

    def test_enormous_texts_finish_quickly(self):
        size = 1 << 20
        texts = {"spaced": "port " * (size // 5), "solid": "x" * size, "wide": "中" * (size // 3),
                 "marks": "e" + "\u0301" * (size // 2), "punctuation": "?" * size,
                 "many": " ".join(f"w{i}" for i in range(150000))}
        for mode in self.MODES:
            with self.subTest(mode=mode):
                store = self.open(mode, mode)
                store.write("a", [Entry(f"t/{name}", text) for name, text in texts.items()])
                started = time.monotonic()
                hits = self.recall(store, "port", k=10)
                self.assertIn("t/spaced", [h[0] for h in hits])
                for name, text in texts.items():
                    with self.subTest(query=name):
                        for key, found, _ in self.recall(store, text, k=10):
                            self.assertEqual(found, texts[key[2:]])
                self.assertLess(time.monotonic() - started, 30)

    def test_odd_unicode_comes_back_unchanged(self):
        texts = {"nul": "port\0red", "marks": "cafe\u0301 port z\u0351\u0352\u0353", "cjk": "中文 port 港口",
                 "emoji": "port 👩‍👩‍👧 🇳🇿", "rtl": "port \u202eמערכת مرحبا\u202c", "odd": "port \ufffd\uffff\U0010ffff"}
        keys = {name: f"{text.replace(chr(0), '')}/{name}" for name, text in texts.items()}
        for mode in self.MODES:
            with self.subTest(mode=mode):
                store = self.open(mode, mode)
                store.write("a", [Entry(keys[n], t) for n, t in texts.items()])
                written = {keys[n]: t for n, t in texts.items()}
                for query in ["port", *texts.values(), "\0", "port\0", "\u0301", "👩", "\u202e", "中"]:
                    with self.subTest(query=ascii(query)):
                        try:
                            hits = self.recall(store, query, k=10)
                        except ValueError:
                            self.assertIn("\0", query)
                            continue
                        for key, text, _ in hits:
                            self.assertEqual(text, written[key])
                self.assertEqual({h[0] for h in self.recall(store, "port", k=10)} - {keys["nul"]},
                                 set(written) - {keys["nul"]})
                for request, key, text in (("key", "\ud800", "port"), ("text", "s", "port \ud800")):
                    with self.subTest(surrogate=request), self.assertRaises((ValueError, TypeError)):
                        store.write(request, [Entry(key, text)])
                with self.assertRaises(ValueError):
                    store.write("nul-key", [Entry("a\0b", "port")])
                self.assertEqual(len(self.recall(store, "port", k=100)), len(texts))

    def test_separator_keys_do_not_join_unrelated_groups(self):
        lone = [":", "::", "/", "///", "#", "a/", "b/", "a#b:", "x" * 4096, "y" * 4095 + "/", "plain"]
        for mode in self.MODES:
            with self.subTest(mode=mode):
                store = self.open(mode, mode)
                store.write("a", [Entry(f"old/{i}", "lunch") for i in range(20)])
                entries = []
                for i, key in enumerate(lone):
                    # A strong match of another group sits right beside each one.
                    entries += [Entry(f"strong{i}:1", "which gateway port"), Entry(key, "deploy port")]
                store.write("b", entries + [Entry("chat/1", "which gateway port"), Entry("chat/2", "deploy port")])
                hits = self.recall(store, "gateway port", k=100)
                scores = {key: score for key, _, score in hits}
                self.assertLessEqual(set(lone), set(scores))
                if mode == "embedder":
                    for key in lone:
                        self.assertAlmostEqual(scores[key], scores["plain"], places=6, msg=key[:20])
                    self.assertGreater(scores["chat/2"], scores["plain"])

    def test_old_revisions_forks_merge_and_compaction(self):
        for mode in self.MODES:
            with self.subTest(mode=mode):
                main = self.open(mode, mode)
                first = main.write("a", [Entry("chat/1", "red port"), Entry("chat/2", "the port is 80"),
                                         Entry("solo", "blue port")])
                then = self.recall(main)
                main.fork("f", "child")
                main.fork("g", "sibling")
                child = self.open(mode, mode, branch="child")
                sibling = self.open(mode, mode, branch="sibling")
                sibling.write("s", [Entry("sibling", "port port")])
                main.write("b", [Entry("chat/1", erase=True), Entry("late", "port")])
                self.assertSame(self.recall(main, at=first.revision), then)
                self.assertSame(self.recall(child), then)
                self.assertEqual({h[0] for h in self.recall(main)}, {"chat/2", "solo", "late"})
                self.assertEqual({h[0] for h in self.recall(sibling)}, {"chat/1", "chat/2", "solo", "sibling"})
                child.write("c", [Entry("mine", "port what")])
                self.assertEqual({h[0] for h in self.recall(child)}, {"chat/1", "chat/2", "solo", "mine"})
                merged = main.merge("m", "child")
                live = self.recall(main)
                self.assertEqual({h[0] for h in live}, {"chat/2", "solo", "late", "mine"})

                main.compact(keep_revisions=1)
                self.assertSame(self.recall(main), live)
                self.assertSame(self.recall(main, at=merged.revision), live)
                for handle in (main, self.open(mode, mode)):
                    for k in (0, 5):
                        with self.subTest(k=k), self.assertRaisesRegex(ValueError, "expired"):
                            handle.recall("port", k=k, at=first.revision)

    def test_a_handle_left_stale_by_compaction_never_returns_erased_text(self):
        for mode in self.MODES:
            with self.subTest(mode=mode):
                stale = self.open(mode, mode)
                stale.write("a", [Entry("secret/1", "port secret"), Entry("secret/2", "port")])
                self.assertEqual(len(self.recall(stale)), 2)
                other = self.open(mode, mode)
                other.write("b", [Entry("secret/1", erase=True)])
                other.compact(keep_revisions=1)
                for attempt in range(2):
                    try:
                        hits = self.recall(stale)
                    except (ValueError, RuntimeError, OSError):
                        continue
                    self.assertEqual([h[:2] for h in hits], [("secret/2", "port")])

    def run_threads(self, jobs, timeout=90):
        """Run every job, fail on its first error, and fail instead of hanging."""
        failures = []

        def guard(job):
            try:
                job()
            except BaseException as exc:
                failures.append(exc)

        threads = [threading.Thread(target=guard, args=(job,), daemon=True) for job in jobs]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + timeout
        for thread in threads:
            thread.join(max(0, deadline - time.monotonic()))
        self.assertFalse(any(thread.is_alive() for thread in threads), f"deadlock or too slow: {failures}")
        if failures:
            raise failures[0]

    def rounds(self, i):
        erase = [Entry(f"gen{i - 1}", erase=True)] if i else []
        return [Entry("pair/left", f"port {i}"), Entry(f"gen{i}", f"port {i}"),
                Entry("pair/right", f"port {i}"), *erase]

    def one_revision(self, hits):
        found = {key: text for key, text, _ in hits}
        number = found.get("pair/left", "port ?").split()[1]
        self.assertEqual(found, {key: f"port {number}" for key in ("pair/left", "pair/right", f"gen{number}")})

    def test_recall_while_others_write(self):
        for mode in self.MODES:
            for shared in (True, False):
                with self.subTest(mode=mode, one_handle=shared):
                    name = f"{mode}{shared}"
                    writer = self.open(name, mode)
                    writer.write("r0", self.rounds(0))
                    readers = [writer if shared else self.open(name, mode) for _ in range(3)]
                    done = threading.Event()

                    def write():
                        try:
                            for i in range(1, 41):
                                writer.write(f"r{i}", self.rounds(i))
                                if not i % 8:
                                    writer.fork(f"f{i}", f"branch{i}")
                                    writer.checkpoint()
                        finally:
                            done.set()

                    def read(store):
                        while True:
                            last = done.is_set()
                            self.one_revision(self.recall(store, k=10))
                            if last:
                                return

                    self.run_threads([write] + [lambda store=store: read(store) for store in readers])
                    self.assertEqual(dict((r[0], r[1]) for r in self.recall(writer))["gen40"], "port 40")

    def test_recall_while_another_thread_compacts(self):
        for mode in ("words", "both"):
            for shared in (True, False):
                with self.subTest(mode=mode, one_handle=shared):
                    name = f"{mode}{shared}"
                    writer = self.open(name, mode)
                    writer.write("r0", self.rounds(0))
                    readers = [writer if shared else self.open(name, mode) for _ in range(2)]
                    done = threading.Event()

                    def write():
                        try:
                            for i in range(1, 21):
                                writer.write(f"r{i}", self.rounds(i))
                                if not i % 4:
                                    writer.compact(keep_revisions=2)
                        finally:
                            done.set()

                    def read(store):
                        while not done.is_set():
                            try:
                                hits = self.recall(store, k=10)
                            except (ValueError, RuntimeError, OSError):
                                if not shared:
                                    store.close()
                                    store = self.open(name, mode)
                                continue
                            self.one_revision(hits)

                    self.run_threads([write] + [lambda store=store: read(store) for store in readers])
                    self.one_revision(self.recall(self.open(name, mode), k=10))

    def test_close_during_recall(self):
        for mode in self.MODES:
            with self.subTest(mode=mode):
                seeded = self.open(mode, mode)
                seeded.write("r0", self.rounds(0))
                seeded.close()
                for _ in range(10):
                    store = self.open(mode, mode)
                    started = threading.Barrier(4, timeout=30)

                    def read():
                        started.wait()
                        with self.assertRaisesRegex(RuntimeError, "closed"):
                            while True:
                                self.one_revision(self.recall(store, k=10))

                    def close():
                        started.wait()
                        time.sleep(0.002)
                        store.close()

                    self.run_threads([read, read, read, close], timeout=60)


if __name__ == "__main__":
    unittest.main()
