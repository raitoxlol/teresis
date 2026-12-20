#!/usr/bin/env bash
# From the repo root, in a Python environment with the current native wheel.
# Set CONTROL to a site-packages directory with a 2f8de1d native wheel.
set -euo pipefail
: "${CONTROL:?set CONTROL to the baseline wheel site-packages}"
work=${1:?pass a new data directory}
mkdir -p "$work"
work=$(cd "$work" && pwd)
suite=bench/continuation
export RAYON_NUM_THREADS=2
export PYTHONPATH="$work"
c++ -std=c++20 -O3 -Wall -Wextra -Werror -shared -fPIC -Inative \
    $(python -m pybind11 --includes) "$suite/prototypes.cpp" -o "$work/_prototype.so"
model=https://huggingface.co/Xenova/all-MiniLM-L6-v2/resolve/751bff37182d3f1213fa05d7196b954e230abad9
curl -fLsS "$model/onnx/model_quantized.onnx" -o "$work/encoder.onnx"
curl -fLsS "$model/tokenizer.json" -o "$work/tokenizer.json"
curl -fLsS https://raw.githubusercontent.com/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/data/locomo10.json -o "$work/locomo10.json"
curl -fLsS 'https://huggingface.co/datasets/ai-hyz/MemoryAgentBench/resolve/7ea066982b140a19337e17e60d45d4076e042faf/data/Accurate_Retrieval-00000-of-00001.parquet?download=true' -o "$work/mab.parquet"
curl -fLsS https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/scifact.zip -o "$work/scifact.zip"
(cd "$work" && sha256sum -c -) < "$suite/data.sha256"

for block in heads earlier external; do
    while read -r repo rev; do
        if [[ $repo == raitoxlol/teresis ]]; then
            git cat-file -e "$rev^{commit}"
            continue
        fi
        target="$work/repos/$repo"
        git init --bare -q "$target"
        git -C "$target" fetch --quiet --filter=blob:none --depth=400 "https://github.com/$repo.git" "$rev"
        test "$(git -C "$target" rev-list --first-parent --count "$rev")" -ge 301
    done < "$suite/$block.txt"
    dir="$work/$block"
    mkdir -p "$dir"
    cp "$work/"{encoder.onnx,tokenizer.json} "$dir/"
    if [[ $block == heads ]]; then
        cp "$work/"{locomo10.json,mab.parquet,scifact.zip} "$dir/"
    fi
    python "$suite/prepare.py" "$dir" "$work/repos" "$block.txt"
    if [[ $block == heads ]]; then
        PYTHONPATH="$work:$CONTROL" python "$suite/evaluate.py" "$dir" content > "$work/content.jsonl"
    fi
    for mode in actions audit; do
        PYTHONPATH="$work:$CONTROL" python "$suite/evaluate.py" "$dir" "$mode" "$block.txt" > "$dir/$mode"
    done
    python "$suite/replay.py" "$dir" "$block.txt" > "$dir/work"
    python "$suite/combine.py" "$dir/"{actions,audit,work} > "$work/$block.jsonl"
done
for data in "$work/"*.jsonl; do
    python "$suite/report.py" "$data" > "$data.report.json"
done
