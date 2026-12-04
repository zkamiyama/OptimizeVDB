import json
from pathlib import Path

import pytest

from optimizevdb.sdk_runtime import is_sdk, library_dirs, plugin_dirs, worker_root
from scripts import sdk_layout as sdk


def put(path, content=b"dll"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def make_prefix(prefix, location="lib/usd"):
    for name in sorted(sdk.CORE):
        dll_dir = "bin" if location == "bin/usd" else "lib"
        put(prefix / dll_dir / (name + ".dll"))
        resources = prefix / location / name / "resources"
        manifest = {"Plugins": [{"Name": name, "Type": "library", "Root": "..",
                    "LibraryPath": "../../" + name + ".dll", "ResourcePath": "resources"}]}
        put(resources / "plugInfo.json", json.dumps(manifest).encode())
        if name in sdk.SCHEMAS:
            put(resources / "generatedSchema.usda", b"#usda 1.0")
    put(prefix / location / "plugInfo.json", b'{"Includes":["*/resources/"]}')


@pytest.mark.parametrize("location", ["lib/usd", "bin/usd"])
def test_preserve_relocatable_layout(tmp_path, location):
    prefix = tmp_path / "build-prefix"
    make_prefix(prefix, location)
    dest = tmp_path / "new-location" / "sdk"
    sdk.stage_prefix(prefix, dest)
    record = sdk.seal(dest, {"kind": "test"})
    assert set(sdk.CORE) <= set(record["plugins"])
    assert sdk.verify(dest) == record
    assert is_sdk(dest) and worker_root(dest.parent, "renderer") == dest
    assert dest / location in plugin_dirs(dest)
    assert library_dirs(dest) == [dest, dest / "bin", dest / "lib"]
    assert not (dest / "include").exists()


def test_missing_core_schema_rejected(tmp_path):
    make_prefix(tmp_path)
    (tmp_path / "lib/usd/usdVol/resources/generatedSchema.usda").unlink()
    with pytest.raises(RuntimeError, match="Missing USD schema"):
        sdk.validate_usd(tmp_path)


def test_missing_core_registration_rejected(tmp_path):
    make_prefix(tmp_path)
    (tmp_path / "lib/usd/sdf/resources/plugInfo.json").unlink()
    with pytest.raises(RuntimeError, match="Missing core USD plugins"):
        sdk.validate_usd(tmp_path)


def test_absolute_or_escaping_paths_rejected(tmp_path):
    for value in ("C:/build/usd.dll", "../../outside.dll", "/outside.dll"):
        with pytest.raises(RuntimeError):
            sdk.within(tmp_path, value, tmp_path)


def test_duplicate_dlls_fail_closed(tmp_path):
    put(tmp_path / "bin/tbb.dll", b"one")
    put(tmp_path / "lib/TBB.DLL", b"two")
    with pytest.raises(RuntimeError, match="SDK DLL collision"):
        sdk.validate_dlls(tmp_path)


def test_python_native_runtime_rejected(tmp_path):
    put(tmp_path / "prefix/bin/python312.dll")
    with pytest.raises(RuntimeError, match="Python DLL"):
        sdk.stage_prefix(tmp_path / "prefix", tmp_path / "runtime")


def test_inventory_detects_tampering(tmp_path):
    make_prefix(tmp_path)
    sdk.seal(tmp_path, {})
    (tmp_path / "lib/usd.dll").write_bytes(b"different")
    with pytest.raises(RuntimeError, match="inventory mismatch"):
        sdk.verify(tmp_path)


def test_incomplete_sdk_never_falls_back(tmp_path):
    (tmp_path / "sdk").mkdir()
    with pytest.raises(RuntimeError, match="Incomplete native SDK"):
        worker_root(tmp_path, "native")
