from pathlib import Path

import pytest

from scripts.windows_dependencies import resolve_dependencies


def file(path, data=b"fake PE"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def layout(tmp_path):
    staged = tmp_path / "staged"
    prefix = tmp_path / "renderer-prefix"
    system32 = tmp_path / "System32"
    system32.mkdir()
    worker = file(staged / "worker.exe")
    return staged, prefix, system32, worker


def test_worker_namespace_and_virtual_api_sets(tmp_path):
    staged, prefix, system32, worker = layout(tmp_path)
    runtime = file(prefix / "Library/bin/MSVCP140.dll", b"private VC")
    zlib = file(prefix / "Library/bin/zlib.dll", b"private zlib")
    file(system32 / "msvcp140.dll", b"host VC")
    file(system32 / "zlib.dll", b"host zlib")
    file(system32 / "KERNEL32.dll")
    plugin = file(staged / "hydra/hdCycles.dll")
    duplicate = file(staged / "usd-resources/copy/MSVCP140.DLL", b"private VC")
    imports = {
        worker: ["MSVCP140.DLL", "kernel32.dll", "ext-ms-win32-subsystem-query-l1-1-0.dll"],
        plugin: ["msvcp140.dll", "ZLIB.DLL"],
        duplicate: [], runtime: [], zlib: [],
    }
    private, system = resolve_dependencies(worker, staged, prefix, system32,
                                          imports=imports.__getitem__, is_system=lambda p: True)
    assert private == {"msvcp140.dll": duplicate, "zlib.dll": zlib}
    assert system == {"kernel32.dll"}


def test_different_private_copies_are_not_ignored(tmp_path):
    staged, prefix, system32, worker = layout(tmp_path)
    a = file(staged / "zlib.dll", b"one")
    b = file(prefix / "Library/bin/ZLIB.DLL", b"two")
    with pytest.raises(RuntimeError, match="Conflicting private DLL") as error:
        resolve_dependencies(worker, staged, prefix, system32,
                             imports=lambda p: ["zlib.dll"] if p == worker else [])
    assert str(a) in str(error.value) and str(b) in str(error.value)


@pytest.mark.parametrize("name", ["vcruntime140_1.dll", "zlib.dll", "foreign.dll", "missing.dll"])
def test_no_host_or_ambient_path_fallback(tmp_path, monkeypatch, name):
    staged, prefix, system32, worker = layout(tmp_path)
    if name != "missing.dll":
        file(system32 / name)
    other = file(tmp_path / "other-prefix/bin" / name)
    monkeypatch.setenv("PATH", str(other.parent))
    with pytest.raises(RuntimeError, match="Unresolved private/Windows DLL"):
        resolve_dependencies(worker, staged, prefix, system32,
                             imports=lambda p: [name], is_system=lambda p: False)


def test_transitive_private_dependencies(tmp_path):
    staged, prefix, system32, worker = layout(tmp_path)
    a = file(prefix / "Library/bin/a.dll")
    b = file(prefix / "Library/bin/b.dll")
    table = {worker: ["a.dll"], a: ["b.dll"], b: ["a.dll"]}
    private, system = resolve_dependencies(worker, staged, prefix, system32,
                                          imports=table.__getitem__)
    assert private == {"a.dll": a, "b.dll": b}
    assert not system
