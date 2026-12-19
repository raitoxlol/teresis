from setuptools import setup

from _build_backend import build_mmap


extensions = []
if build_mmap():
    from pybind11.setup_helpers import Pybind11Extension

    extensions.append(Pybind11Extension(
        "teresis._mmap_native",
        ["native/engine.cpp", "native/python.cpp"],
        depends=["native/engine.h", "native/kernels.h"],
        cxx_std=20,
    ))

setup(ext_modules=extensions)
