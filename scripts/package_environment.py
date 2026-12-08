"""Construct an isolated environment for packaged-application smoke tests."""
from __future__ import annotations

import os
from pathlib import Path


REMOVED = (
    "LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG", "DYLD_LIBRARY_PATH",
    "DYLD_FALLBACK_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME",
    "OPTIMIZEVDB_WORKER", "OPTIMIZEVDB_RENDERER", "OPTIMIZEVDB_RENDERER_PREFIX",
    "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "PXR_PLUGINPATH_NAME", "CYCLES_DEVICE",
    "OPTIMIZEVDB_RENDER_THREADS",
)


def clean_runtime_env(directory=None, *, environ=None, windows=None):
    source = os.environ if environ is None else environ
    windows = os.name == "nt" if windows is None else windows
    # Windows treats environment names case-insensitively. A plain dict
    # copied from os.environ no longer does (Python uses uppercase keys).
    env = {k.upper(): v for k, v in source.items()} if windows else dict(source)
    for key in REMOVED:
        env.pop(key, None)
    separator = ";" if windows else ":"
    if windows:
        root = env.get("SYSTEMROOT")
        if not root:
            raise RuntimeError("SYSTEMROOT is required for Windows installer smoke")
        system = Path(root)
        env["PATH"] = separator.join(map(str, (system / "System32", system)))
    else:
        env["PATH"] = separator.join(p for p in env.get("PATH", "").split(separator)
                                      if p and ".pixi" not in p.lower() and "conda" not in p.lower())
    if directory is not None:
        env["PATH"] = separator.join(filter(None, (str(directory), env["PATH"])))
    env["QT_QPA_PLATFORM"] = "offscreen"
    return env
