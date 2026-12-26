#!/bin/sh
# Build the four prior readers first with bench/relations/build.sh.
set -eu
out=${1:?pass the directory with the prior reader build}
compiler=${CXX:-c++}
flags="-std=c++20 -fPIC -O3 -Wall -Wextra -Werror"
link="-shared"
if [ "$(uname -s)" = Darwin ]; then link="-bundle -undefined dynamic_lookup"; fi
"$compiler" $flags -c bench/cases/reader.cpp -o "$out/cases.o"
"$compiler" $flags -pthread bench/cases/test_native.cpp "$out/engine.o" "$out/cases.o" -o "$out/check_cases"
"$out/check_cases"
"$compiler" $flags $link $(python -m pybind11 --includes) bench/cases/python.cpp \
    "$out/engine.o" "$out/cases.o" -o "$out/_cases.so"
