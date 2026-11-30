"""LoCoMo answer accuracy (LLM-as-judge "J" score), following mem0's published evaluation.

Protocol (mem0ai/mem0 ``evaluation/`` at ece7ff6b, the harness behind the Mem0 paper numbers):
categories 1-4 (1,540 questions; 5 is adversarial and excluded), top 20 retrieved memories
(mem0 uses 10 per speaker), each rendered ``"{timestamp}: {memory}"``, answered with mem0's
``ANSWER_PROMPT_ZEP`` (single memory list) as one system message at temperature 0, and graded with
mem0's ``ACCURACY_PROMPT`` in JSON mode. Answerer and judge default to gpt-4o-mini, as in the paper.

Teresis ingests raw turns (no LLM extraction); each memory already carries its session date and
speaker, so the timestamp prefix is the session date.

    OPENAI_API_KEY=... python bench/locomo_qa.py --data .data/locomo10.json --system teresis
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

import compare as C  # noqa: E402
import locomo as L  # noqa: E402

ANSWER_PROMPT_ZEP = """
    You are an intelligent memory assistant tasked with retrieving accurate information from conversation memories.

    # CONTEXT:
    You have access to memories from a conversation. These memories contain
    timestamped information that may be relevant to answering the question.

    # INSTRUCTIONS:
    1. Carefully analyze all provided memories
    2. Pay special attention to the timestamps to determine the answer
    3. If the question asks about a specific event or fact, look for direct evidence in the memories
    4. If the memories contain contradictory information, prioritize the most recent memory
    5. If there is a question about time references (like "last year", "two months ago", etc.), 
       calculate the actual date based on the memory timestamp. For example, if a memory from 
       4 May 2022 mentions "went to India last year," then the trip occurred in 2021.
    6. Always convert relative time references to specific dates, months, or years. For example, 
       convert "last year" to "2022" or "two months ago" to "March 2023" based on the memory 
       timestamp. Ignore the reference while answering the question.
    7. Focus only on the content of the memories. Do not confuse character 
       names mentioned in memories with the actual users who created those memories.
    8. The answer should be less than 5-6 words.

    # APPROACH (Think step by step):
    1. First, examine all memories that contain information related to the question
    2. Examine the timestamps and content of these memories carefully
    3. Look for explicit mentions of dates, times, locations, or events that answer the question
    4. If the answer requires calculation (e.g., converting relative time references), show your work
    5. Formulate a precise, concise answer based solely on the evidence in the memories
    6. Double-check that your answer directly addresses the question asked
    7. Ensure your final answer is specific and avoids vague time references

    Memories:

    {memories}

    Question: {question}
    Answer:
    """

ACCURACY_PROMPT = """
Your task is to label an answer to a question as ’CORRECT’ or ’WRONG’. You will be given the following data:
    (1) a question (posed by one user to another user), 
    (2) a ’gold’ (ground truth) answer, 
    (3) a generated answer
which you will score as CORRECT/WRONG.

The point of the question is to ask about something one user should know about the other user based on their prior conversations.
The gold answer will usually be a concise and short answer that includes the referenced topic, for example:
Question: Do you remember what I got the last time I went to Hawaii?
Gold answer: A shell necklace
The generated answer might be much longer, but you should be generous with your grading - as long as it touches on the same topic as the gold answer, it should be counted as CORRECT. 

For time related questions, the gold answer will be a specific date, month, year, etc. The generated answer might be much longer or use relative time references (like "last Tuesday" or "next month"), but you should be generous with your grading - as long as it refers to the same date or time period as the gold answer, it should be counted as CORRECT. Even if the format differs (e.g., "May 7th" vs "7 May"), consider it CORRECT if it's the same date.

Now it's time for the real question:
Question: {question}
Gold answer: {gold_answer}
Generated answer: {generated_answer}

First, provide a short (one sentence) explanation of your reasoning, then finish with CORRECT or WRONG. 
Do NOT include both CORRECT and WRONG in your response, or it will break the evaluation script.

