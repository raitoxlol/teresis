import os

from setuptools import setup

from _build_backend import build_mmap


extensions = []
if build_mmap():
    from pybind11.setup_helpers import ParallelCompile, Pybind11Extension

    # Only opt in on dedicated CI runners. Leave local builds unchanged.
    if os.environ.get("TERESIS_PARALLEL_BUILD") == "1":
        ParallelCompile(default=3).install()

    extensions.append(Pybind11Extension(
        "teresis._mmap_native",
        ["native/engine.cpp", "native/python.cpp", "native/agent/store.cpp", "native/agent/model.cpp",
         "native/agent/python.cpp"],
        depends=[
            "native/engine.h", "native/kernels.h", "native/trigrams.h", "native/experimental/snapshots.h",
            "native/agent/store.h", "native/agent/ranking.h", "native/agent/journal.h",
            "native/agent/checkpoint.h", "native/agent/work.h", "native/agent/image.h",
            "native/agent/index.h", "native/agent/model.h", "native/agent/unicode.h",
            "native/agent/passages.h",
            "native/agent/calendar.h", "native/agent/timeline.h",
            "native/agent/conversation.h", "native/agent/relations.h",
        ],
        cxx_std=20,
    ))

setup(ext_modules=extensions)
