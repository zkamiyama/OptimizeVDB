import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
import time

import pytest

from optimizevdb import worker_process as wp


def test_frozen_worker_path_excludes_gui_and_ambient_dlls(tmp_path):
    root = tmp_path / "Windows"
    native = tmp_path / "renderer"
    env = {"SystemRoot": str(root), "Path": "foreign;_internal;pixi", "PythonPath": "foreign",
           "PythonHome": "gui", "QT_PLUGIN_PATH": "gui", "PXR_PLUGINPATH_NAME": "private"}
    result = wp.windows_worker_environment(env, [native])
    assert result["PATH"].split(";") == [str(native), str(root / "System32"), str(root)]
    assert result["PXR_PLUGINPATH_NAME"] == "private"
    assert not {"PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH"} & result.keys()
    assert env["Path"] == "foreign;_internal;pixi"


def test_missing_systemroot_rejected():
    with pytest.raises(RuntimeError, match="SYSTEMROOT"):
        wp.windows_worker_environment({}, [Path("renderer")])


def setup_frozen(monkeypatch, tmp_path):
    gui = str(tmp_path / "_internal")
    monkeypatch.setattr(wp, "is_frozen_windows", lambda: True)
    monkeypatch.setattr(sys, "_MEIPASS", gui, raising=False)
    return gui


def test_restore_directory_after_spawn(monkeypatch, tmp_path):
    gui = setup_frozen(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(wp, "_set_dll_directory", lambda path: calls.append(path))
    process = object()
    def spawn(command, **kwargs):
        assert calls == [None]
        assert kwargs["shell"] is False
        return process
    monkeypatch.setattr(wp.subprocess, "Popen", spawn)
    assert wp.popen_worker(["worker.exe"], shell=False) is process
    assert calls == [None, gui]


def test_restore_even_when_createprocess_fails(monkeypatch, tmp_path):
    gui = setup_frozen(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(wp, "_set_dll_directory", calls.append)
    def fail(*args, **kwargs):
        raise OSError("spawn failed")
    monkeypatch.setattr(wp.subprocess, "Popen", fail)
    with pytest.raises(OSError, match="spawn failed"):
        wp.popen_worker(["worker.exe"])
    assert calls == [None, gui]


def test_concurrent_spawns_share_lock(monkeypatch, tmp_path):
    gui = setup_frozen(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(wp, "_set_dll_directory", calls.append)
    def spawn(*args, **kwargs):
        assert calls[-1] is None
        time.sleep(.01)
        assert calls[-1] is None
        return object()
    monkeypatch.setattr(wp.subprocess, "Popen", spawn)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: wp.popen_worker(["worker.exe"]), range(8)))
    assert calls == [None, gui] * 8


def test_unfrozen_does_not_change_dll_directory(monkeypatch):
    monkeypatch.setattr(wp, "is_frozen_windows", lambda: False)
    def unexpected(*args):
        raise AssertionError("unexpected DLL directory change")
    monkeypatch.setattr(wp, "_set_dll_directory", unexpected)
    marker = object()
    monkeypatch.setattr(wp.subprocess, "Popen", lambda *args, **kwargs: marker)
    assert wp.popen_worker(["worker"]) is marker


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows loader API required")
def test_actual_windows_loader_restored(monkeypatch, tmp_path):
    import ctypes
    gui = setup_frozen(monkeypatch, tmp_path)
    Path(gui).mkdir()
    def current_directory():
        buffer = ctypes.create_unicode_buffer(32768)
        ctypes.windll.kernel32.GetDllDirectoryW(len(buffer), buffer)
        return buffer.value
    original = current_directory()
    wp._set_dll_directory(gui)
    try:
        with wp.popen_worker([sys.executable, "-c", "print('worker-ok')"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False) as process:
            assert current_directory() == gui
            stdout, stderr = process.communicate(timeout=20)
            assert process.returncode == 0, stderr
            assert b"worker-ok" in stdout
    finally:
        wp._set_dll_directory(original or None)
