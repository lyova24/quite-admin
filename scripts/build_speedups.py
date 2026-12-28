"""Opt-in Hatch wheel hook for the CPython 3.11 stable ABI."""

import sys
import sysconfig
from pathlib import Path
from tempfile import TemporaryDirectory

from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from setuptools import Distribution, Extension


class SpeedupsHook(BuildHookInterface):
    def initialize(self, version, build_data):
        if sys.implementation.name != "cpython" or sysconfig.get_config_var("Py_GIL_DISABLED"):
            raise RuntimeError("Building the abi3 extension requires CPython with the GIL.")
        if version != "standard":
            raise RuntimeError("Build a regular wheel to include the C encoder.")

        # Keep compiled files outside src so a later pure build cannot pick them up.
        self.work = TemporaryDirectory()
        extension = Extension(
            "quite_admin._speedups", ["native/xlsx.c", "native/csv.c"], py_limited_api=True
        )
        dist = Distribution({"ext_modules": [extension]})
        build = dist.get_command_obj("build")
        build.build_base = self.work.name
        dist.run_command("build_ext")
        output = Path(dist.get_command_obj("build_ext").get_ext_fullpath(extension.name))

        wheel = dist.get_command_obj("bdist_wheel")
        wheel.py_limited_api = "cp311"
        wheel.ensure_finalized()
        build_data["tag"] = "-".join(wheel.get_tag())
        build_data["pure_python"] = False
        build_data["force_include"][str(output)] = f"quite_admin/{output.name}"

    def finalize(self, version, build_data, artifact_path):
        self.work.cleanup()
