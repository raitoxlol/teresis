"""Hill-climb check: composite LoCoMo retrieval score for the teresis system.

Runs the bench/locomo.py protocol in-process and prints one number as the last
stdout line: recall_any@10 + recall_all@10 + ndcg@10 (each 0..1, sum 0..3).

    python3 bench/climb_score.py --data <locomo10.json> [--system teresis] [--out <dir>]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))

import locomo  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--system", default="teresis")
    ap.add_argument("--out", default=None)
    ap.add_argument("--hermes", default=str(Path.home() / ".hermes" / "hermes-agent"))
    args = ap.parse_args()
    out_dir = Path(args.out) if args.out else ROOT / ".hill-climb" / "locomo-recall" / "data" / "out"
    summary = locomo.run(Path(args.data), args.system, out_dir, Path(args.hermes))
    score = summary["recall_any@10"] + summary["recall_all@10"] + summary["ndcg@10"]
    print(f"{score:.4f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
