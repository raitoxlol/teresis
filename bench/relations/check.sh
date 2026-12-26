#!/bin/sh
# Run from the repository root with the installed native wheel and pybind11.
# Synthetic examples and saved traces only. No external data or fitting.
set -eu
out=${1:?pass an output directory outside the source tree}
bash bench/relations/build.sh "$out"
bash bench/cases/build.sh "$out"
bash bench/transfer/build.sh "$out"
export PYTHONPATH="$out:$PWD"
python -W error::ResourceWarning -m unittest bench.reasoning.test_readers bench.transfer.test_report \
    tests.test_evidence_bench tests.test_examples_bench
python -W error::ResourceWarning -m bench.relations.report >"$out/statements.txt"
python -W error::ResourceWarning -m bench.cases.report >"$out/examples.txt"
python -W error::ResourceWarning -m bench.transfer.report >"$out/transfer.txt"
results=bench/results/relations
python -W error::ResourceWarning -m bench.relations.audit_packages --replay "$results/packed" >"$out/packages.txt"
python -W error::ResourceWarning -m bench.relations.paired --report "$results/packed/paired.json" >"$out/layout.txt"
python -W error::ResourceWarning -m bench.relations.paired --report "$results/paired.json" >"$out/validation.txt"
