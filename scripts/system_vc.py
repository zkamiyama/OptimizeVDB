"""Use Microsoft's system VC++ redistributable, never redistribute its binaries.

Only disposable staged trees are modified. NumPy's delvewheel-mangled CRT
import names must be restored to their system DLL names before removal.
Original locked wheel/runtime downloads remain untouched.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from scripts.vc_runtime import REQUIRED, file_version, is_os_crt

ROOT = Path(__file__).resolve().parents[1]
URL = "https://aka.ms/vc14/vc_redist.x64.exe"
PROVIDER = "microsoft-system"
MANIFEST = "vc-runtime-prerequisite.json"
# Deliberately restrict alias reversal to the actual v14 runtime family.
CANONICAL = re.compile(
    r"(?:msvcp140(?:_1|_2|_atomic_wait|_codecvt_ids)?|"
    r"vcruntime140(?:_1|_threads)?|concrt140|vccorlib140|vcomp140)"
    r"(?:-[a-f0-9]{16,64})?\.dll", re.I)
VENDOR_DLL = re.compile(
    r"(?:msvcp|msvcr|vcruntime|concrt|vccorlib|vcomp|mfc|mfcm)1\d\d.*\.dll", re.I)
VENDOR_SETUP = re.compile(r"vc_?redist.*\.(?:exe|msi|cab)", re.I)


def runtime_name(name):
    name = name.casefold()
    if CANONICAL.fullmatch(name):
        return name.split("-", 1)[0].removesuffix(".dll") + ".dll"
    return None


def forbidden_file(name):
    name = Path(name).name.casefold()
    return bool(VENDOR_DLL.fullmatch(name) or VENDOR_SETUP.fullmatch(name)
                or (name.endswith(".dll") and is_os_crt(name)))


def assert_no_redistributables(root):
    paths = [p.relative_to(root).as_posix() for p in root.rglob("*")
             if p.is_file() and forbidden_file(p.name)]
    if paths:
        raise RuntimeError("Microsoft runtime binaries in distribution: " + ", ".join(paths))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_prerequisite(record):
    if record.get("provider") != PROVIDER or record.get("url") != URL:
        raise RuntimeError("Expected Microsoft system VC runtime prerequisite")
    required = record.get("required")
    if not isinstance(required, dict) or not REQUIRED <= set(required):
        raise RuntimeError("Missing minimum system VC runtime requirements")
    for name, version in required.items():
        if runtime_name(name) != name or not isinstance(version, str) or not re.fullmatch(
                r"14\.\d+\.\d+\.\d+", version):
            raise RuntimeError(f"Invalid system runtime requirement: {name}: {version}")
    return record


def replace_import_name(data, offset, old, new):
    """Change only an identified NUL-terminated PE import name in place."""
    old, new = old + b"\0", new + b"\0"
    if (offset < 0 or offset + len(old) > len(data) or len(new) > len(old)
            or data[offset:offset + len(old)] != old):
        raise RuntimeError("Invalid PE import name slot")
    data[offset:offset + len(old)] = new.ljust(len(old), b"\0")


def pe_imports(path, aliases):
    """Return canonical VC imports and record exact unsigned PE edits."""
    import pefile

    image = pefile.PE(str(path), fast_load=True)
    try:
        directory = pefile.DIRECTORY_ENTRY
        image.parse_data_directories(directories=[
            directory["IMAGE_DIRECTORY_ENTRY_IMPORT"],
            directory["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"],
        ])
        required, edits = set(), []
        for group, field in (("DIRECTORY_ENTRY_IMPORT", "Name"),
                             ("DIRECTORY_ENTRY_DELAY_IMPORT", "szName")):
            for entry in getattr(image, group, []):
                name = entry.dll.decode("ascii").casefold()
                canonical = runtime_name(name)
                if not canonical:
                    if VENDOR_DLL.fullmatch(name):
                        raise RuntimeError(f"Unsupported Microsoft runtime import {name} in {path}")
                    continue
                required.add(canonical)
                if name == canonical:
                    continue
                if aliases.get(name) != canonical:
                    raise RuntimeError(f"Unknown mangled CRT import {name} in {path}")
                if field == "szName" and not entry.struct.grAttrs & 1:
                    raise RuntimeError(f"Non-RVA delay import in {path}")
                edits.append((image.get_offset_from_rva(getattr(entry.struct, field)),
                              entry.dll, canonical.encode("ascii")))
        if not edits:
            return required, []
        # Rewriting signed/bound binaries would invalidate their integrity or
        # bound addresses. Fail instead of altering them.
        dirs = image.OPTIONAL_HEADER.DATA_DIRECTORY
        if (image.FILE_HEADER.Machine != 0x8664
                or dirs[directory["IMAGE_DIRECTORY_ENTRY_SECURITY"]].Size
                or dirs[directory["IMAGE_DIRECTORY_ENTRY_BOUND_IMPORT"]].Size):
            raise RuntimeError(f"Cannot rewrite signed, bound or non-x64 PE: {path}")
        before = digest(path)
        data = bytearray(path.read_bytes())
        for offset, old, new in dict.fromkeys(edits):
            replace_import_name(data, offset, old, new)
        if any(alias.encode("ascii") in data.lower() for alias in aliases):
            raise RuntimeError(f"Residual mangled CRT name in {path}")
    finally:
        image.close()
    path.write_bytes(data)
    # Reparse the edited PE and reject any unexpected remaining alias.
    checked, residual = pe_imports(path, {})
    if residual or checked != required:
        raise RuntimeError(f"PE import verification failed: {path}")
    return required, [{"from": old.decode("ascii"), "to": new.decode("ascii"),
                       "before_sha256": before, "after_sha256": digest(path)}
                      for _, old, new in edits]


def update_wheel_records(root, removed, changed):
    """Update installed wheel RECORD entries for actual removed/edited files."""
    site = root / "python/Lib/site-packages"
    if not site.is_dir():
        return
    for record in sorted(site.glob("*.dist-info/RECORD")):
        with record.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(stream))
        result = []
        for row in rows:
            if len(row) != 3:
                raise RuntimeError(f"Malformed wheel RECORD: {record}")
            path = (site / row[0]).resolve()
            if not path.is_relative_to(root.resolve()):
                raise RuntimeError(f"Wheel RECORD path escapes staged payload: {row[0]}")
            relative = path.relative_to(root.resolve()).as_posix()
            if relative in removed:
                continue
            if relative in changed:
                checksum = base64.urlsafe_b64encode(bytes.fromhex(digest(path))).decode().rstrip("=")
                row = [row[0], "sha256=" + checksum, str(path.stat().st_size)]
            result.append(row)
        if result != rows:
            with record.open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream).writerows(result)


def externalize_tree(root, *, version_of=file_version, inspect_pe=pe_imports):
    root = Path(root).resolve()
    removed, aliases, versions = {}, {}, {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or not forbidden_file(path.name):
            continue
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise RuntimeError(f"Unexpected CRT symlink: {relative}")
        canonical = runtime_name(path.name)
        if not canonical and not is_os_crt(path.name.casefold()):
            raise RuntimeError(f"Unrecognized Microsoft runtime file: {relative}")
        record = {"sha256": digest(path), "system_name": canonical or path.name.casefold()}
        if canonical:
            version = tuple(version_of(path))
            if len(version) != 4 or version[0] != 14:
                raise RuntimeError(f"Invalid CRT version: {path}")
            record["version"] = list(version)
            versions[canonical] = max(versions.get(canonical, (0, 0, 0, 0)), version)
            if canonical != path.name.casefold():
                aliases[path.name.casefold()] = canonical
        removed[relative] = record
    if not REQUIRED <= set(versions):
        # CPython alone need not ship msvcp140; the complete installer must
        # have all three through its qualified SDK or Qt.
        raise RuntimeError("Incomplete version evidence for required VC runtime")
    changed = {}
    needed = set(versions)
    for path in sorted(root.rglob("*")):
        if (not path.is_file() or path.suffix.casefold() not in {".exe", ".dll", ".pyd"}
                or path.relative_to(root).as_posix() in removed):
            continue
        imports, edits = inspect_pe(path, aliases)
        needed.update(imports)
        if edits:
            changed[path.relative_to(root).as_posix()] = edits
    # Python 3.12 uses AddDllDirectory, not delvewheel's legacy preload
    # list. Remove deleted aliases from any such metadata as well.
    for path in sorted(root.rglob(".load-order-*")):
        if not path.is_file():
            continue
        old = path.read_bytes()
        lines = old.decode("utf-8").split()
        filtered = [line for line in lines if not runtime_name(line)]
        if lines != filtered:
            path.write_bytes(("\n".join(filtered) + "\n").encode("utf-8"))
            changed[path.relative_to(root).as_posix()] = [{
                "before_sha256": hashlib.sha256(old).hexdigest(),
                "after_sha256": digest(path), "reason": "remove external CRT preload entries"}]
    for relative in removed:
        (root / relative).unlink()
    update_wheel_records(root, removed, changed)
    assert_no_redistributables(root)
    # No lower runtime than the actual versions shipped by the input
    # packages. If an import had no private copy, use the observed core floor.
    floor = max(versions[name] for name in REQUIRED)
    prerequisite = {"provider": PROVIDER, "url": URL,
                    "required": {name: ".".join(map(str, versions.get(name, floor)))
                                 for name in sorted(needed)}}
    return validate_prerequisite(prerequisite), {"removed": removed, "rewritten": changed}


def ensure(prerequisite_path):
    """Run the same prerequisite installer used by Inno on the Windows CI host."""
    if os.name != "nt":
        raise RuntimeError("System VC installation requires Windows")
    powershell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-File", str(ROOT / "packaging/vc-runtime.ps1"),
                    "-Manifest", str(prerequisite_path.resolve()), "-Quiet"],
                   check=True, timeout=600)


def prepare_package(app):
    from scripts import python_runtime, sdk_layout

    app = Path(app).resolve()
    python = app / "python"
    runtime = app / "sdk"
    python_record = python_runtime.verify(python)
    sdk_record = sdk_layout.verify(runtime)
    prerequisite, transformation = externalize_tree(app)
    # Reseal the actual staged trees, not the source inputs or build cache.
    sdk_layout.seal(runtime, dict(sdk_record, vc_runtime=prerequisite))
    python_record.update(files=python_runtime.inventory(python), external_vc=prerequisite)
    (python / python_runtime.MARKER).write_text(json.dumps(python_record, indent=2) + "\n", encoding="utf-8")
    python_runtime.verify(python)
    sdk_layout.verify(runtime)
    notices = app / "notices"
    for source, dest in ((runtime / "sdk-runtime.json", "sdk-runtime.json"),
                         (python / python_runtime.MARKER, "python-runtime-manifest.json")):
        (notices / dest).write_bytes(source.read_bytes())
    path = notices / MANIFEST
    path.write_text(json.dumps(prerequisite, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (notices / "vc-runtime-transformation.json").write_text(
        json.dumps(transformation, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    ensure(path)
    print("Windows payload contains no Microsoft runtime binaries; system prerequisite:", prerequisite, flush=True)
    return prerequisite


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-tree", type=Path)
    parser.add_argument("--probe-python", action="store_true")
    args = parser.parse_args()
    if args.check_tree is not None:
        if not args.check_tree.is_dir():
            parser.error("missing distribution tree")
        assert_no_redistributables(args.check_tree)
    elif args.probe_python:
        # Exercise the exact locked wheels and mangled imports before native
        # compilation. This never alters the original wheel download.
        from scripts import python_runtime
        import shutil
        with tempfile.TemporaryDirectory(prefix="ovdb-system-vc-") as tmp:
            app = Path(tmp)
            shutil.copytree(python_runtime.prepare(), app / "python")
            prerequisite, _ = externalize_tree(app)
            path = app / MANIFEST
            path.write_text(json.dumps(prerequisite), encoding="utf-8")
            ensure(path)
            python_runtime.smoke(app / "python", json.loads(python_runtime.LOCK.read_text(encoding="utf-8")))
            # NumPy's BLAS/LAPACK path is the consumer of the mangled CRT.
            from scripts.package_environment import clean_runtime_env
            subprocess.run([str(app / "python/python.exe"), "-I", "-B", "-c",
                "import numpy as np; a=np.array([[2.,1.],[1.,3.]]); "
                "assert np.allclose(a @ np.linalg.inv(a), np.eye(2)); print('NumPy system CRT BLAS/LAPACK OK')"],
                env=clean_runtime_env(app / "python"), cwd=app, check=True, timeout=90)
    else:
        parser.error("choose --check-tree or --probe-python")


if __name__ == "__main__":
    main()
