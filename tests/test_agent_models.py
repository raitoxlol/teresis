import hashlib
import io
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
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

    def test_longest_wordpieces_with_nearby_vocabulary_entries(self):
        write_model(self.root, scoring=False)
        words = WORDS.copy()
        words[8:13] = ["portsea", "##sea", "##ss", "##", "##ß"]
        (self.root / "vocab.txt").write_text("\n".join(words) + "\n", encoding="utf-8")
        tokens = AgentModel(str(self.root)).tokens
        # Both portsea and ##sea sort before the requested text but neither fits.
        self.assertEqual(tokens("portsss"), [5, words.index("##ss"), 7])
        self.assertEqual(tokens("portßs"), [5, words.index("##ß"), 7])
        self.assertEqual(tokens("the portssx blue"), [4, 1, 13])
        self.assertEqual(tokens("port" + "s" * 96), [5] + [words.index("##ss")] * 48)
        self.assertEqual(tokens("port" + "s" * 97), [1])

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

    def test_every_length_matches_a_plain_implementation(self):
        # Rows are worked out in groups of 12, 6, 4 and 1.
        tensors = write_model(self.root, scoring=True)
        reader = AgentModel(str(self.root))
        question = [2, *reader.tokens("what port?"), 3]
        for size in range(1, 28):
            text = " ".join(("red", "blue", "the", "port", "80")[i % 5] for i in range(size))
            with self.subTest(size=size):
                ids = question + reader.tokens(text) + [3]
                self.assertAlmostEqual(reader.score("what port?", [text])[0],
                                       reference(tensors, ids, len(question), scoring=True), places=4)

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

    def test_name_covers_the_vocabulary(self):
        write_model(self.root, scoring=False)
        vocabulary = self.root / "vocab.txt"
        words = vocabulary.read_bytes()
        name = AgentModel(str(self.root)).name
        # Line endings do not change what the model does.
        vocabulary.write_bytes(words.replace(b"\n", b"\r\n"))
        self.assertEqual(AgentModel(str(self.root)).name, name)
        # The same words on other rows give other vectors.
        lines = words.splitlines()
        a, b = lines.index(b"red"), lines.index(b"blue")
        lines[a], lines[b] = lines[b], lines[a]
        vocabulary.write_bytes(b"\n".join(lines) + b"\n")
        self.assertNotEqual(AgentModel(str(self.root)).name, name)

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

    def test_load_picks_the_reader_asked_for(self):
        root = self.root / "models"
        for part, seed in (("embed", 1), ("reader", 1), ("fast", 2)):
            write_model(root / part, scoring=part != "embed", seed=seed)
        reader, fast = agent_models.load(root)[1], agent_models.load(root, fast=True)[1]
        self.assertTrue(reader.reads and fast.reads)
        self.assertNotEqual(reader.name, fast.name)
        (root / "fast").rename(root / "gone")
        with self.assertRaisesRegex(ValueError, "teresis agent-models"):
            agent_models.load(root, fast=True)


# Loads each folder it is given, in a process of its own, so a crash, a hang or a
# runaway allocation fails one test and not the whole run.
CHILD = """
import json, sys
try:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (1 << 31, 1 << 31))
except (ImportError, ValueError, OSError):
    pass
from teresis._mmap_native import AgentModel
for line in sys.stdin:
    folder, use = json.loads(line)
    try:
        model = AgentModel(folder)
        if use:
            if model.reads:
                model.score("what port?", ["the port is 80", "red"])
            else:
                model.encode(["the red port", ""])
        outcome = "loaded"
    except ValueError as error:
        outcome = "ValueError: " + str(error)
    except BaseException as error:
        outcome = "other error: " + type(error).__name__ + ": " + str(error)
    print(json.dumps(outcome), flush=True)
"""
REFUSED = "ValueError: unsupported model"
QUERY = "bert.encoder.layer.0.attention.self.query.weight"


class HostileModelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.count = 0
        self.tensors = {}
        for role in ("reader", "encoder"):
            write_model(self.root / role, scoring=role == "reader")

    def copy(self, role="reader"):
        self.count += 1
        folder = self.root / f"case{self.count}"
        shutil.copytree(self.root / role, folder)
        return folder

    def having(self, name, content, role="reader"):
        """A good folder with one file replaced."""
        folder = self.copy(role)
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_bytes(content.encode() if isinstance(content, str) else content)
        return folder

    def parts(self, role="reader"):
        raw = (self.root / role / "model.safetensors").read_bytes()
        end = 8 + struct.unpack("<Q", raw[:8])[0]
        return raw[8:end].decode().rstrip(), raw[end:]

    def weights(self, header, body, role="reader"):
        text = (header if isinstance(header, str) else json.dumps(header)).encode()
        text += b" " * (-len(text) % 8)
        return self.having("model.safetensors", struct.pack("<Q", len(text)) + text + body, role)

    def edited(self, change, role="reader"):
        """change(header, body) edits the header in place and may return a new body."""
        text, body = self.parts(role)
        header = json.loads(text)
        changed = change(header, body)
        return self.weights(header, body if changed is None else changed, role)

    def filled(self, values, role="reader"):
        """values maps a tensor name to {position: number}, or to one number for all of it."""
        def change(header, body):
            body = bytearray(body)
            for name, new in values.items():
                first, last = header[name]["data_offsets"]
                if not isinstance(new, dict):
                    new = dict.fromkeys(range((last - first) // 4), new)
                for i, value in new.items():
                    struct.pack_into("<f", body, first + i % ((last - first) // 4) * 4, value)
            return bytes(body)
        return self.edited(change, role)

    def config(self, key, raw, role="reader"):
        """config.json with one value written exactly as given. None removes the key."""
        values = json.loads((self.root / role / "config.json").read_text())
        values.pop(key, None)
        items = [f"{json.dumps(k)}: {json.dumps(v)}" for k, v in values.items()]
        if raw is not None:
            items.append(f"{json.dumps(key)}: {raw}")
        return self.having("config.json", "{" + ", ".join(items) + "}", role)

    def outcomes(self, folders, use=False):
        jobs = "".join(json.dumps([str(f), use]) + "\n" for f in folders)
        source = str(Path(agent_models.__file__).resolve().parent.parent)
        try:
            done = subprocess.run([sys.executable, "-c", CHILD], input=jobs.encode(), capture_output=True,
                                  timeout=30, env={**os.environ, "PYTHONPATH": source})
            printed, ending = done.stdout, f"the process died with code {done.returncode}: {done.stderr[-300:]!r}"
        except subprocess.TimeoutExpired as expired:
            printed, ending = expired.stdout or b"", "the process hung"
        out = [json.loads(line) for line in printed.splitlines()]
        if len(out) < len(folders):
            out += [ending] + ["not run"] * (len(folders) - len(out) - 1)
        return out

    def assert_outcomes(self, cases, expected=REFUSED, use=False):
        """cases is a list of (label, folder)."""
        for (label, _), outcome in zip(cases, self.outcomes([f for _, f in cases], use), strict=True):
            with self.subTest(label):
                self.assertTrue(outcome.startswith(expected), outcome[:400])

    def test_vocabulary_has_one_line_per_id_and_no_duplicates(self):
        def lines(words):
            return "".join(w + "\n" for w in words)

        bad = {
            "duplicates appended": lines(WORDS + ["the"] * 50),
            "one duplicate appended": lines(WORDS + ["ss"]),
            "word replaced by a duplicate": lines(WORDS[:-1] + ["the"]),
            "special token twice": lines(WORDS[:-1] + ["[CLS]"]),
            "one line short": lines(WORDS[:-1]),
            "one line long": lines(WORDS + ["extra"]),
            "only the special tokens": lines(WORDS[:4]),
            "empty": "",
        }
        for token in ("[UNK]", "[CLS]", "[SEP]"):
            bad["no " + token] = lines(["other" if w == token else w for w in WORDS])
        for end in range(0, len(lines(WORDS[:-1])), 5):
            bad[f"cut at byte {end}"] = lines(WORDS)[:end]
        self.assert_outcomes([(label, self.having("vocab.txt", text)) for label, text in bad.items()])
        self.assert_outcomes([(label, self.having("vocab.txt", text)) for label, text in (
            ("windows line ends", lines(WORDS).replace("\n", "\r\n")),
            ("no final newline", lines(WORDS)[:-1]))], "loaded", use=True)

    def test_layer_norm_eps_is_a_whole_finite_positive_number(self):
        bad = ["1e999", "1e39", "1e-999", "0", "-0.0", "-1e-12", "-1", "NaN", "nan", "Infinity", "inf", "-inf",
               "1e-12x", "1e-12.5", "1e", "0x1p-3", "abc", '"abc"', '"1e-12"', "true", "null", "[1e-12]",
               '{"a": 1}', ""]
        self.assert_outcomes([(raw, self.config("layer_norm_eps", raw)) for raw in bad])
        self.assert_outcomes([(raw, self.config("layer_norm_eps", raw))
                              for raw in (None, "1e-12", "1e-05", "0.00001", "1E-6")], "loaded", use=True)

    def test_absurd_dimensions(self):
        keys = ("hidden_size", "num_attention_heads", "intermediate_size", "num_hidden_layers", "vocab_size",
                "max_position_embeddings")
        values = ("0", "-1", "-8", "1000000000", "100000000000000", str(2 ** 32 + 8), str(2 ** 64 + 8),
                  "1" + "0" * 400, "8.5", "1e3", '"8"', "[8]", "true", "null", "", None)
        cases = [(f"{key} = {str(raw)[:30]}", self.config(key, raw)) for key in keys for raw in values]
        cases += [(f"layers = {n}", self.config("num_hidden_layers", str(n))) for n in (3, 48, 49)]
        self.assert_outcomes(cases)

    def test_json_that_is_not_json(self):
        good = (self.root / "reader" / "config.json").read_text()
        body = good[:-1]
        deep = 100_000
        bad = {f"cut at byte {end}": good[:end] for end in range(len(good))}
        bad.update({
            "not an object": "[1]",
            "text after": good + "x",
            "brace after": good + "}",
            "second object": good + "{}",
            "nul after": good + "\0",
            "trailing comma": body + ",}",
            "duplicate key": body + ', "hidden_size": 8}',
            "duplicate unused key": body + ', "a": 1, "a": 2}',
            "unknown escape": body + r', "a": "\q"}',
            "short unicode escape": body + r', "a": "\u12"}',
            "bad unicode escape": body + r', "a": "\u12G4"}',
            "escape at the end": body + ', "a": "\\',
            "bare word": body + ', "a": bogus}',
            "square closed by brace": body + ', "a": [1}}',
            "brace closed by square": body + ', "a": {"b": 1]}',
            "deep arrays": body + ', "a": ' + "[" * deep + "]" * deep + "}",
            "deep objects": body + ', "a": ' + '{"a":' * deep + "1" + "}" * deep + "}",
            "deep and never closed": body + ', "a": ' + "[" * 2_000_000,
            "deep from the start": "[" * 2_000_000,
        })
        self.assert_outcomes([(label, self.having("config.json", text)) for label, text in bad.items()])
        nested = body + r', "id2label": {"0": "A\n\"\\\/\u00e9"}, "a": [[1, -2.5e-3], {"b": null}, false]}'
        self.assert_outcomes([("ordinary nesting and escapes", self.having("config.json", nested))],
                             "loaded", use=True)

    def test_optional_files_are_checked_too(self):
        deep = "[" * 100_000 + "]" * 100_000
        for name, good in (("tokenizer_config.json", '{"do_lower_case": true, "a": {"b": [1]}}'),
                           ("1_Pooling/config.json", '{"word_embedding_dimension": 8, "pooling_mode_mean_tokens": true}')):
            with self.subTest(name):
                bad = {f"cut at byte {end}": good[:end] for end in range(1, len(good))}
                bad.update({"text after": good + "x", "not an object": "[1]", "duplicate key": good[:-1] + ', "z": 1, "z": 2}',
                            "deep": good[:-1] + ', "z": ' + deep + "}"})
                self.assert_outcomes([(label, self.having(name, text, "encoder")) for label, text in bad.items()])
                self.assert_outcomes([("good", self.having(name, good, "encoder"))], "loaded", use=True)

    def test_damaged_weight_files(self):
        raw = (self.root / "reader" / "model.safetensors").read_bytes()
        end = 8 + struct.unpack("<Q", raw[:8])[0]
        cuts = [0, 1, 7, 8, 9, 10, end // 4, end // 2, end - 9, end - 1, end, end + 1, end + 3,
                (end + len(raw)) // 2, len(raw) - 4, len(raw) - 1]
        cases = [(f"cut at byte {n}", self.having("model.safetensors", raw[:n])) for n in cuts]
        cases += [(f"header length {n}", self.having("model.safetensors", struct.pack("<Q", n) + raw[8:]))
                  for n in (0, 1, len(raw) - 7, 1 << 32, (1 << 64) - 1, (1 << 64) - 8)]
        text, body = self.parts()
        metadata = '{"__metadata__": {"format": "pt"}, '
        cases += [(label, self.weights(header, body)) for label, header in (
            ("text after the header", text + "x"),
            ("second object after the header", text + "{}"),
            ("duplicate tensor", text[:-1] + f', "{QUERY}": {json.dumps(json.loads(text)[QUERY])}}}'),
            ("duplicate field", text.replace('"dtype": "F32"', '"dtype": "F32", "dtype": "F32"', 1)),
            ("unknown escape", metadata.replace('"pt"', r'"\q"') + text[1:]),
            ("deep metadata", '{"__metadata__": ' + "[" * 100_000 + "]" * 100_000 + ", " + text[1:]),
            ("entry that is not an object", text[:-1] + ', "extra": 5}'),
        )]
        self.assert_outcomes(cases)
        self.assert_outcomes([("metadata", self.weights(metadata + text[1:], body))], "loaded", use=True)

    def test_tensor_shapes_and_offsets(self):
        def field(name, key, value):
            def change(header, body):
                header[name][key] = value(header[name][key]) if callable(value) else value
            return self.edited(change)

        cases = []
        for label, value in (
                ("negative", lambda s: [-s[0], s[1]]), ("both negative", lambda s: [-n for n in s]),
                ("a string", "8, 8"), ("strings", ["8", "8"]), ("an object", {"8": 8}), ("a number", 8),
                ("nested", [[8, 8]]), ("floats", [8.5, 8]), ("empty", []), ("zero", [0, 8]),
                ("huge", [1 << 28, 1 << 28]), ("overflowing", [1 << 32, 1 << 32]), ("enormous", [10 ** 30, 8]),
                ("wrapping", [(1 << 64) + 8, 8]), ("many", [1 << 14] * 20), ("extra rank", [8, 8, 1])):
            cases.append(("shape " + label, field(QUERY, "shape", value)))
        for label, value in (
                ("negative", lambda o: [-o[0], o[1]]), ("negative end", lambda o: [o[0], -o[1]]),
                ("a string", lambda o: f"{o[0]}, {o[1]}"), ("strings", lambda o: [str(n) for n in o]),
                ("an object", lambda o: {str(o[0]): o[1]}), ("floats", lambda o: [o[0] + 0.5, o[1]]),
                ("reversed", lambda o: o[::-1]), ("one", lambda o: o[:1]), ("three", lambda o: o + [o[1]]),
                ("past the data", lambda o: [1 << 40, (1 << 40) + o[1] - o[0]]),
                ("overflowing", lambda o: [(1 << 64) + o[0], (1 << 64) + o[1]]), ("missing", None)):
            cases.append(("offsets " + label, field(QUERY, "data_offsets", value)))

        def add(offsets, data=8, dtype="I64"):
            def change(header, body):
                header["extra"] = dict(dtype=dtype, shape=[1], data_offsets=[
                    n + len(body) if n >= 0 else header[QUERY]["data_offsets"][0] - n - 1 for n in offsets])
                return body + bytes(data)
            return self.edited(change)

        def raw_extra(offsets):
            def change(header, body):
                header["extra"] = dict(dtype="I64", shape=[1], data_offsets=offsets)
            return self.edited(change)

        def share_between_layers(header, body):
            header[QUERY.replace("layer.0", "layer.1")]["data_offsets"] = header[QUERY]["data_offsets"]

        def overlap_by_one_value(header, body):
            first, last = header["classifier.weight"]["data_offsets"]
            header["classifier.weight"]["data_offsets"] = [first - 4, last - 4]

        def two_unused(header, body):
            for name, first in (("extra", 0), ("other", 4)):
                header[name] = dict(dtype="I64", shape=[1], data_offsets=[len(body) + first, len(body) + first + 8])
            return body + bytes(16)

        cases += [
            ("two layers on the same data", self.edited(share_between_layers)),
            ("overlap by one value", self.edited(overlap_by_one_value)),
            ("two unused tensors overlap", self.edited(two_unused)),
            ("unused tensor inside a used one", add([-1, -9])),
            ("unused tensor ends past the data", add([0, 16])),
            ("unused tensor far outside", raw_extra([1 << 40, (1 << 40) + 8])),
            ("unused tensor overflowing", raw_extra([0, 10 ** 30])),
            ("unused tensor negative", raw_extra([-8, 0])),
            ("unused tensor offsets not an array", raw_extra("0, 8")),
        ]
        self.assert_outcomes(cases)
        self.assert_outcomes([("unused tensor of another type", add([0, 8]))], "loaded", use=True)

    def test_weights_that_are_not_finite(self):
        cases = []
        for name in ("bert.embeddings.word_embeddings.weight", "bert.embeddings.position_embeddings.weight",
                     "bert.embeddings.token_type_embeddings.weight", "bert.embeddings.LayerNorm.weight",
                     QUERY, "bert.encoder.layer.1.output.dense.bias", "bert.pooler.dense.weight",
                     "classifier.weight", "classifier.bias"):
            for position, value in ((0, math.nan), (-1, math.inf), (-1, -math.inf)):
                cases.append((f"{name} {value}", self.filled({name: {position: value}})))
        self.assert_outcomes(cases)

    def test_huge_finite_weights_never_give_a_non_finite_answer(self):
        last = f"encoder.layer.{LAYERS - 1}.output.LayerNorm"
        cases = [
            ("score", self.filled({"bert.pooler.dense.bias": 3e38, "classifier.weight": 3e38})),
            ("encode", self.filled({last + ".weight": 3e38, last + ".bias": 3e38}, "encoder")),
        ]
        self.assert_outcomes(cases, "ValueError", use=True)

    def test_only_regular_files_are_read(self):
        def replace(name, make):
            folder = self.copy("encoder")
            path = folder / name
            path.parent.mkdir(exist_ok=True)
            path.unlink(missing_ok=True)
            make(path)
            return folder

        kinds = {"directory": Path.mkdir, "endless device": lambda p: p.symlink_to("/dev/zero"),
                 "empty device": lambda p: p.symlink_to("/dev/null")}
        if hasattr(os, "mkfifo"):
            kinds["pipe"] = os.mkfifo
        for name in ("config.json", "vocab.txt", "model.safetensors", "tokenizer_config.json",
                     "1_Pooling/config.json"):
            for kind, make in kinds.items():
                # One process each: a hang on one must not hide the next.
                self.assert_outcomes([(f"{kind} as {name}", replace(name, make))])

    def test_links_to_regular_files_are_followed(self):
        folder = self.root / "linked"
        folder.mkdir()
        for name in ("config.json", "vocab.txt", "model.safetensors"):
            (folder / name).symlink_to(self.root / "reader" / name)
        self.assert_outcomes([("links", folder)], "loaded", use=True)

    def test_text_files_have_a_size_limit(self):
        padding = " " * (64 << 20)
        good = (self.root / "encoder" / "config.json").read_text()
        cases = [
            ("config.json", self.having("config.json", good + padding, "encoder")),
            ("vocab.txt", self.having("vocab.txt", "\n".join(WORDS[:-1] + ["x" * (64 << 20)]) + "\n", "encoder")),
            ("tokenizer_config.json", self.having("tokenizer_config.json", "{" + padding + "}", "encoder")),
            ("1_Pooling/config.json", self.having("1_Pooling/config.json", "{" + padding + "}", "encoder")),
        ]
        for case in cases:
            self.assert_outcomes([case])

    def test_empty_and_enormous_text(self):
        reader = AgentModel(str(self.root / "reader"))
        encoder = AgentModel(str(self.root / "encoder"))
        texts = ["", " \t\r\n", "\0", "?" * 100_000, "red " * 500_000, "x" * 4_000_000,
                 "\u0301\u200b\ufffd\U0010ffff\U0001f600 中" * 1000]
        self.assertEqual(reader.tokens(""), [])
        self.assertEqual(len(reader.tokens("red " * 500_000)), 500_000)
        for token in (t for text in texts for t in reader.tokens(text)):
            self.assertIn(token, range(len(WORDS)))
        self.assertEqual(reader.score("port", []), [])
        self.assertEqual(encoder.encode([]), [])
        for query in ("", "red " * 500_000):
            scores = reader.score(query, texts)
            self.assertEqual(len(scores), len(texts))
            self.assertTrue(all(map(math.isfinite, scores)))
        for vector in encoder.encode(texts):
            self.assertAlmostEqual(sum(v * v for v in vector), 1, places=4)

    def test_names_of_stored_vectors_do_not_change(self):
        # Journals keep this name. Fixed weights, so it is the same on every machine.
        def change(header, body):
            return struct.pack(f"<{len(body) // 4}f", *((i % 97 - 48) / 64 for i in range(len(body) // 4)))

        self.assertEqual(AgentModel(str(self.edited(change))).name, "native:bert-2x8:eed40e375522bbeb")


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

    def test_long_messages_from_one_thread_do_not_fill_every_place(self):
        def homes(size, step=1):
            with AgentStore(self.root / f"{size}-{step}.agent", embedder=Words()) as s:
                text = "deploy port " + "x" * size
                s.write("a", [Entry(f"n{i}", "port " + "lunch " * 9) for i in range(12)])
                s.write("b", [Entry(f"one:{i * step}", text) for i in range(1, 7)] + [Entry("two:1", text)])
                hits = s.recall("deploy port", k=19)
                scores = [h.score for h in hits]
                self.assertEqual(scores, sorted(scores, reverse=True))
                self.assertEqual(len({h.key for h in hits}), 19)
                return [h.key.split(":")[0] for h in hits]

        self.assertIn("two", homes(2000)[:4])
        # Short lines need each other, so they stay together.
        self.assertEqual(homes(1)[:6], ["one"] * 6)

    def test_a_long_answer_survives_several_results_near_it(self):
        long = "x" * 2000
        with AgentStore(self.path, embedder=Words()) as s:
            s.write("a", [Entry(f"n{i}", "lunch " * 9) for i in range(20)])
            s.write("b", [Entry(f"chat:{i}", "gateway deploy port " + long) for i in (1, 3, 5)]
                    + [Entry("chat:6", "deploy port " + long)] + [Entry(f"other{i}", "deploy port " + long) for i in range(6)])
            self.assertIn("chat:6", [h.key for h in s.recall("gateway deploy port", k=5)])

    def test_chinese_and_japanese_match_inside_a_sentence(self):
        with AgentStore(self.path, embedder=Words()) as s:
            s.write("a", [Entry("zh", "我们决定把网关部署在端口8080上，因为防火墙只开放了它"),
                          Entry("ja", "本番環境のデプロイは金曜日の夜に行うと決めました"),
                          Entry("ko", "배포는 금요일 밤에 합니다"),
                          *(Entry(f"n{i}", "今天的午饭很好吃 昼ご飯はおいしかった") for i in range(20))])
            for question, key in (("网关用哪个端口？", "zh"), ("防火墙", "zh"), ("デプロイはいつ？", "ja"),
                                  ("本番環境", "ja"), ("8080", "zh"), ("금요일", "ko")):
                with self.subTest(question):
                    self.assertEqual(s.recall(question, k=1)[0].key, key)
                    self.assertEqual(s.search(question, k=1)[0].key, key)
                    self.assertEqual(s.search(question, k=1, expanded=True)[0].key, key)

    def test_a_model_sits_out_a_question_it_cannot_read(self):
        self.assertTrue(self.reader.understands("which port? 端口"))
        self.assertTrue(self.reader.understands("¿qué puerto? 어느 포트"))
        self.assertTrue(self.reader.understands(""))
        self.assertFalse(self.reader.understands("网关用哪个端口 8080"))
        self.assertFalse(self.reader.understands("デプロイはいつ"))

        class Encoder(Words):
            asked = []

            def understands(self, text):
                return "port" in text

            def embed_query(self, texts):
                self.asked += texts
                return self.embed(texts)

        with AgentStore(self.path, embedder=Encoder(), reader=self.reader) as s, \
                AgentStore(self.root / "plain.agent") as plain:
            for store in (s, plain):
                store.write("a", [Entry(f"n{i}", "网关端口" * i + " port") for i in range(1, 9)])
            self.assertEqual([h.key for h in s.recall("网关用哪个端口")], [h.key for h in plain.recall("网关用哪个端口")])
            self.assertEqual(Encoder.asked, [])
            s.recall("port")
            self.assertEqual(Encoder.asked, ["port"])

    def test_a_file_from_before_pairs_searches_like_a_new_one(self):
        # Written by the engine before Chinese and Japanese were split:
        # a compacted, checkpointed journal with its index.
        source = Path(__file__).parent / "fixtures"
        texts = json.loads((source / "agent_cjk.json").read_text())
        for index in (False, True):
            old = self.root / f"old{index}.agent"
            old.write_bytes((source / "agent_cjk.agent").read_bytes())
            if index:
                Path(f"{old}-index").write_bytes((source / "agent_cjk.agent-index").read_bytes())
            with AgentStore(old) as a, AgentStore(self.root / f"new{index}.agent") as b:
                b.write("a", [Entry(k, t) for k, t in texts])
                for turn in range(2):
                    for question in ("端口", "网关端口8080", "デプロイ", "port", "部署port", "夜"):
                        for expanded in (False, True):
                            with self.subTest(question, index=index, expanded=expanded, turn=turn):
                                found = [[(h.key, round(h.score)) for h in s.search(question, k=9, expanded=expanded)]
                                         for s in (a, b)]
                                self.assertTrue(found[0])
                                self.assertEqual(*found)
                    for s in (a, b):
                        s.write("later", [Entry("later", "新的端口 port デプロイ")])

    def test_numbered_notes_far_apart_are_not_a_conversation(self):
        with AgentStore(self.path, embedder=Words()) as s:
            s.write("a", [Entry(f"note/{i * 100}", "deploy port " + "x" * (2000 if i % 2 else 1)) for i in range(1, 8)])
            s.write("b", [Entry(f"n{i}", "port " + "lunch " * 9) for i in range(12)])
            numbered = [h.key.split("/")[-1] for h in s.recall("deploy port", k=19)][:7]
        with AgentStore(self.root / "y.agent", embedder=Words()) as s:
            s.write("a", [Entry(f"note-{i * 100}", "deploy port " + "x" * (2000 if i % 2 else 1)) for i in range(1, 8)])
            s.write("b", [Entry(f"n{i}", "port " + "lunch " * 9) for i in range(12)])
            self.assertEqual([h.key.split("-")[-1] for h in s.recall("deploy port", k=19)][:7], numbered)

    def test_only_a_short_next_line_takes_fifth_place(self):
        def fifth(size):
            with AgentStore(self.root / f"n{size}.agent", embedder=Words()) as s:
                s.write("a", [Entry(f"n{i}", "lunch") for i in range(20)])
                s.write("b", [Entry("top:1", "gateway deploy port")] + [Entry(f"mid{i}", "deploy port") for i in range(6)]
                        + [Entry("top:2", "port color " + "x" * size)])
                keys = [h.key for h in s.recall("gateway deploy port", k=8)]
                self.assertEqual(keys[0], "top:1")
                return keys[4]

        self.assertEqual(fifth(10), "top:2")
        self.assertNotEqual(fifth(700), "top:2")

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

    def test_wrong_typed_input(self):
        for mode in self.MODES:
            store = self.open(mode, mode)
            store.write("a", [Entry("k", "apple"), Entry("k2", "the apple")])
            before = self.recall(store, "apple")
            for query in (None, b"apple", bytearray(b"apple"), 5, 1.5, ["apple"]):
                with self.subTest(mode=mode, query=query), self.assertRaises(ValueError):
                    store.recall(query)
            for name in ("k", "at"):
                for value in (1.5, 1.0, None, "3", b"3", [3]):
                    with self.subTest(mode=mode, **{name: value}), self.assertRaises(ValueError):
                        store.recall("apple", **{name: value})
            self.assertEqual(self.recall(store, "apple"), before)

    def test_query_embedding_that_is_a_mapping(self):
        seeded = self.open("x", "embedder")
        seeded.write("a", [Entry("k", "port")])
        for mode in ("embedder", "both"):
            for answer in ({"a": 1}, {"a": [0.0, 1.0, 0.0, 0.0, 0.0]}):
                class Mapping(Words):
                    def embed_query(self, texts):
                        return answer

                with self.subTest(mode=mode, answer=answer), self.assertRaises(ValueError):
                    self.open("x", mode, embedder=Mapping()).recall("port")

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
