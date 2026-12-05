from pathlib import Path
import subprocess
import sys

import pytest

from scripts import deb_dependencies as deps


def elf(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    header = bytearray(20)
    header[:4] = b"\x7fELF"
    header[5] = 1
    header[16:18] = (3).to_bytes(2, "little")
    path.write_bytes(header)
    return path


def test_groups_scan_plugins_without_mixing_worker_prefixes(tmp_path):
    gui = elf(tmp_path / "_internal/Qt/plugins/platforms/libqxcb.so")
    native = elf(tmp_path / "native/libtbb.so.12")
    renderer = elf(tmp_path / "renderer/hydra/hdCycles.so")
    (tmp_path / "renderer/plugInfo.json").write_text("{}")
    assert deps.elf_groups(tmp_path) == {
        "app": [gui], "native": [native], "renderer": [renderer]}


def test_missing_sonames_not_satisfied_by_other_worker(monkeypatch, tmp_path):
    native = elf(tmp_path / "native/worker")
    renderer = elf(tmp_path / "renderer/libfoo.so.1")
    def command(*args, **kwargs):
        if args[0] == "ldconfig":
            return "  libc.so.6 (libc6) => /lib/libc.so.6\n"
        if args[-1] == native:
            return " 0 (NEEDED) Shared library: [libfoo.so.1]\n"
        return " 0 (NEEDED) Shared library: [libc.so.6]\n"
    monkeypatch.setattr(deps, "command", command)
    assert deps.missing_sonames(deps.elf_groups(tmp_path)) == {"libfoo.so.1"}


def test_dependency_list_keeps_symbol_versions_and_dynamic_deps(monkeypatch, tmp_path):
    root = tmp_path / "debian/optimizevdb"
    worker = elf(root / "opt/optimizevdb/native/worker")
    (root / "DEBIAN").mkdir()
    monkeypatch.setattr(deps, "missing_sonames", lambda groups: set())
    def command(*args, **kwargs):
        if args[0] == "dpkg-architecture":
            return "x86_64-linux-gnu\n"
        assert "-e" + str(worker) in args
        assert "--ignore-missing-info" not in args
        return "shlibs:Depends=libc6 (>= 2.39), libfoo1 (>= 1.2)\n"
    monkeypatch.setattr(deps, "command", command)
    result = deps.dependency_list(root)
    assert "libc6 (>= 2.39)" in result
    assert "libfoo1 (>= 1.2)" in result
    assert "libopengl0" in result


def test_unresolved_library_is_hard_error(monkeypatch, tmp_path):
    root = tmp_path / "debian/optimizevdb"
    elf(root / "opt/optimizevdb/native/worker")
    monkeypatch.setattr(deps, "missing_sonames", lambda groups: {"libmissing.so.1"})
    with pytest.raises(RuntimeError, match="libmissing.so.1"):
        deps.dependency_list(root)


def test_ambiguous_apt_provider_rejected(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k:
        subprocess.CompletedProcess(a, 0, "foo: usr/lib/x86_64-linux-gnu/libx.so.1\nbar: usr/lib/x86_64-linux-gnu/libx.so.1\n", ""))
    with pytest.raises(RuntimeError, match="Cannot uniquely resolve"):
        deps.apt_provider("libx.so.1", "x86_64-linux-gnu")
