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
