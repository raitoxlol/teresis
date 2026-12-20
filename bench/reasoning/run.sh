#!/usr/bin/env bash
# Run from the repository root with the native wheel installed. Inputs stay local.
set -euo pipefail
data=${1:?pass the directory prepared by python -m bench.reasoning.fetch}
out=${2:?pass a fresh output directory}
mkdir -p "$out/answers" "$out/retrieval" "$out/controls"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export PYTHONPATH="$work:$PWD"
export PYTHONWARNINGS=error::ResourceWarning
flags=(-std=c++20 -O3 -fPIC)
link=(-shared)
if [[ $(uname -s) == Darwin ]]; then link+=(-undefined dynamic_lookup); fi
c++ "${flags[@]}" -c native/engine.cpp -o "$work/engine.o"
for module in _coverage_focus _readers; do
    source=bench/coverage_focus.cpp
    if [[ $module == _readers ]]; then source=bench/reasoning/readers.cpp; fi
    c++ "${flags[@]}" "${link[@]}" $(python -m pybind11 --includes) "$source" "$work/engine.o" -o "$work/$module.so"
done
python -m unittest bench.reasoning.test_readers
for name in lme lme-m funes-memory sharegpt-en sharegpt-zh swe-chat-pt swe-chat-zh coqa drop; do
    echo "Evaluating $name"
    options=()
    if [[ $name != drop && $name != coqa ]]; then
        file="$out/retrieval/$name.jsonl.gz"
        python -m bench.reasoning.retrieval "$name" "$data" | gzip -n >"$file"
        python -m bench.reasoning.retrieval report "$file"
        options+=(--retrieval "$file")
    fi
    file="$out/answers/$name.jsonl.gz"
    python -m bench.reasoning.answers "$name" "$data" "${options[@]}" | gzip -n >"$file"
    python -m bench.reasoning.answers report "$file"
    if [[ $name == lme || $name == lme-m ]]; then
        file="$out/controls/$name.jsonl.gz"
        python -m bench.reasoning.controls "$name" "$data" "$out" | gzip -n >"$file"
        python -m bench.reasoning.answers report "$file"
    fi
done
python -m bench.reasoning.projects "$data/repos" | gzip -n >"$out/projects.jsonl.gz"
python -m bench.reasoning.projects "$data/repos" --corrections | gzip -n >"$out/corrections.jsonl.gz"
python -m bench.reasoning.live "$data/repos" --intervals | gzip -n >"$out/intervals.jsonl.gz"
python -m bench.reasoning.live "$data/repos" | gzip -n >"$out/live.jsonl.gz"
