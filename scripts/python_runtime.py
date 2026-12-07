"""Pinned relocatable Python runtime for the Windows installer, no freezer."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

from scripts.package_environment import clean_runtime_env

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "packaging/python-runtime-win64.json"
DEFAULT = ROOT / "build/python-runtime"
MARKER = "runtime-manifest.json"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root):
    return {p.relative_to(root).as_posix(): digest(p)
            for p in sorted(root.rglob("*")) if p.is_file() and p != root / MARKER}


def verify(root, lock=LOCK):
    record = json.loads((root / MARKER).read_text(encoding="utf-8"))
    if record.get("lock_sha256") != digest(lock) or record.get("files") != inventory(root):
        raise RuntimeError("Python runtime lock or inventory mismatch")
    for name in ("python.exe", "pythonw.exe"):
        if not (root / name).is_file():
            raise RuntimeError(f"Missing private interpreter: {name}")
    return record


def requirements(record):
    return "".join(f"{name}=={wheel['version']} --hash=sha256:{wheel['sha256']}\n"
                   for name, wheel in sorted(record["wheels"].items()))


def smoke(root, record):
    code = (
        "import sys, importlib.metadata as m, json, numpy, psutil, PySide6, shiboken6;"
        "from PySide6.QtWidgets import QApplication;"
        "app=QApplication([]);"
        "print(json.dumps({'python': '.'.join(map(str,sys.version_info[:3])),"
        "'wheels': {name:m.version(name) for name in " + repr(list(record["wheels"])) + "}}))"
    )
    with tempfile.TemporaryDirectory(prefix="ovdb-python-test-") as tmp:
        result = subprocess.run([str(root / "python.exe"), "-I", "-B", "-c", code],
                                cwd=tmp, env=clean_runtime_env(root), check=True,
                                text=True, stdout=subprocess.PIPE, timeout=90)
    actual = json.loads(result.stdout.strip().splitlines()[-1])
    expected = {"python": record["python"]["version"],
                "wheels": {name: wheel["version"] for name, wheel in record["wheels"].items()}}
    if actual != expected:
        raise RuntimeError(f"Private Python runtime version mismatch: {actual}")
    print("Private Python/Qt relocation proof:", actual, flush=True)


def prepare(dest=DEFAULT):
    if sys.platform != "win32":
        raise RuntimeError("The private Windows runtime must be qualified on Windows")
    dest = Path(dest).resolve()
    record = json.loads(LOCK.read_text(encoding="utf-8"))
    if (dest / MARKER).is_file():
        try:
            verify(dest)
        except (RuntimeError, OSError, ValueError):
            print("Runtime inventory changed; rebuild private Python", flush=True)
        else:
            smoke(dest, record)
            return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ovdb-python-", dir=dest.parent) as temp:
        temp = Path(temp)
        archive = temp / "python.tar.gz"
        with urllib.request.urlopen(record["python"]["url"], timeout=120) as source, archive.open("wb") as target:
            shutil.copyfileobj(source, target)
        if digest(archive) != record["python"]["sha256"]:
            raise RuntimeError("Python Build Standalone archive hash mismatch")
        with tarfile.open(archive, "r:gz") as bundle:
            bundle.extractall(temp, filter="data")
        runtime = temp / "python"
        for name in ("python.exe", "pythonw.exe"):
            if not (runtime / name).is_file():
                raise RuntimeError(f"Pinned Python distribution lacks {name}")
        req = temp / "requirements.txt"
        req.write_text(requirements(record), encoding="utf-8")
        env = clean_runtime_env(runtime)
        subprocess.run([str(runtime / "python.exe"), "-I", "-B", "-m", "pip", "--isolated",
                        "install", "--disable-pip-version-check", "--no-compile",
                        "--only-binary=:all:", "--require-hashes", "--index-url",
                        "https://pypi.org/simple", "-r", str(req)],
                       cwd=temp, env=env, check=True, timeout=600)
        subprocess.run([str(runtime / "python.exe"), "-I", "-B", "-m", "pip", "check"],
                       cwd=temp, env=env, check=True, timeout=90)
        # The pip-generated Scripts entrypoints can contain the build path.
        # The app never uses them. Preserve dist-info and all license files.
        scripts = runtime / "Scripts"
        if scripts.is_dir():
            shutil.rmtree(scripts)
        smoke(runtime, record)
        (runtime / MARKER).write_text(json.dumps({
            "lock_sha256": digest(LOCK), "files": inventory(runtime)
        }, indent=2)+"\n", encoding="utf-8")
        if dest.exists():
            shutil.rmtree(dest)
        runtime.rename(dest)
    verify(dest)
    smoke(dest, record)
    return dest


def stage(app):
    runtime = prepare()
    shutil.copytree(runtime, app / "python")
    verify(app / "python")
    source = ROOT / "optimizevdb"
    shutil.copytree(source, app / "app" / "optimizevdb",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(ROOT / "packaging/portable_entry.py", app / "app/portable_entry.py")
    launcher = ROOT / "build/launcher"
    if not shutil.which("clang-cl") or not shutil.which("lld-link"):
        raise RuntimeError("LLVM clang-cl and lld-link are required for the Windows launcher")
    subprocess.run(["cmake", "-S", str(ROOT / "packaging/launcher"), "-B", str(launcher),
                    "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                    "-DCMAKE_CXX_COMPILER=clang-cl", "-DCMAKE_LINKER_TYPE=LLD"], check=True)
    subprocess.run(["cmake", "--build", str(launcher), "--parallel", "2"], check=True)
    for name in ("OptimizeVDB.exe", "OptimizeVDB-cli.exe"):
        shutil.copy2(launcher / name, app / name)


if __name__ == "__main__":
    prepare()
