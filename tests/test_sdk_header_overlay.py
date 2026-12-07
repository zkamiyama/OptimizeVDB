"""Verify the generated SDK-only VFS without redistributing real SDK files."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.sdk_header_overlay import header_overlay, library_overlay

VERSIONS = {"crt": "14.44", "windows_sdk": "10.0.26100"}


def fixture_sdk(tmp_path):
    sdk = tmp_path / "SDK tree"
    crt = sdk / "VC/Tools/MSVC" / VERSIONS["crt"] / "include"
    um = sdk / "Windows Kits/10/Include" / VERSIONS["windows_sdk"] / "um"
    crt.mkdir(parents=True)
    (um / "gl").mkdir(parents=True)
    (crt / "example.h").write_text("#define CRT_TEST 1\n", encoding="utf-8")
    (um / "memoryapi.h").write_text("#pragma once\n#define MEM_TEST 1\n", encoding="utf-8")
    (um / "gl/glu.h").write_text("#pragma once\n#define GL_TEST 1\n", encoding="utf-8")
    return sdk, crt, um


def test_sdk_overlay_is_deterministic_and_does_not_modify_inputs(tmp_path):
    sdk, crt, um = fixture_sdk(tmp_path)
    before = {p.relative_to(sdk): p.read_bytes() for p in sdk.rglob("*") if p.is_file()}
    result = header_overlay(sdk, VERSIONS)
    assert result == header_overlay(sdk, VERSIONS)
    assert before == {p.relative_to(sdk): p.read_bytes() for p in sdk.rglob("*") if p.is_file()}
    doc = json.loads(result)
    assert doc["case-sensitive"] is False
    assert doc["use-external-names"] is True
    assert len(doc["roots"]) == 2
    assert doc["roots"][0]["name"] == str(crt.resolve())
    um_node = next(node for node in doc["roots"][1]["contents"] if node["name"] == "um")
    mem = next(node for node in um_node["contents"] if node["name"] == "memoryapi.h")
    assert mem["external-contents"] == str((um / "memoryapi.h").resolve())


def test_sdk_overlay_case_alias_and_collision(tmp_path):
    sdk, _, um = fixture_sdk(tmp_path)
    alias = um / "Memoryapi.h"
    if alias.exists():
        pytest.skip("Host filesystem is already case-insensitive")
    try:
        alias.symlink_to("memoryapi.h")
    except OSError:
        pytest.skip("Host cannot create symbolic links")
    doc = json.loads(header_overlay(sdk, VERSIONS))
    um_node = next(node for node in doc["roots"][1]["contents"] if node["name"] == "um")
    mem = next(node for node in um_node["contents"] if node["name"] == "memoryapi.h")
    assert mem["external-contents"] == str((um / "memoryapi.h").resolve())
    assert all(node["name"] != "Memoryapi.h" for node in um_node["contents"])
    alias.unlink()
    alias.write_text("different contents\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Ambiguous SDK header case"):
        header_overlay(sdk, VERSIONS)


def test_sdk_overlay_rejects_external_symlink(tmp_path):
    sdk, _, um = fixture_sdk(tmp_path)
    outside = tmp_path / "outside.h"
    outside.write_text("outside SDK", encoding="utf-8")
    try:
        (um / "escape.h").symlink_to(outside)
    except OSError:
        pytest.skip("Host cannot create symbolic links")
    with pytest.raises(RuntimeError, match="escapes root"):
        header_overlay(sdk, VERSIONS)


def test_clang_cl_pch_case_lookup(tmp_path):
    if not sys.platform.startswith("linux"):
        pytest.skip("Exercise Linux-to-Windows path semantics")
    clang = shutil.which("clang-cl")
    if not clang:
        pytest.skip("clang-cl unavailable")
    sdk, crt, um = fixture_sdk(tmp_path)
    overlay = tmp_path / "header view.json"
    overlay.write_bytes(header_overlay(sdk, VERSIONS))
    (tmp_path / "pch.h").write_text(
        "#pragma once\n#include <Memoryapi.h>\n#include <GL/GLU.H>\n#include <EXAMPLE.H>\n",
        encoding="utf-8")
    (tmp_path / "pch.cpp").write_text("", encoding="utf-8")
    (tmp_path / "use.cpp").write_text(
        'static_assert(MEM_TEST + GL_TEST + CRT_TEST == 3, "wrong headers");\n',
        encoding="utf-8")
    base = [clang, "/nologo", "/c", "/std:c++17", "/W3", f"/I{um}", f"/I{crt}"]
    create = ["/Ycpch.h", "/FIpch.h", "/Fpprobe.pch", "/Fopch.obj", "--", "pch.cpp"]
    before = subprocess.run(base + create, cwd=tmp_path, capture_output=True, text=True)
    assert before.returncode != 0 and "Memoryapi.h" in before.stderr
    flags = base + ["/clang:-ivfsoverlay", f"/clang:{overlay}"]
    subprocess.run(flags + ["/clang:-MD", "/clang:-MFprobe.d"] + create,
                   cwd=tmp_path, check=True, capture_output=True, text=True)
    # CMake/Ninja must see physical, existing paths, not virtual spellings.
    deps = (tmp_path / "probe.d").read_text(encoding="utf-8").replace("\\ ", " ")
    assert str((um / "memoryapi.h").resolve()) in deps
    assert str((um / "gl/glu.h").resolve()) in deps
    assert str((crt / "example.h").resolve()) in deps
    subprocess.run(flags + ["/Yupch.h", "/FIpch.h", "/Fpprobe.pch",
                            "/Fouse.obj", "--", "use.cpp"],
                   cwd=tmp_path, check=True, capture_output=True, text=True)
    assert (tmp_path / "probe.pch").stat().st_size > 0
    # COFF x86-64 machine field, no Windows SDK or linker needed in this test.
    assert (tmp_path / "use.obj").read_bytes()[:2] == b"\x64\x86"


def fixture_libraries(tmp_path):
    sdk = tmp_path / "SDK tree"
    crt = sdk / "VC/Tools/MSVC" / VERSIONS["crt"] / "lib/x64"
    ucrt = sdk / "Windows Kits/10/Lib" / VERSIONS["windows_sdk"] / "ucrt/x64"
    um = sdk / "Windows Kits/10/Lib" / VERSIONS["windows_sdk"] / "um/x64"
    for directory in (crt, ucrt, um):
        directory.mkdir(parents=True)
    return sdk, crt, ucrt, um


def test_library_overlay_covers_only_target_sdk_paths(tmp_path):
    sdk, crt, ucrt, um = fixture_libraries(tmp_path)
    for path in (crt / "vcruntime.lib", ucrt / "ucrt.lib", um / "ws2_32.lib"):
        path.write_bytes(b"fixture")
    overlay = library_overlay(sdk, VERSIONS)
    assert overlay == library_overlay(sdk, VERSIONS)
    doc = json.loads(overlay)
    assert doc["case-sensitive"] is False
    assert doc["use-external-names"] is True
    assert {node["name"] for node in doc["roots"]} == {
        str(path.resolve()) for path in (crt, ucrt, um)}
    assert (um / "ws2_32.lib").read_bytes() == b"fixture"
    if (um / "Ws2_32.lib").exists():
        pytest.skip("Host filesystem is already case-insensitive")
    (um / "Ws2_32.lib").write_bytes(b"collision")
    with pytest.raises(RuntimeError, match="Ambiguous SDK library case"):
        library_overlay(sdk, VERSIONS)


def test_lld_explicit_and_defaultlib_case_lookup(tmp_path):
    if not sys.platform.startswith("linux"):
        pytest.skip("Exercise Linux-to-Windows path semantics")
    clang, lld, ar = [shutil.which(name) for name in ("clang-cl", "lld-link", "llvm-ar")]
    if not all((clang, lld, ar)):
        pytest.skip("LLVM host tools unavailable; Gate 0 uses the pinned real SDK")
    sdk, _, _, um = fixture_libraries(tmp_path)
    sources = {
        "a": "int a(void){return 31;}\n",
        "b": "int b(void){return 11;}\n",
        "main": '#pragma comment(lib, "Dbghelp.lib")\n'
                "int a(void); int b(void); int entry(void){return a()+b();}\n",
    }
    for name, source in sources.items():
        (tmp_path / f"{name}.c").write_text(source, encoding="utf-8")
        subprocess.run([clang, "--target=x86_64-pc-windows-msvc", "/nologo", "/c",
                        "/O2", "/Zl", f"/Fo{name}.obj", f"{name}.c"],
                       cwd=tmp_path, check=True, capture_output=True)
    for name, lib in (("a", "ws2_32.lib"), ("b", "dbghelp.lib")):
        subprocess.run([ar, "rc", str(um / lib), f"{name}.obj"], cwd=tmp_path, check=True)
    view = tmp_path / "library view.json"
    view.write_bytes(library_overlay(sdk, VERSIONS))
    base = [lld, "/nologo", "/entry:entry", "/subsystem:console",
            "/nodefaultlib:libcmt", f"/libpath:{um}", "main.obj", "Ws2_32.lib"]
    failed = subprocess.run(base + ["/out:before.exe"], cwd=tmp_path,
                            capture_output=True, text=True)
    assert failed.returncode != 0
    assert "Ws2_32.lib" in failed.stderr and "Dbghelp.lib" in failed.stderr
    subprocess.run(base + [f"/vfsoverlay:{view}", "/out:after.exe"],
                   cwd=tmp_path, check=True, capture_output=True, text=True)
    assert (tmp_path / "after.exe").read_bytes()[:2] == b"MZ"
    # No global case-insensitivity, fake SDK binaries or physical aliases.
    assert not (um / "Ws2_32.lib").exists()
    assert not (um / "Dbghelp.lib").exists()
