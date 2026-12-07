"""Case-insensitive Clang VFS view of an already verified Microsoft SDK.

Only SDK include directories are mapped. The physical sysroot is unchanged,
and neither the overlay nor proprietary inputs are shipped to other runners.
"""
import json
from pathlib import Path


def header_overlay(root, versions):
    root = root.resolve(strict=True)
    includes = [
        root / "VC/Tools/MSVC" / versions["crt"] / "include",
        root / "Windows Kits/10/Include" / versions["windows_sdk"],
    ]

    def directory(path, ancestors):
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root) or resolved in ancestors:
            raise RuntimeError(f"SDK header directory escapes root or loops: {path}")
        if not resolved.is_dir():
            raise RuntimeError(f"Missing SDK include directory: {path}")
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
                raise RuntimeError(f"Ambiguous SDK header case: {entries}")
            entry = min(entries, key=lambda p: (p.is_symlink(), p.name))
            target = next(iter(targets))
            if not target.is_relative_to(root):
                raise RuntimeError(f"SDK header entry escapes root: {entry}")
            if entry.is_dir():
                contents.append(directory(entry, ancestors | {resolved}))
            elif entry.is_file():
                contents.append({"type": "file", "name": entry.name,
                                 "external-contents": str(target)})
            else:
                raise RuntimeError(f"Unsupported SDK header entry: {entry}")
        return {"type": "directory", "name": path.name, "contents": contents}

    roots = []
    for path in includes:
        tree = directory(path, set())
        tree["name"] = str(path)
        roots.append(tree)
    # External names ensure depfiles refer to real files on Linux, not
    # nonexistent paths with the spelling of the include directive.
    return (json.dumps({"version": 0, "case-sensitive": False,
                        "use-external-names": True, "roots": roots},
                       sort_keys=True, indent=2) + "\n").encode("utf-8")
