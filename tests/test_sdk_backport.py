import subprocess

from scripts import build_sdk


def test_openusd_tbb_backport_precedes_compile():
    # Guard the specific upstream backport, including the installed header.
    patch = build_sdk.SPEC / "patches/openusd-26.05-tbb-version.patch"
    text = patch.read_text(encoding="utf-8")
    assert "+        workTBB/tbb_version.h" in text
    assert '+#include "pxr/base/work/workTBB/tbb_version.h"' in text
    assert "+#include <tbb/version.h>" in text
    assert '+#error "TBB version macro TBB_INTERFACE_VERSION_MAJOR not found"' in text


def test_configure_builds_affected_target_before_full_build(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(build_sdk, "run", lambda *args, **kwargs: calls.append(args))
    build_sdk.configure(tmp_path, tmp_path / "src", "usd-build", 2, [],
                        first_targets=("usdVol",))
    assert calls[1][-2:] == ("--target", "usdVol")
    assert calls[2] == ("cmake", "--build", tmp_path / "usd-build", "--parallel", "2")
    assert calls[3] == ("cmake", "--install", tmp_path / "usd-build")


def test_openusd_checkout_and_backport_are_repeatable_with_crlf(monkeypatch, tmp_path):
    # Isolate the simulated Windows Git config from the developer's own config.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    source = tmp_path / "upstream"
    source.mkdir()

    def git(*args, cwd=source):
        return subprocess.check_output(["git", *map(str, args)], cwd=cwd)

    git("config", "--global", "core.autocrlf", "true")
    git("init")
    git("config", "--local", "core.autocrlf", "false")
    git("config", "--local", "user.name", "SDK test")
    git("config", "--local", "user.email", "sdk-test@example.invalid")
    git("config", "--local", "commit.gpgsign", "false")
    original = b"before\nold\nafter\n"
    changed = b"before\nnew\nafter\n"
    (source / "example.txt").write_bytes(original)
    git("add", "example.txt")
    git("commit", "-m", "fixture")
    pin = git("rev-parse", "HEAD").decode().strip()
    (source / "example.txt").write_bytes(changed)
    (source / "added.h").write_bytes(b"header\n")
    git("add", "example.txt", "added.h")
    patch = tmp_path / "backport.patch"
    patch.write_bytes(git("diff", "--cached", "--binary").replace(b"\n", b"\r\n"))
    assert b"\r\n" in patch.read_bytes()
    monkeypatch.setitem(build_sdk.PINS, "openusd", {"url": str(source), "sha": pin})
    root = tmp_path / "sdk"
    for _ in range(2):
        usd = build_sdk.checkout(root, "openusd")
        assert git("config", "--get", "core.autocrlf", cwd=usd).strip() == b"false"
        assert git("config", "--get", "core.eol", cwd=usd).strip() == b"lf"
        assert (usd / "example.txt").read_bytes() == original
        assert not (usd / "added.h").exists()
        assert not git("status", "--porcelain", cwd=usd)
        build_sdk.apply_openusd_backport(usd, patch)
        assert (usd / "example.txt").read_bytes() == changed
        assert (usd / "added.h").read_bytes() == b"header\n"
        assert set(git("diff", "--cached", "--name-only", cwd=usd).splitlines()) == {b"example.txt", b"added.h"}


def test_cross_port_patch_rejects_changed_context():
    import pytest
    assert build_sdk.replace_once("a old b", "old", "new") == "a new b"
    for text in ("no match", "old old"):
        with pytest.raises(RuntimeError, match="patch context changed"):
            build_sdk.replace_once(text, "old", "new")


def test_cross_port_overlay_specs_pin_versions():
    import json
    for name, tree in build_sdk.CROSS_PORT_TREES.items():
        path = build_sdk.SPEC / "patches" / f"cross-{name}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        assert record["tree"] == tree
        assert record["edits"]
        for edit in record["edits"]:
            assert edit["old"] != edit["new"]


def test_dependency_diagnostics():
    line = "error: building libpng:ovdb-x64-windows-clang failed with: BUILD_FAILED"
    assert build_sdk.PORT_FAILURE.search(line).groups() == (
        "libpng", "ovdb-x64-windows-clang", "BUILD_FAILED")
    output = "\n".join(["unrelated"] * 50 + ["compile foo.c", "fatal error: bad path",
                                               "context line", "ninja: build stopped"])
    excerpt = build_sdk.diagnostic_excerpt(output)
    assert "compile foo.c" in excerpt and "fatal error: bad path" in excerpt
    assert len(excerpt.splitlines()) < 12


def test_openimageio_cross_runtime_discovery_guard(tmp_path):
    """Exercise the actual overlay guard with CMake on both cross and native paths."""
    import json
    import shutil
    import subprocess
    import pytest

    cmake = shutil.which("cmake")
    if not cmake:
        pytest.skip("CMake unavailable")
    spec = json.loads((build_sdk.SPEC / "patches/cross-openimageio.json").read_text(encoding="utf-8"))
    text = spec["edits"][0]["new"]
    # Extract the literal source edit applied by the vcpkg port.
    import re
    match = re.search(r"\[=\[(.*?)\]=\]\s*\[=\[(.*?)\]=\]", text, flags=re.S)
    assert match is not None
    before, after = match.groups()
    assert before.strip() == "include (InstallRequiredSystemLibraries)"
    (tmp_path / "InstallRequiredSystemLibraries.cmake").write_text(
        'message(STATUS "native CRT lookup invoked")\n', encoding="utf-8")
    script = tmp_path / "probe.cmake"
    script.write_text(
        'list(PREPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_LIST_DIR}")\n'
        + after + '\nmessage(STATUS "ordinary packaging continues")\n',
        encoding="utf-8")
    for cross in ("TRUE", "FALSE"):
        result = subprocess.run(
            [cmake, f"-DCMAKE_CROSSCOMPILING={cross}", "-P", str(script)],
            check=True, capture_output=True, text=True)
        assert "ordinary packaging continues" in result.stdout
        assert ("native CRT lookup invoked" in result.stdout) == (cross == "FALSE")


def test_openusd_clang_cl_warning_patch(tmp_path):
    """Apply the real checked-in patch, then exercise the real CMake regression."""
    import shutil
    import pytest

    cmake = shutil.which("cmake")
    if not cmake:
        pytest.skip("CMake unavailable")
    helper = tmp_path / "cmake/defaults/CXXHelpers.cmake"
    helper.parent.mkdir(parents=True)
    # Exact pinned upstream function, with its original ambiguous MSVC test.
    helper.write_text(
        'function(_disable_warning flag)\n'
        '    if(MSVC)\n'
        '        list(APPEND _PXR_CXX_WARNING_FLAGS "/wd${flag}")\n'
        '    else()\n'
        '        list(APPEND _PXR_CXX_WARNING_FLAGS "-Wno-${flag}")\n'
        '    endif()\n'
        '    set(_PXR_CXX_WARNING_FLAGS ${_PXR_CXX_WARNING_FLAGS} PARENT_SCOPE)\n'
        'endfunction()\n', encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-c", "core.autocrlf=false", "add", "."], cwd=tmp_path, check=True)
    args = [cmake, f"-DOVDB_OPENUSD_WARNING_HELPER={helper}",
            "-P", str(build_sdk.SPEC / "toolchain-probe/check-openusd-warnings.cmake")]
    before = subprocess.run(args, capture_output=True, text=True)
    assert before.returncode != 0 and "/wddeprecated" in before.stderr
    build_sdk.apply_openusd_backport(
        tmp_path, build_sdk.SPEC / "patches/openusd-26.05-clang-cl-warnings.patch")
    result = subprocess.run(args, check=True, capture_output=True, text=True)
    assert "OVDB_OPENUSD_WARNING_FLAGS_OK" in result.stdout


def test_openusd_arch_patch_context_and_runtime_checks():
    patch = (build_sdk.SPEC / "patches/openusd-26.05-windows-clang-arch.patch").read_text(encoding="utf-8")
    assert "+      !defined(ARCH_OS_WINDOWS)" in patch
    assert "+    return __builtin_ctzll(x);" in patch
    assert 'define _ARCH_COFF_KEEP __attribute__((used))' in patch
    assert 'allocate(".pxrctor")) _ARCH_COFF_KEEP' in patch
    assert 'allocate(".pxrdtor")) _ARCH_COFF_KEEP' in patch
    assert 'set(_PXR_WALL "/clang:-Wall")' in patch
    stage = (build_sdk.SPEC / "probe/stage.cpp").read_text(encoding="utf-8")
    assert "ctor_trace != 12" in stage and "dtor_trace != 21" in stage
    assert "bit < 64" in stage and "ArchCountTrailingZeros(value)" in stage


def test_cross_openusd_collects_independent_ninja_errors(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(build_sdk, "run", lambda *args, **kwargs: calls.append(args))
    build_sdk.configure(tmp_path, tmp_path / "src", "usd-build", 4, [],
                        first_targets=("usdVol",), keep_going=True)
    assert calls[1][-5:] == ("--target", "usdVol", "--", "-k", "0")
    assert calls[2][-3:] == ("--", "-k", "0")
