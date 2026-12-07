"""Verify the generated SDK-only VFS without redistributing real SDK files."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.sdk_header_overlay import header_overlay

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
