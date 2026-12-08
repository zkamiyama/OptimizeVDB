"""Locate an installed payload without requiring a Python freezer."""
from pathlib import Path
import sys


def installed_root():
    executable = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False):
        return executable.parent
    runtime = executable.parent
    root = runtime.parent
    if (runtime.name.casefold() == "python" and
            (runtime / "runtime-manifest.json").is_file() and
            (root / "app" / "optimizevdb" / "__init__.py").is_file()):
        return root
    return None


def isolated_worker(worker):
    from .sdk_runtime import is_sdk
    root = Path(worker).parent
    return (installed_root() is not None or is_sdk(root) or
            (root.parent / "native-bundle.json").is_file())
