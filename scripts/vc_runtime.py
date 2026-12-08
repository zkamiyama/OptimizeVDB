"""Use a single Pixi-owned MSVC v14 runtime in each Windows renderer."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil

REQUIRED = {"msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"}


def is_vc_runtime(name):
    # vcomp is a separate OpenMP package, not part of vc14_runtime.
    return re.fullmatch(r"(?:msvcp|msvcr|vcruntime|concrt|vccorlib)140(?:_[a-z0-9_]+)?\.dll",
                        name.casefold()) is not None


def is_os_crt(name):
    name = name.casefold()
    return name == "ucrtbase.dll" or name.startswith(("api-ms-win-", "ext-ms-win-", "ext-ms-win32-"))


def file_version(path):
    import pefile

    image = pefile.PE(str(path), fast_load=True)
    try:
        if image.FILE_HEADER.Machine != 0x8664:
            raise RuntimeError(f"Expected x64 VC runtime: {path}")
        image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        info = getattr(image, "VS_FIXEDFILEINFO", [])
        if len(info) != 1:
            raise RuntimeError(f"Missing unique PE file version: {path}")
        ms, ls = info[0].FileVersionMS, info[0].FileVersionLS
        version = (ms >> 16, ms & 65535, ls >> 16, ls & 65535)
        if version[0] != 14:
            raise RuntimeError(f"Expected VC v14 runtime: {path}: {version}")
        return version
    finally:
        image.close()


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def package_record(prefix):
    records = [json.loads(p.read_text(encoding="utf-8"))
               for p in (prefix / "conda-meta").glob("vc14_runtime-*.json")]
    if len(records) != 1 or records[0].get("name") != "vc14_runtime":
        raise RuntimeError(f"Expected exactly one Pixi vc14_runtime package in {prefix}")
    return records[0]


def normalize_vc_runtime(staged, prefix, *, version_of=file_version):
    """Validate, then replace only CRT copies in a disposable build/staging tree.

    The canonical set is vc14_runtime in Library/bin. Reject private-prefix
    corruption, missing files and downgrades before modifying the output.
    Windows 10/11 and Server 2022 provide UCRT/API sets themselves.
    """
    staged, prefix = Path(staged), Path(prefix)
    record = package_record(prefix)
    owned = {p.replace("\\", "/").casefold() for p in record.get("files", [])}
    canonical = {}
    for path in sorted((prefix / "Library/bin").iterdir()):
        if path.is_file() and is_vc_runtime(path.name):
            name = path.name.casefold()
            if name in canonical:
                raise RuntimeError(f"Duplicate canonical VC runtime: {path}")
            if path.relative_to(prefix).as_posix().casefold() not in owned:
                raise RuntimeError(f"VC runtime not owned by vc14_runtime: {path}")
            canonical[name] = path
    if not REQUIRED <= canonical.keys():
        raise RuntimeError(f"Incomplete Pixi VC runtime: {sorted(REQUIRED - canonical.keys())}")
    files = {}
    for name, path in canonical.items():
        version = version_of(path)
        checksum = sha256(path)
        for directory in (prefix, prefix / "bin", prefix / "lib", prefix / "Library/lib"):
            if not directory.is_dir():
                continue
            for other in directory.iterdir():
                if other.is_file() and other.name.casefold() == name and sha256(other) != checksum:
                    raise RuntimeError(f"Conflicting Pixi VC runtime copies: {path}: {checksum}; "
                                       f"{other}: {sha256(other)}")
        files[name] = {"source": path.relative_to(prefix).as_posix(),
                       "version": list(version), "sha256": checksum, "replaced": []}
    remove = []
    for path in sorted(staged.rglob("*")):
        if not path.is_file():
            continue
        name = path.name.casefold()
        if is_os_crt(name):
            remove.append(path)
        elif is_vc_runtime(name):
            if name not in canonical:
                raise RuntimeError(f"Build VC runtime missing from Pixi vc14_runtime: {path}")
            old_version = version_of(path)
            if old_version > tuple(files[name]["version"]):
                raise RuntimeError(f"Refusing VC runtime downgrade: {path}: {old_version}; "
                                   f"{canonical[name]}: {files[name]['version']}. Update Pixi vc14_runtime.")
            files[name]["replaced"].append({"path": path.relative_to(staged).as_posix(),
                                             "version": list(old_version), "sha256": sha256(path)})
            remove.append(path)
    for path in remove:
        path.unlink()
    for name, path in canonical.items():
        target = staged / name
        shutil.copy2(path, target)
        if sha256(target) != files[name]["sha256"]:
            raise RuntimeError(f"Copied VC runtime hash mismatch: {target}")
    return {"package": {k: record.get(k) for k in ("name", "version", "build", "url", "license")},
            "files": files,
            "removed_os_crt": [p.relative_to(staged).as_posix() for p in remove if is_os_crt(p.name)]}
