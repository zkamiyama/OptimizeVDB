"""Resolve a Windows x64 worker's PE imports in its own private runtime.

Unlike CMake's host-dependent, per-DLL search, every module in a worker
uses one case-insensitive DLL namespace. Never consult ambient PATH.
"""
from __future__ import annotations

from collections import defaultdict, deque
import hashlib
from pathlib import Path
import re


def read_imports(path):
    import pefile

    image = pefile.PE(str(path), fast_load=True)
    try:
        if image.FILE_HEADER.Machine != 0x8664:
            raise RuntimeError(f"Expected Windows x64 PE: {path}")
        image.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
        ])
        return [entry.dll.decode("ascii") for entry in
                getattr(image, "DIRECTORY_ENTRY_IMPORT", [])]
    finally:
        image.close()


def windows_system_file(path):
    """Accept OS-owned System32 DLLs, not arbitrary third-party DLLs."""
    import pefile

    image = pefile.PE(str(path), fast_load=True)
    try:
        image.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"],
        ])
        for group in getattr(image, "FileInfo", []):
            for info in group if isinstance(group, list) else [group]:
                for table in getattr(info, "StringTable", []):
                    product = table.entries.get(b"ProductName", b"").lower()
                    if b"windows" in product and b"operating system" in product:
                        return True
        return False
    finally:
        image.close()


def must_be_private(name):
    # VC redistributables are not guaranteed to be installed with Windows.
    return (name == "zlib.dll" or
            re.fullmatch(r"(?:msvcp|msvcr|vcruntime|concrt|vcomp)1\d\d[^/\\]*\.dll",
                         name) is not None)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def resolve_dependencies(executable, staged, prefix, system32, *,
                         imports=read_imports, is_system=windows_system_file):
    """Return private DLLs and system imports for one relocated worker.

    All already-staged DLLs, including dynamically loaded USD/hdCycles
    plugins, are roots. Duplicate private DLLs must be byte-identical.
    System32 is considered only when no private candidate exists and the
    file identifies as a Windows OS component. API-set contracts are virtual.
    """
    private = defaultdict(list)
    staged_dlls = sorted(p for p in staged.rglob("*")
                         if p.is_file() and p.suffix.lower() == ".dll")
    for path in staged_dlls:
        private[path.name.casefold()].append(path)
    for directory in (prefix / "Library/bin", prefix, prefix / "bin",
                      prefix / "lib", prefix / "Library/lib"):
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if path.is_file() and path.suffix.lower() == ".dll":
                private[path.name.casefold()].append(path)
    system = {p.name.casefold(): p for p in system32.iterdir()
              if p.is_file() and p.suffix.lower() in (".dll", ".drv")}
    chosen = {}
    os_imports = set()
    visited = set()
    queue = deque([executable, *staged_dlls])
    while queue:
        consumer = queue.popleft()
        if consumer in visited:
            continue
        visited.add(consumer)
        for imported in imports(consumer):
            name = imported.casefold()
            if name.startswith(("api-ms-win-", "ext-ms-win-", "ext-ms-win32-")):
                continue
            if name in chosen or name in os_imports:
                continue
            # Windows 10/11 supply UCRT; do not deploy an SDK/prefix copy.
            candidates = [] if name == "ucrtbase.dll" else list(dict.fromkeys(private.get(name, [])))
            if candidates:
                if len(candidates) > 1:
                    hashes = {digest(p) for p in candidates}
                    if len(hashes) != 1:
                        raise RuntimeError(
                            f"Conflicting private DLL {name} required by {consumer}: "
                            + "; ".join(map(str, candidates)))
                chosen[name] = candidates[0]
                queue.append(candidates[0])
            elif not must_be_private(name) and name in system and is_system(system[name]):
                os_imports.add(name)
            else:
                raise RuntimeError(
                    f"Unresolved private/Windows DLL {imported} required by {consumer}; "
                    f"worker prefix: {prefix}; System32 candidate: {system.get(name)}")
    return chosen, os_imports
