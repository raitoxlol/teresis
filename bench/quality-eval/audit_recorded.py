"""Audit the two closed runs offline. Use SHA256SUMS to verify the input artifacts."""
import gzip
import hashlib
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
EVIDENCE = HERE / "evidence"
ARMS = {
    "before": "e9b4b5b064e1abda9e751f3f22126687f103fab8",
    "after": "af293661fe66febb4c09e82af421d5a1a4b70f96",
}


def key(row):
    return row["sample_id"], row["qa_index"]


def audit():
    selection_bytes = (HERE / "selection.json").read_bytes()
    selected = {key(r) for r in json.loads(selection_bytes)["selection"]}
    exposed = {(s, i) for src in json.loads((EVIDENCE / "exposed-ids.json").read_bytes())
               for s, indices in src["qa_indices"].items() for i in indices}
    if len(selected) != 100 or len(exposed) != 121 or selected & exposed:
        raise ValueError("selection is not disjoint from recorded exposures")

    receipts = {}
    for arm, revision in ARMS.items():
        inputs = gzip.decompress((EVIDENCE / f"{arm}-prepared.json.gz").read_bytes())
        outputs = gzip.decompress((EVIDENCE / f"{arm}-scored.jsonl.gz").read_bytes())
        prepared = json.loads(inputs)
        rows = prepared["rows"]
        scored = [json.loads(line) for line in outputs.splitlines()]
        if (len(rows) != 100 or {key(r) for r in rows} != selected
                or prepared["selection_sha256"] != hashlib.sha256(selection_bytes).hexdigest()):
            raise ValueError(f"{arm}: prepared selection mismatch")
        correct = 0
        for row, record in zip(rows, scored, strict=True):
            if key(record) != key(row) or record["status"] != "scored":
                raise ValueError(f"{arm}: scored IDs or status mismatch")
            answer = record["answer"]
            text = answer["response"]["choices"][0]["message"]["content"]
            judge = record["judge"]
            messages = [{"role": "system", "content": prepared["judge_system_prompt"]},
                        {"role": "user", "content": prepared["judge_prompt"].format(
                            question=row["question"], golden_answer=row["gold_answer"], response=text)}]
            for call, model, prompt in ((answer, "gpt-4.1-mini-2025-04-14", row["answer_messages"]),
                                        (judge, "gpt-4o-mini-2024-07-18", messages)):
                if call["request"] != {"model": model, "temperature": 0, "messages": prompt} or call["response"]["model"] != model:
                    raise ValueError(f"{arm}: request or model mismatch at {key(row)}")
            label = json.loads(judge["response"]["choices"][0]["message"]["content"])["label"].upper()
            if label != record["label"] or label not in ("CORRECT", "WRONG"):
                raise ValueError(f"{arm}: judge label mismatch at {key(row)}")
            correct += label == "CORRECT"
        receipts[arm] = {"reported_retrieval_revision": revision,
                         "prepared_sha256": hashlib.sha256(inputs).hexdigest(),
                         "scored_sha256": hashlib.sha256(outputs).hexdigest(), "correct": correct}
    return receipts


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2))
