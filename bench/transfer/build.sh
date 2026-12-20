#!/bin/sh
set -eu
out=${1:?pass a directory with the prior reader build}
compiler=${CXX:-c++}
link="-shared"
if [ "$(uname -s)" = Darwin ]; then link="-bundle -undefined dynamic_lookup"; fi
"$compiler" -std=c++20 -O3 -fPIC -Wall -Wextra -Werror $link $(python -m pybind11 --includes) \
    bench/transfer/python.cpp "$out/engine.o" -o "$out/_transfer.so"
"$compiler" -std=c++20 -O3 -pthread -Wall -Wextra -Werror bench/transfer/test_native.cpp \
    "$out/engine.o" -o "$out/check_transfer"
"$out/check_transfer"
"$compiler" -std=c++20 -O3 -fPIC -Wall -Wextra -Werror $link $(python -m pybind11 --includes) \
    bench/transfer/eligible.cpp "$out/engine.o" -o "$out/_eligible.so"
