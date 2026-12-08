"""Test target ISA flags independently of dependency builds."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "sdk/toolchains/cpu-baseline.cmake"
FLAG = "/clang:-march=x86-64-v3"


def test_cross_v3_consistency():
    pin = json.loads((ROOT / "sdk/windows-toolchain.json").read_text(encoding="utf-8"))
    assert pin["cpu_baseline"] == "x86-64-v3"
    triplet = (ROOT / "sdk/triplets/ovdb-x64-windows-clang.cmake").read_text(encoding="utf-8")
    assert triplet.count(FLAG) == 2
    assert FLAG in (ROOT / "sdk/toolchains/windows-clang.cmake").read_text(encoding="utf-8")
    probe = (ROOT / "sdk/toolchain-probe/CMakeLists.txt").read_text(encoding="utf-8")
    for feature in ("__AVX2__", "__FMA__", "__F16C__", "__BMI2__", "__SSE4_1__"):
        assert probe.count(feature) == 2


@pytest.mark.parametrize("arch,apple,frontend,compiler,expected", [
    ("x86_64", False, "GNU", "GNU", "-march=x86-64-v3"),
    ("AMD64", False, "MSVC", "Clang", FLAG),
    ("AMD64", False, "MSVC", "MSVC", "/arch:AVX2"),
    ("arm64", True, "GNU", "AppleClang", ""),
    ("aarch64", False, "GNU", "Clang", ""),
    ("x86_64", True, "GNU", "AppleClang", "-march=x86-64-v3"),
])
def test_target_policy(tmp_path, arch, apple, frontend, compiler, expected):
    cmake = shutil.which("cmake")
    if not cmake:
        pytest.skip("CMake unavailable")
    # Configure only, with synthetic target/compiler attributes. No attempt
    # to execute target instructions on a different host architecture.
    (tmp_path / "CMakeLists.txt").write_text(
        'cmake_minimum_required(VERSION 3.24)\nproject(Policy NONE)\n'
        f'set(CMAKE_SYSTEM_PROCESSOR "{arch}")\n'
        f'set(APPLE {"TRUE" if apple else "FALSE"})\n'
        f'set(CMAKE_OSX_ARCHITECTURES "{arch}" )\n'
        'set(CMAKE_CXX_COMPILER_LOADED TRUE)\n'
        f'set(CMAKE_CXX_COMPILER_ID "{compiler}")\n'
        f'set(CMAKE_CXX_COMPILER_FRONTEND_VARIANT "{frontend}")\n'
        f'include("{POLICY.as_posix()}")\novdb_apply_cpu_baseline()\n'
        'get_directory_property(flags COMPILE_OPTIONS)\n'
        'file(WRITE "${CMAKE_BINARY_DIR}/flags.txt" "${flags}")\n',
        encoding="utf-8")
    command = [cmake, "-S", str(tmp_path), "-B", str(tmp_path / "build")]
    if shutil.which("ninja"):
        command += ["-G", "Ninja"]
    subprocess.run(command, check=True, capture_output=True, text=True)
    actual = (tmp_path / "build/flags.txt").read_text(encoding="utf-8")
    assert actual == (f"$<$<COMPILE_LANGUAGE:CXX>:{expected}>" if expected else "")
