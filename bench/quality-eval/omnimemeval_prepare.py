"""Build LoCoMo contexts from local memory. Upstream prompt code is parsed as data."""

import argparse
import ast
import hashlib
import json
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from omnimemeval_teresis import TeresisClient

PROMPT_SHA256 = "0e0eadc6a476a89f8d5f8b60e37a0139585b998e228152e66a95109bedb71bbe"
LOCOMO_SHA256 = "79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4"
NAMES = {"LOCOMO_ANSWER_PROMPT", "DUAL_SPEAKER_TEMPLATE", "JUDGE_SYSTEM_PROMPT", "JUDGE_PROMPT"}


def read_pinned(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"pinned file hash mismatch: {path}")
    return data


def load_prompts(path):
    prompts = {}
    for node in ast.parse(read_pinned(path, PROMPT_SHA256)).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in NAMES:
                prompts[name] = ast.literal_eval(node.value)
    if prompts.keys() != NAMES:
        raise ValueError("missing OmniMemEval prompts")
    return prompts


def prepare(sample, prompts, question_count, top_k, selected=None):
    conversation = sample["conversation"]
    speakers = [conversation["speaker_a"], conversation["speaker_b"]]
    sessions = sorted(
        (key for key in conversation if re.fullmatch(r"session_\d+", key)),
        key=lambda key: int(key.split("_")[1]),
    )
    with tempfile.TemporaryDirectory() as tmp:
        client = TeresisClient(Path(tmp) / "memory.db")
        try:
            for key in sessions:
                raw_time = conversation[f"{key}_date_time"]
                chat_time = datetime.strptime(raw_time, "%I:%M %p on %d %B, %Y")
                chat_time = chat_time.replace(tzinfo=timezone.utc).isoformat()
                for speaker in speakers:
                    messages = [
                        {"role": "user" if turn["speaker"] == speaker else "assistant",
                         "chat_time": chat_time, "name": turn["speaker"], "content": f"{turn['speaker']}: {turn['text']}"}
                        for turn in conversation[key] if turn["speaker"] in speakers
                    ]
                    client.add(messages, user_id=speaker)

            rows = []
            for index, qa in enumerate(sample["qa"]):
                if qa["category"] not in (1, 2, 3, 4) or (selected is not None and index not in selected):
                    continue
                question = qa["question"]
                memories_a, memories_b = [client.search(question, speaker, top_k) for speaker in speakers]
                first, second = "\n".join(memories_a), "\n".join(memories_b)
                if first and first == second:
                    context = f"Shared memories from conversation between {speakers[0]} and {speakers[1]}:\n\n{first}"
                else:
                    context = prompts["DUAL_SPEAKER_TEMPLATE"].format(
                        speaker_1=speakers[0], speaker_1_memories=first,
                        speaker_2=speakers[1], speaker_2_memories=second,
                    )
                rows.append({
                    "sample_id": sample["sample_id"], "qa_index": index,
                    "category": qa["category"], "question": question, "gold_answer": qa["answer"],
                    "retrieved": dict(zip(speakers, (memories_a, memories_b))),
                    "answer_messages": [{"role": "user", "content": prompts["LOCOMO_ANSWER_PROMPT"].format(
                        context=context, question=question,
                    )}],
                })
                if len(rows) == question_count:
                    return rows
            return rows
        finally:
            client.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--prompts", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--questions", type=int, default=3)
    parser.add_argument("--top-k", type=int, default=20)
    args = parser.parse_args()
    if args.questions < 1 or args.top_k < 1:
        parser.error("questions and top-k must be positive")
    data = json.loads(read_pinned(args.data, LOCOMO_SHA256))
    prompts = load_prompts(args.prompts)
    rows = prepare(data[0], prompts, args.questions, args.top_k)
    with args.out.open("x") as outfile:
        json.dump({
            "protocol": "OmniMemEval-derived LoCoMo smoke, Teresis lexical dual-speaker",
            "top_k": args.top_k, "dataset_sha256": LOCOMO_SHA256, "prompt_sha256": PROMPT_SHA256,
            "judge_system_prompt": prompts["JUDGE_SYSTEM_PROMPT"],
            "judge_prompt": prompts["JUDGE_PROMPT"],
            "rows": rows,
        }, outfile, indent=2)
    print(f"Prepared {len(rows)} questions from {data[0]['sample_id']} using {args.top_k} hits per speaker.")


if __name__ == "__main__":
    main()
