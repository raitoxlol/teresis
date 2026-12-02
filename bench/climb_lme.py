"""Hill-climb holdout: composite LongMemEval_s retrieval score for teresis.

Replicates bench/compare.py's protocol for the teresis system only and prints
one number as the last stdout line: recall_any@10 + recall_all@10 + ndcg@10
(session-level, each 0..1, sum 0..3).

    python3 bench/climb_lme.py --data <longmemeval_s.json> [--limit 100] [--out <dir>]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

import compare as C  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--out", default=None)
    ap.add_argument("--hermes", default=str(Path.home() / ".hermes" / "hermes-agent"))
    args = ap.parse_args()

    data = json.loads(Path(args.data).read_text())
    qs = C.select(data, args.limit)
    out_dir = Path(args.out) if args.out else ROOT / ".hill-climb" / "locomo-recall" / "data" / "lme-out"
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for i, q in enumerate(qs):
        tmp = Path(tempfile.mkdtemp(prefix="lme-climb"))
        try:
            sysm = C.make("teresis", tmp, Path(args.hermes))
            sysm.add_all(C.units_for(q))
            ranked = C.session_ranking(sysm.search(q["question"], C.parse_date(q["question_date"])))
            sysm.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        rows.append({"id": q["question_id"], **C.score(ranked, set(q["answer_session_ids"]))})
        if (i + 1) % 25 == 0:
            print(f"[{i + 1}/{len(qs)}]", flush=True)

    score = sum(
        sum(r[m] for r in rows) / len(rows)
        for m in ("recall_any@10", "recall_all@10", "ndcg@10")
    )
    summary = {
        "n": len(rows),
        "recall_any@10": round(sum(r["recall_any@10"] for r in rows) / len(rows), 4),
        "recall_all@10": round(sum(r["recall_all@10"] for r in rows) / len(rows), 4),
        "ndcg@10": round(sum(r["ndcg@10"] for r in rows) / len(rows), 4),
    }
    (out_dir / "lme-teresis.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
    print(json.dumps(summary, indent=1), flush=True)
    print(f"{score:.4f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
