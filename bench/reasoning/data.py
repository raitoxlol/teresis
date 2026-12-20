"""Pinned public inputs. Only the grader handles answer labels."""
from collections import defaultdict
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import tempfile
import zipfile

from bench.coverage_study import Question, longmem_rows, normalize

CHECKSUMS = {s[1]: s[0] for s in (x.split() for x in Path(__file__).with_name("checksums.txt").read_text().splitlines())}
RECALL = {"funes-memory": 240, "sharegpt-en": 100, "sharegpt-zh": 100, "swe-chat-pt": 36, "swe-chat-zh": 100}
EXPECTED = {"lme": 500, "lme-m": 500, "drop": 9536, "coqa": 7983, **RECALL}


def checked(root, name):
    path = root / name
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != CHECKSUMS[name]:
            raise ValueError(f"unexpected input revision in {name}")
    return path


def read_lines(path):
    with path.open(encoding="utf-8") as f:
        return list(map(json.loads, f))


def histories(root, name):
    for r in longmem_rows(root / name, name == "lme-m"):
        texts, roles, groups, support, sources, body = [], [], [], set(), set(), {}
        for g, (day, turns, sid) in enumerate(zip(r["haystack_dates"], r["haystack_sessions"],
                                                 r["haystack_session_ids"], strict=True)):
            if sid in r["answer_session_ids"]:
                sources.add(g)
            for turn in turns:
                prefix = f'{day} {turn["role"]}: '
                if turn.get("has_answer"):
                    support.add(len(texts))
                    body[len(texts)] = len(prefix.encode())
                texts.append(prefix + turn["content"])
                roles.append(turn["role"])
                groups.append(g)
        qid = r["question_id"]
        task = Question(qid, r["question_type"], r["question"], support, sources,
                        normalize(r["answer"]), qid.endswith("_abs"), body)
        yield texts, roles, groups, [(task, r["question_date"][:10].replace("/", "-"), [str(r["answer"])])]


def drop(root):
    with zipfile.ZipFile(checked(root, "drop.zip")) as archive:
        data = json.loads(archive.read("drop_dataset/drop_dataset_dev.json"))
    for index, section in enumerate(data.values()):
        tasks = []
        for position, q in enumerate(section["qa_pairs"]):
            alternatives = []
            for a in [q["answer"], *q.get("validated_answers", [])]:
                date = " ".join(a["date"][k] for k in ("day", "month", "year") if a["date"][k])
                value = a["number"] or " ".join(a["spans"]) or date
                if value:
                    alternatives.append(value)
            if not alternatives:
                raise ValueError("no DROP answer")
            # One public question ID occurs twice. Keep both rows.
            task = Question(f"{index}/{position}", "passage", q["question"], {0}, {0})
            tasks.append((task, "", alternatives))
        yield [section["passage"]], [""], [0], tasks


def coqa(root):
    stories = json.loads(checked(root, "coqa.json").read_bytes())["data"]
    if len(stories) != 500:
        raise ValueError("incomplete CoQA development set")
    for i, story in enumerate(stories):
        tasks = []
        annotations = [story["answers"], *story["additional_answers"].values()]
        for q, *answers in zip(story["questions"], *annotations, strict=True):
            turn = q["turn_id"]
            if any(a["turn_id"] != turn for a in answers):
                raise ValueError("misaligned CoQA annotations")
            refs = [a["input_text"] for a in answers]
            unknown = all(ref.strip().casefold() == "unknown" for ref in refs)
            task = Question(f"{i}/{turn}", "story", q["input_text"], {0}, {0}, absent=unknown)
            tasks.append((task, "", refs))
        yield [story["story"]], [""], [0], tasks


def message_text(message):
    parts = [message.get("reasoning_content"), message.get("content")]
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        parts.extend([function.get("name"), function.get("arguments")])
    return "\n".join(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) for v in parts if v)


def traces(root, name):
    import pyarrow.parquet as pq

    directory, suffix = ("funes-memory", "") if name == "funes-memory" else (name[:-3], name[-3:])
    sessions = read_lines(checked(root, f"{directory}/sessions{suffix}.jsonl"))
    questions = read_lines(checked(root, f"{directory}/questions{suffix}.jsonl"))
    files = defaultdict(set)
    for s in sessions:
        if s["repo"] == "huggingface/recall-eval":
            files[s["path"]].add(s["session_id"])
        elif s["repo"] == "woxQAQ/pi-web" and s["revision"] == "a7d4d8638ce0270809e4e2420afd1f59ec1a9204":
            files["swe-chat/pi-web.parquet"].add(s["session_id"])
        else:
            raise ValueError("unknown session archive")
    texts, roles, groups, ids, seen = [], [], [], {}, set()
    for path, listed in files.items():
        table = pq.read_table(checked(root, path), columns=["session_id", "messages"],
                              filters=[("session_id", "in", sorted(listed))])
        for batch in table.to_batches(max_chunksize=16):
            for row in batch.to_pylist():
                sid = row["session_id"]
                if sid in seen:
                    raise ValueError("repeated session")
                seen.add(sid)
                for j, raw in enumerate(row["messages"]):
                    msg = json.loads(raw)
                    ids[sid, j] = len(texts)
                    roles.append(msg["role"])
                    groups.append(len(seen)-1)
                    texts.append(msg["role"] + ": " + message_text(msg))
    if len(seen) != len(sessions):
        raise ValueError("missing session")
    tasks = []
    for q in questions:
        gold = {ids[g["session_id"], g["message"]] for g in q["gold"]}
        task = Question(q["id"], q["kind"], q["question"], gold, {groups[i] for i in gold})
        tasks.append((task, "", []))
    yield texts, roles, groups, tasks


def batches(root, name):
    if name == "coqa":
        return coqa(root)
    if name == "drop":
        return drop(root)
    if name in RECALL:
        return traces(root, name)
    return histories(root, name)


@contextmanager
def journal(texts, groups):
    from teresis.agent_store import AgentStore, Entry

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "test.agent"
        with AgentStore(path) as db:
            block, size = [], 0
            for i, (g, s) in enumerate(zip(groups, texts, strict=True)):
                n = len(s.encode())
                if block and (size + n >= 32 << 20 or len(block) >= 32000):
                    db.write(f"to-{i}", block)
                    block, size = [], 0
                block.append(Entry(f"{g}/{i}", s))
                size += n
            db.write("final", block)
            db.checkpoint()
        with AgentStore(path) as db:
            yield db