Just return the label CORRECT or WRONG in a json format with the key as "label".
"""

TOP_K = 20
API = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")


def chat(model: str, content: str, *, json_mode: bool = False, retries: int = 6) -> str:
    body = {"model": model, "messages": [{"role": "system" if not json_mode else "user", "content": content}],
            "temperature": 0.0}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(f"{API}/chat/completions", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
                                          "Content-Type": "application/json"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)["choices"][0]["message"]["content"] or ""
        except Exception as exc:
            code = getattr(exc, "code", None)
            if attempt == retries - 1 or code in (400, 401, 403, 404):
                raise
            time.sleep(2 ** attempt)
    return ""


def judge(model: str, question: str, gold: str, generated: str) -> bool:
    raw = chat(model, ACCURACY_PROMPT.format(question=question, gold_answer=gold, generated_answer=generated),
               json_mode=True)
    try:
        return str(json.loads(raw).get("label", "")).strip().upper() == "CORRECT"
    except (ValueError, AttributeError):
        return False


def run(args) -> dict:
    data = json.loads(Path(args.data).read_text())
    if args.convs:
        data = data[: args.convs]
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt = out_dir / f"locomo-qa-{args.system}.jsonl"
    done = {}
    if ckpt.exists():
        for line in ckpt.read_text().splitlines():
            r = json.loads(line)
            done[r["id"]] = r
    lock = threading.Lock()

    for ci, item in enumerate(data):
        units, now_t = L.units_for_conv(item["conversation"])
        body = {sid: text for sid, text, _ in units}
        todo = [(qi, q) for qi, q in enumerate(item["qa"])
                if int(q.get("category", 0)) in L.CAT_NAMES and f"c{ci}_q{qi}" not in done]
        if not todo:
            continue
        with tempfile.TemporaryDirectory() as td:
            adapter = C.make(args.system, Path(td), Path(args.hermes))
            adapter.add_all(units)
            retrieved = {}
            for qi, q in todo:
                t0 = time.perf_counter()
                ids = adapter.search(q["question"], now_t)[:TOP_K]
                retrieved[qi] = (ids, (time.perf_counter() - t0) * 1000.0)
            adapter.close()

        def one(job):
            qi, q = job
            ids, ms = retrieved[qi]
            mems = []
            for sid in ids:
                text = body.get(sid, "")
                if text.startswith("[") and "] " in text:
                    stamp, rest = text[1:].split("] ", 1)
                    mems.append(f"{stamp}: {rest}")
                else:
                    mems.append(text)
            prompt = ANSWER_PROMPT_ZEP.format(memories=json.dumps(mems, indent=4), question=q["question"])
            gen = chat(args.answer_model, prompt)
            gold = str(q.get("answer", ""))
            ok = judge(args.judge_model, q["question"], gold, gen)
            row = {"id": f"c{ci}_q{qi}", "conv": ci, "category": int(q["category"]),
                   "type": L.CAT_NAMES[int(q["category"])], "question": q["question"], "gold": gold,
                   "generated": gen, "correct": ok, "search_ms": round(ms, 2), "retrieved": ids}
            with lock:
                with ckpt.open("a") as f:
                    f.write(json.dumps(row) + "\n")
                done[row["id"]] = row
            return row

        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            list(ex.map(one, todo))
        print(f"[{args.system}] conv {ci + 1}/{len(data)} done ({len(done)} answered)", flush=True)

    rows = list(done.values())
    summary = {
        "benchmark": "locomo-qa (mem0 J protocol)",
        "system": args.system,
        "answer_model": args.answer_model,
        "judge_model": args.judge_model,
        "top_k": TOP_K,
        "n": len(rows),
        "J": round(100 * statistics.mean(r["correct"] for r in rows), 2) if rows else 0.0,
        "by_type": {t: {"J": round(100 * statistics.mean(r["correct"] for r in sub), 2), "n": len(sub)}
                    for t in sorted({r["type"] for r in rows})
                    for sub in [[r for r in rows if r["type"] == t]]},
        "search_p50_ms": round(statistics.median(r["search_ms"] for r in rows), 2) if rows else 0.0,
    }
    (out_dir / f"locomo-qa-{args.system}.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=2), flush=True)
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=".data/locomo10.json")
    ap.add_argument("--system", required=True)
    ap.add_argument("--out", default="bench/results")
    ap.add_argument("--hermes", default=os.path.expanduser("~/.hermes/hermes-agent"))
    ap.add_argument("--answer-model", default="gpt-4o-mini")
    ap.add_argument("--judge-model", default="gpt-4o-mini")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--convs", type=int, default=0, help="only the first N conversations (smoke run)")
    run(ap.parse_args())
