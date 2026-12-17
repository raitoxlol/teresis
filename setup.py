import os
import sys

from setuptools import setup


extensions = []
if os.environ.get("TERESIS_BUILD_MMAP") == "1":
    if sys.platform != "linux":
        raise RuntimeError("the experimental mmap engine requires Linux")
    from pybind11.setup_helpers import Pybind11Extension

    extensions.append(Pybind11Extension(
        "teresis._mmap_native",
        ["native/engine.cpp", "native/python.cpp"],
        depends=["native/engine.h"],
        cxx_std=20,
    ))

setup(ext_modules=extensions)
