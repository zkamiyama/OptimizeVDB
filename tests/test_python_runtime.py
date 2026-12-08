import json

import pytest

from optimizevdb import app_runtime
from scripts import python_runtime as runtime


def test_hash_pinned_python_wheels():
    record = json.loads(runtime.LOCK.read_text())
    req = runtime.requirements(record)
    assert len(req.splitlines()) == 4
    assert all("--hash=sha256:" in line and "==" in line for line in req.splitlines())


def test_runtime_inventory_and_lock(tmp_path):
    root = tmp_path / "python"
    root.mkdir()
    for name in ("python.exe", "pythonw.exe"):
        (root / name).write_bytes(b"interpreter")
    lock = tmp_path / "lock.json"
    lock.write_text("{}")
    (root / runtime.MARKER).write_text(json.dumps({
        "lock_sha256": runtime.digest(lock), "files": runtime.inventory(root)}))
    runtime.verify(root, lock)
    (root / "python.exe").write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="inventory mismatch"):
        runtime.verify(root, lock)


def test_installed_root_detected_without_frozen(monkeypatch, tmp_path):
    root = tmp_path / "installed"
    python = root / "python"
    python.mkdir(parents=True)
    (python / "python.exe").touch()
    (python / "runtime-manifest.json").touch()
    app = root / "app/optimizevdb"
    app.mkdir(parents=True)
    (app / "__init__.py").touch()
    monkeypatch.setattr(app_runtime.sys, "executable", str(python / "python.exe"))
    assert app_runtime.installed_root() == root
    assert app_runtime.isolated_worker(root / "renderer/worker.exe")
    (python / "runtime-manifest.json").unlink()
    assert app_runtime.installed_root() is None


def test_staged_native_bundle_isolated(tmp_path):
    (tmp_path / "native-bundle.json").touch()
    assert app_runtime.isolated_worker(tmp_path / "renderer/worker.exe")
