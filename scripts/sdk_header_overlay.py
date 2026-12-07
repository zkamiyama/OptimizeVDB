"""Case-insensitive Clang and LLD VFS views of a verified Microsoft SDK.

Only selected SDK include and target library directories are mapped. The
physical sysroot is unchanged; neither view nor proprietary inputs is shipped.
"""
import json
from pathlib import Path


def header_overlay(root, versions):
    root = root.resolve(strict=True)
    return _overlay(root, [
        root / "VC/Tools/MSVC" / versions["crt"] / "include",
        root / "Windows Kits/10/Include" / versions["windows_sdk"],
    ], "header")


def library_overlay(root, versions):
    """Mirror the pinned LLD x64 winsysroot library search paths, not host libs."""
    root = root.resolve(strict=True)
    vc = root / "VC/Tools/MSVC" / versions["crt"]
    sdk = root / "Windows Kits/10/Lib" / versions["windows_sdk"]
    libraries = [vc / "lib/x64", sdk / "ucrt/x64", sdk / "um/x64"]
    # LLD also searches these directories when the optional SDKs are present.
    for optional in (vc / "atlmfc/lib/x64", root / "DIA SDK/lib/amd64"):
        if optional.is_dir():
            libraries.append(optional)
    return _overlay(root, libraries, "library")


def _overlay(root, directories, kind):
    def directory(path, ancestors):
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root) or resolved in ancestors:
            raise RuntimeError(f"SDK {kind} directory escapes root or loops: {path}")
        if not resolved.is_dir():
            raise RuntimeError(f"Missing SDK {kind} directory: {path}")
        groups = {}
        for entry in sorted(path.iterdir(), key=lambda p: (p.name.casefold(), p.name)):
            if entry.is_symlink() and not entry.exists():
                # A broken SDK alias cannot be opened; never map it to a guess.
                continue
            groups.setdefault(entry.name.casefold(), []).append(entry)
        contents = []
        for entries in groups.values():
            # xwin creates case aliases as symlinks. Prefer the physical entry.
            # Distinct files/directories with the same folded name are ambiguous.
            targets = {entry.resolve(strict=True) for entry in entries}
            if len(targets) != 1:
                raise RuntimeError(f"Ambiguous SDK {kind} case: {entries}")
            entry = min(entries, key=lambda p: (p.is_symlink(), p.name))
            target = next(iter(targets))
            if not target.is_relative_to(root):
                raise RuntimeError(f"SDK {kind} entry escapes root: {entry}")
            if entry.is_dir():
                contents.append(directory(entry, ancestors | {resolved}))
            elif entry.is_file():
                contents.append({"type": "file", "name": entry.name,
                                 "external-contents": str(target)})
            else:
                raise RuntimeError(f"Unsupported SDK {kind} entry: {entry}")
        return {"type": "directory", "name": path.name, "contents": contents}

    roots = []
    for path in directories:
        tree = directory(path, set())
        tree["name"] = str(path)
        roots.append(tree)
    # External names ensure depfiles refer to real files on Linux, not
    # nonexistent paths with the spelling of the include directive.
    return (json.dumps({"version": 0, "case-sensitive": False,
                        "use-external-names": True, "roots": roots},
                       sort_keys=True, indent=2) + "\n").encode("utf-8")
