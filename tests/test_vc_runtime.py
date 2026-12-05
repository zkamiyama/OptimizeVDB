import json

import pytest

from scripts.vc_runtime import normalize_vc_runtime, REQUIRED, sha256


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def layout(tmp_path):
    staged = tmp_path / "build"
    staged.mkdir()
    prefix = tmp_path / "pixi"
    owned = []
    for name in sorted(REQUIRED | {"msvcp140_atomic_wait.dll"}):
        path = put(prefix / "Library/bin" / name, b"new")
        owned.append(path.relative_to(prefix).as_posix())
        put(prefix / name, b"new")
    put(prefix / "conda-meta/vc14_runtime-14.51-test.json", json.dumps({
        "name": "vc14_runtime", "version": "14.51", "files": owned}).encode())
    return staged, prefix


def version(path):
    return (14, 51, 0, 0) if path.read_bytes() == b"new" else (14, 44, 0, 0)


def test_normalize_cmake_copies_and_os_forwarders(tmp_path):
    staged, prefix = layout(tmp_path)
    old = put(staged / "MSVCP140.dll", b"old")
    put(staged / "hydra/vcruntime140.dll", b"old")
    put(staged / "ucrtbase.dll", b"os")
    put(staged / "api-ms-win-crt-runtime-l1-1-0.dll", b"os")
    plugin = put(staged / "hydra/hdCycles.dll", b"plugin")
    zlib = put(staged / "zlib.dll", b"other")
    report = normalize_vc_runtime(staged, prefix, version_of=version)
    assert report["package"]["name"] == "vc14_runtime"
    assert report["files"]["msvcp140.dll"]["replaced"][0]["version"] == [14, 44, 0, 0]
    assert sha256(staged / "msvcp140.dll") == sha256(prefix / "Library/bin/msvcp140.dll")
    assert not (staged / "hydra/vcruntime140.dll").exists()
    assert not (staged / "ucrtbase.dll").exists()
    assert not (staged / "api-ms-win-crt-runtime-l1-1-0.dll").exists()
    assert plugin.read_bytes() == b"plugin" and zlib.read_bytes() == b"other"
    assert all((staged / name).is_file() for name in REQUIRED)


def test_downgrade_rejected_before_mutating(tmp_path):
    staged, prefix = layout(tmp_path)
    old = put(staged / "msvcp140.dll", b"newer")
    def version_of(path):
        return (14, 52, 0, 0) if path == old else (14, 51, 0, 0)
    with pytest.raises(RuntimeError, match="Refusing VC runtime downgrade"):
        normalize_vc_runtime(staged, prefix, version_of=version_of)
    assert old.read_bytes() == b"newer"


def test_corrupt_pixi_mirror_rejected(tmp_path):
    staged, prefix = layout(tmp_path)
    put(prefix / "msvcp140.dll", b"different")
    with pytest.raises(RuntimeError, match="Conflicting Pixi VC runtime copies"):
        normalize_vc_runtime(staged, prefix, version_of=version)
    assert not list(staged.iterdir())


def test_missing_canonical_dll_rejected(tmp_path):
    staged, prefix = layout(tmp_path)
    (prefix / "Library/bin/vcruntime140_1.dll").unlink()
    with pytest.raises(RuntimeError, match="Incomplete Pixi VC runtime"):
        normalize_vc_runtime(staged, prefix, version_of=version)


def test_unowned_dll_rejected(tmp_path):
    staged, prefix = layout(tmp_path)
    put(prefix / "Library/bin/msvcp140_1.dll", b"new")
    with pytest.raises(RuntimeError, match="not owned"):
        normalize_vc_runtime(staged, prefix, version_of=version)


def test_unknown_build_crt_rejected(tmp_path):
    staged, prefix = layout(tmp_path)
    put(staged / "msvcp140_2.dll", b"old")
    with pytest.raises(RuntimeError, match="missing from Pixi"):
        normalize_vc_runtime(staged, prefix, version_of=version)
