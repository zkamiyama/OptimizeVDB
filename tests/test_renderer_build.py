from pathlib import Path
import pytest
from renderer.build import architecture_args
from scripts.patches import PATCH_ROOT


def test_conda_sse2neon_layout(tmp_path):
    directory = tmp_path / "include/sse2neon"
    directory.mkdir(parents=True)
    (directory / "sse2neon.h").touch()
    args = architecture_args(tmp_path, "darwin", "arm64")
    assert args == ["-DCMAKE_OSX_ARCHITECTURES:STRING=arm64",
                    f"-DSSE2NEON_INCLUDE_DIR:PATH={directory}"]


def test_missing_neon_header_fails_before_configure(tmp_path):
    with pytest.raises(RuntimeError, match="SSE2NEON"):
        architecture_args(tmp_path, "darwin", "aarch64")


def test_x64_and_non_macos(tmp_path):
    assert architecture_args(tmp_path, "darwin", "x86_64") == [
        "-DCMAKE_OSX_ARCHITECTURES:STRING=x86_64"]
    assert architecture_args(tmp_path, "linux", "x86_64") == []
    assert architecture_args(tmp_path, "win32", "AMD64") == []


def added_lines(name):
    text = (PATCH_ROOT / "cycles" / name).read_text(encoding="utf-8")
    return "\n".join(line[1:] for line in text.splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


def test_build_patch_preserves_cpu_tbb_and_usd_abi():
    added = added_lines("0001-build-compatibility.patch")
    assert "ovdb_apply_cpu_baseline()" in added
    assert "if(MSVC)\n  add_compile_definitions(__TBB_NO_IMPLICIT_LINKAGE=1)\nendif()" in added
    assert 'OPTIMIZEVDB_USD_GNU_STL_ABI AND CMAKE_SYSTEM_NAME STREQUAL "Linux"' in added
    assert 'CMAKE_CXX_COMPILER_ID MATCHES "^Clang$"' in added
    assert "ARCH_HAS_GNU_STL_EXTENSIONS=1" in added
    source = (PATCH_ROOT / "cycles/0001-build-compatibility.patch").read_text(encoding="utf-8")
    assert source.index("+ovdb_apply_cpu_baseline()") < source.index(" add_subdirectory(src)")


def test_nanovdb_and_sdk_patch_preserve_features():
    added = added_lines("0001-build-compatibility.patch")
    assert "set(WITH_CYCLES_NANOVDB OFF)" not in added
    assert "set(USD_OVERRIDE_PYTHON ON)" in added
    assert "if(OPTIMIZEVDB_SDK_NO_PYTHON)" in added
    assert "set(TBB_LIBRARIES TBB::tbb)" in added
    assert added.index("else()", added.index("if(OPTIMIZEVDB_SDK_NO_PYTHON)")) < added.index("find_package(Python3 REQUIRED")
    assert "precision" not in added
    assert "set(WITH_PYTHON OFF)" in added_lines("0005-sdk-no-python.patch")


CRT_BUNDLE_BLOCK = '''  # Bundle crt libraries
  set(CMAKE_INSTALL_SYSTEM_RUNTIME_LIBS_SKIP TRUE)
  set(CMAKE_INSTALL_UCRT_LIBRARIES TRUE)
  set(CMAKE_INSTALL_OPENMP_LIBRARIES FALSE)
  include(InstallRequiredSystemLibraries)
  install(FILES ${CMAKE_INSTALL_SYSTEM_RUNTIME_LIBS} DESTINATION ${PLATFORM_LIB_INSTALL_DIR} COMPONENT Libraries)'''


def patched_crt_block():
    added = added_lines("0001-build-compatibility.patch")
    start = added.index("  # Cross builds use OptimizeVDB")
    end = added.index("\n  endif()", start) + len("\n  endif()")
    return added[start:end]


@pytest.mark.parametrize("cross,patched,success", [
    (True, False, False),
    (True, True, True),
    (False, True, True),
])
def test_cycles_crt_guard_configure_and_install(tmp_path, cross, patched, success):
    """Execute the guarded pinned CMake block with a synthetic CRT module."""
    import shutil
    import subprocess

    cmake = shutil.which("cmake")
    if not cmake:
        pytest.skip("CMake unavailable")
    (tmp_path / "InstallRequiredSystemLibraries.cmake").write_text(
        'if(CMAKE_CROSSCOMPILING)\n'
        '  message(FATAL_ERROR "Native Visual Studio lookup on cross host")\n'
        'endif()\n'
        'set(CMAKE_INSTALL_SYSTEM_RUNTIME_LIBS "${CMAKE_CURRENT_LIST_DIR}/fixture-runtime.dll")\n',
        encoding="utf-8")
    (tmp_path / "fixture-runtime.dll").write_text("mock CRT", encoding="utf-8")
    (tmp_path / "ordinary.txt").write_text("ordinary install", encoding="utf-8")
    block = patched_crt_block() if patched else CRT_BUNDLE_BLOCK
    (tmp_path / "CMakeLists.txt").write_text(
        'cmake_minimum_required(VERSION 3.20)\n'
        'project(CrtGuard NONE)\n'
        'list(PREPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}")\n'
        'set(PLATFORM_LIB_INSTALL_DIR ".")\n'
        f'set(CMAKE_CROSSCOMPILING {"TRUE" if cross else "FALSE"})\n'
        + block + '\n'
        'install(FILES "${CMAKE_CURRENT_SOURCE_DIR}/ordinary.txt" DESTINATION .)\n',
        encoding="utf-8")
    build = tmp_path / "build"
    cmd = [cmake, "-S", str(tmp_path), "-B", str(build)]
    if shutil.which("ninja"):
        cmd += ["-G", "Ninja"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert (result.returncode == 0) == success, result.stdout + result.stderr
    if not success:
        assert "Native Visual Studio lookup on cross host" in result.stderr
        return
    dest = tmp_path / "install"
    subprocess.run([cmake, "--install", str(build), "--prefix", str(dest)],
                   check=True, capture_output=True, text=True)
    assert (dest / "ordinary.txt").is_file()
    assert (dest / "fixture-runtime.dll").is_file() == (not cross)
