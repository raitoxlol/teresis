import hashlib
import io
import json
import math
import random
import struct
import tempfile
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


if __name__ == "__main__":
    unittest.main()
