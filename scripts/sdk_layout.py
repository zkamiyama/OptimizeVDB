"""Stage a Windows SDK runtime without rewriting USD's installed layout."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import shutil

from optimizevdb.sdk_runtime import MARKER

CORE = {"ar", "sdf", "usd", "usdGeom", "usdShade", "usdVol", "usdLux"}
SCHEMAS = CORE - {"ar", "sdf"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if digest(source) != digest(target):
            raise RuntimeError(f"SDK file collision: {source} and {target}")
    else:
        shutil.copy2(source, target)


def ignored(path):
    return (path.suffix.casefold() in {".pdb", ".lib", ".exp"} or
            "codegenTemplates" in path.parts or
            path.name.casefold() in {"cycles.exe", "cycles_precompute.exe"})


def copy_tree(source, target):
    if source.is_dir():
        for path in sorted(source.rglob("*")):
            if path.is_file() and not ignored(path.relative_to(source)):
                copy_file(path, target / path.relative_to(source))


def os_crt(name):
    return name == "ucrtbase.dll" or name.startswith(("api-ms-win-", "ext-ms-win-", "ext-ms-win32-"))


def native_python(name):
    return re.fullmatch(r"python(?:[0-9]+)?(?:_d)?\.dll", name) is not None


def stage_prefix(prefix, target):
    for dirname in ("bin", "lib"):
        directory = prefix / dirname
        if directory.is_dir():
            for path in sorted(directory.iterdir()):
                if path.is_file() and path.suffix.casefold() == ".dll":
                    if native_python(path.name.casefold()):
                        raise RuntimeError(f"Python DLL in C++ SDK: {path}")
                    if not os_crt(path.name.casefold()):
                        copy_file(path, target / dirname / path.name)
    for relative in ("bin/usd", "lib/usd", "plugin/usd"):
        copy_tree(prefix / relative, target / relative)


def within(base, relative, root):
    if Path(relative).is_absolute() or PureWindowsPath(relative).is_absolute() or PureWindowsPath(relative).drive:
        raise RuntimeError(f"Absolute USD plugin path: {relative}")
    path = (base / relative.replace("\\", "/")).resolve()
    if not path.is_relative_to(root.resolve()):
        raise RuntimeError(f"USD plugin path escapes SDK: {path}")
    return path


def manifest_data(path):
    return json.loads("\n".join(line for line in path.read_text(encoding="utf-8-sig").splitlines()
                                if not line.lstrip().startswith("#")))


def validate_usd(root):
    names = set()
    for manifest in sorted(root.rglob("plugInfo.json")):
        if "codegenTemplates" in manifest.parts:
            continue
        data = manifest_data(manifest)
        for relative in data.get("Includes", []):
            within(manifest.parent, relative, root)
        for plugin in data.get("Plugins", []):
            name = plugin.get("Name", "")
            base = within(manifest.parent, plugin.get("Root", "."), root)
            library = plugin.get("LibraryPath")
            if plugin.get("Type") == "library" and library:
                path = within(base, library, root)
                if not path.is_file():
                    raise RuntimeError(f"Missing USD plugin DLL: {path} ({name})")
            resource = plugin.get("ResourcePath")
            if resource:
                path = within(base, resource, root)
                if not path.is_dir():
                    raise RuntimeError(f"Missing USD plugin resources: {path} ({name})")
                if name in SCHEMAS and not (path / "generatedSchema.usda").is_file():
                    raise RuntimeError(f"Missing USD schema: {name}: {path}")
            elif name in SCHEMAS:
                raise RuntimeError(f"Missing USD schema resource path: {name}")
            if name in CORE and (plugin.get("Type") != "library" or not library):
                raise RuntimeError(f"Missing core USD library registration: {name}")
            names.add(name)
    if not CORE <= names:
        raise RuntimeError(f"Missing core USD plugins: {sorted(CORE - names)}")
    return sorted(names)


def validate_dlls(root):
    names = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.casefold() == ".dll":
            name = path.name.casefold()
            if native_python(name) or os_crt(name):
                raise RuntimeError(f"Unexpected runtime DLL: {path}")
            checksum = digest(path)
            if name in names and names[name][0] != checksum:
                raise RuntimeError(f"SDK DLL collision: {names[name][1]} and {path}")
            names[name] = (checksum, path)
    return names


def inventory(root):
    return {p.relative_to(root).as_posix(): digest(p) for p in sorted(root.rglob("*"))
            if p.is_file() and p.relative_to(root).as_posix() != MARKER}


def seal(root, metadata):
    record = dict(metadata, plugins=validate_usd(root), files=inventory(root))
    validate_dlls(root)
    (root / MARKER).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def verify(root):
    record = json.loads((root / MARKER).read_text(encoding="utf-8"))
    if record.get("files") != inventory(root):
        raise RuntimeError("SDK runtime inventory mismatch")
    validate_usd(root)
    validate_dlls(root)
    return record
