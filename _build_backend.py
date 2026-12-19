import os
import platform
import sys

from setuptools.build_meta import (
    build_editable,
    build_sdist,
    build_wheel,
    get_requires_for_build_editable as _editable_requirements,
    get_requires_for_build_sdist as _sdist_requirements,
    get_requires_for_build_wheel as _wheel_requirements,
    prepare_metadata_for_build_editable,
    prepare_metadata_for_build_wheel,
)


def build_mmap():
    if os.environ.get("TERESIS_BUILD_MMAP") != "1":
        return False
    supported = sys.platform == "linux" or (sys.platform == "darwin" and platform.machine() == "arm64")
    if not supported or sys.implementation.name != "cpython":
        raise RuntimeError("the native mmap engine requires CPython on Linux or macOS arm64")
    return True


def get_requires_for_build_wheel(config_settings=None):
    return ["pybind11>=3.0.1"] if build_mmap() else _wheel_requirements(config_settings)


def get_requires_for_build_editable(config_settings=None):
    return ["pybind11>=3.0.1"] if build_mmap() else _editable_requirements(config_settings)


def get_requires_for_build_sdist(config_settings=None):
    return ["pybind11>=3.0.1"] if build_mmap() else _sdist_requirements(config_settings)
