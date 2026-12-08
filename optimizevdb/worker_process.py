"""Keep independently packaged native workers out of PyInstaller's DLL namespace."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from threading import Lock


_spawn_lock = Lock()


def is_frozen_windows():
    return sys.platform == "win32" and getattr(sys, "frozen", False)


def windows_worker_environment(env, directories):
    """Use only explicit worker locations and the Windows system directories."""
    result = {key.upper(): value for key, value in env.items()}
    root = result.get("SYSTEMROOT")
    if not root:
        raise RuntimeError("SYSTEMROOT is required for packaged Windows workers")
    system = Path(root)
    result["PATH"] = ";".join(dict.fromkeys(map(str, (*directories, system / "System32", system))))
    for key in ("PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
        result.pop(key, None)
    return result


def _set_dll_directory(directory):
    import ctypes
    from ctypes import wintypes

    function = ctypes.WinDLL("kernel32", use_last_error=True).SetDllDirectoryW
    function.argtypes = [wintypes.LPCWSTR]
    function.restype = wintypes.BOOL
    if not function(directory):
        raise ctypes.WinError(ctypes.get_last_error())


def popen_worker(command, **kwargs):
    """Reset the inherited PyInstaller search path only during CreateProcess.

    The frozen GUI/CLI still needs its own DLL directory. Serialize only
    launches, restore the bootloader's setting immediately, and never hold
    the lock while a native worker runs or waits for rendering.
    """
    if not is_frozen_windows():
        return subprocess.Popen(command, **kwargs)
    original = str(sys._MEIPASS)
    with _spawn_lock:
        process = None
        _set_dll_directory(None)
        try:
            process = subprocess.Popen(command, **kwargs)
        finally:
            try:
                _set_dll_directory(original)
            except OSError:
                if process is not None:
                    process.kill()
                    process.wait()
                raise
    return process
