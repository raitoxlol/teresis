from setuptools import setup

from _build_backend import build_mmap


extensions = []
if build_mmap():
    from pybind11.setup_helpers import Pybind11Extension

    extensions.append(Pybind11Extension(
        "teresis._mmap_native",
        ["native/engine.cpp", "native/python.cpp", "native/agent/store.cpp", "native/agent/python.cpp"],
        depends=[
            "native/engine.h", "native/kernels.h", "native/experimental/snapshots.h",
            "native/agent/store.h", "native/agent/ranking.h", "native/agent/journal.h",
            "native/agent/checkpoint.h", "native/agent/work.h", "native/agent/passages.h",
            "native/agent/calendar.h", "native/agent/timeline.h",
            "native/agent/conversation.h", "native/agent/reader.h", "native/agent/dates.h",
        ],
        cxx_std=20,
    ))

setup(ext_modules=extensions)
