from pathlib import Path
import pytest
from renderer.build import architecture_args, configure_upstream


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


def test_msvc_explicit_tbb_linkage():
    source = "include(dependency_targets)\nadd_subdirectory(src)\nadd_subdirectory(third_party)\n"
    result = configure_upstream(source)
    assert "if(MSVC)\n  add_compile_definitions(__TBB_NO_IMPLICIT_LINKAGE=1)\nendif()" in result
    assert result.index("__TBB_NO_IMPLICIT_LINKAGE") < result.index("add_subdirectory(src)")
    assert result.count("add_subdirectory(src)") == 1


def test_upstream_patch_rejects_changed_layout():
    with pytest.raises(RuntimeError, match="layout changed"):
        configure_upstream("add_subdirectory(other)")


def test_nanovdb_patch_preserves_precision():
    from renderer.hydra_patches import enable_nanovdb
    before='  message(STATUS "NanoVDB is not part of the USD package, disabling WITH_CYCLES_NANOVDB")\n  set(WITH_CYCLES_NANOVDB OFF)\n  unset(_pxr_library_dir)'
    after=enable_nanovdb(before)
    assert "set(WITH_CYCLES_NANOVDB OFF)" not in after
    assert "USD_OVERRIDE_PYTHON ON" in after
    assert "precision" not in after
    with pytest.raises(RuntimeError,match="Pinned upstream changed"):
        enable_nanovdb("changed upstream")


def test_sdk_patch_uses_imported_tbb_and_keeps_python_optional():
    from renderer.hydra_patches import enable_nanovdb
    before='  message(STATUS "NanoVDB is not part of the USD package, disabling WITH_CYCLES_NANOVDB")\\n  set(WITH_CYCLES_NANOVDB OFF)\\n  unset(_pxr_library_dir)'
    before=before.replace("\\n", "\n")
    after=enable_nanovdb(before)
    assert "if(OPTIMIZEVDB_SDK_NO_PYTHON)" in after
    assert "set(TBB_LIBRARIES TBB::tbb)" in after
    assert after.index("else()") < after.index("find_package(Python3 REQUIRED")


def test_clang_consumer_uses_gcc_openusd_public_layout():
    source = configure_upstream("add_subdirectory(src)\n")
    assert 'OPTIMIZEVDB_USD_GNU_STL_ABI AND CMAKE_SYSTEM_NAME STREQUAL "Linux"' in source
    assert 'CMAKE_CXX_COMPILER_ID MATCHES "^Clang$"' in source
    assert source.index("ARCH_HAS_GNU_STL_EXTENSIONS=1") < source.index("add_subdirectory(src)")


def test_cpu_baseline_applies_before_cycles_targets():
    source = configure_upstream("add_subdirectory(src)\nadd_subdirectory(third_party)\n")
    assert source.index("ovdb_apply_cpu_baseline()") < source.index("add_subdirectory(src)")
