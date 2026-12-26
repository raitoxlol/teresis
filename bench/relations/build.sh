#!/bin/sh
# Run at the repository root with a native Teresis installation and pybind11.
set -eu
out=${1:?pass an output directory outside the source tree}
mkdir -p "$out"
compiler=${CXX:-c++}
flags="-std=c++20 -fPIC -O3 -Wall -Wextra -Werror"
link="-shared"
if [ "$(uname -s)" = Darwin ]; then link="-bundle -undefined dynamic_lookup"; fi
"$compiler" $flags -c native/engine.cpp -o "$out/engine.o"
"$compiler" $flags -c bench/relations/read.cpp -o "$out/reader.o"
"$compiler" $flags $link $(python -m pybind11 --includes) bench/reasoning/readers.cpp \
    "$out/engine.o" -o "$out/_readers.so"
"$compiler" $flags $link $(python -m pybind11 --includes) bench/relations/python.cpp \
    "$out/engine.o" "$out/reader.o" -o "$out/_relations.so"
"$compiler" $flags -pthread bench/relations/test_native.cpp "$out/engine.o" "$out/reader.o" -o "$out/check"
"$out/check"
PYTHONPATH="$out:$PWD" python -W error::ResourceWarning -m unittest bench.relations.test_reader
