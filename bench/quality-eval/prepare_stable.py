"""Serial, fresh-database-only reproducibility preparation; never scores.

Keeps the historical runner and its evidence intact. This process temporarily
patches the shared uuid module during each insert, so do not import or run it
inside a process doing unrelated or concurrent work.
"""
import argparse
import sys
from pathlib import Path

import stable_adapter

sys.modules['omnimemeval_teresis'] = stable_adapter
from evaluate import prepare_all

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    prepare_all(args.output)
