"""Debian runtime dependency calculation for the relocated ELF payload."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

# Driver selection stays with the OS. These are runtime/plugin requirements,
# including dlopen dependencies which need not appear in DT_NEEDED.
RUNTIME_PACKAGES = (
    "libgl1", "libegl1", "libopengl0",
    "libxkbcommon-x11-0", "libxcb-cursor0", "libxcb-xinerama0",
)


def system_env():
    env = os.environ.copy()
    for key in ("LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG", "LD_PRELOAD",
                "PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)
    env.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", LC_ALL="C")
    return env


def command(*args, cwd=None):
    return subprocess.run([str(x) for x in args], cwd=cwd, env=system_env(),
                          check=True, text=True, stdout=subprocess.PIPE).stdout


def dynamic_elf(path):
    if not path.is_file() or path.is_symlink():
        return False
    with path.open("rb") as f:
        header = f.read(20)
    if len(header) < 20 or header[:4] != b"\x7fELF" or header[5] not in (1, 2):
        return False
    return int.from_bytes(header[16:18], "little" if header[5] == 1 else "big") in (2, 3)


def elf_groups(payload):
    """Keep Python/Qt, native and renderer private libraries separate."""
    groups = {"app": [], "native": [], "renderer": []}
    for path in sorted(payload.rglob("*")):
        if dynamic_elf(path):
            top = path.relative_to(payload).parts[0]
            groups[top if top in ("native", "renderer") else "app"].append(path)
    return {name: files for name, files in groups.items() if files}


def private_dirs(files):
    return sorted({p.parent for p in files})


def missing_sonames(groups):
    """Check direct ELF dependencies including unversioned plugin libraries."""
    cache = command("ldconfig", "-p")
    system = set(re.findall(r"^\s*(\S+)\s+\(", cache, re.MULTILINE))
    missing = set()
    for files in groups.values():
        dirs = private_dirs(files)
        for path in files:
            dynamic = command("readelf", "-d", path)
            for soname in re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", dynamic):
                if soname not in system and not any((d / soname).is_file() for d in dirs):
                    missing.add(soname)
    return missing


def apt_provider(soname, multiarch):
    # Resolve only an exact library filename from the native distro's
    # standard library directories. Ambiguous providers require review.
    pattern = r"^(?:usr/)?lib/(?:" + re.escape(multiarch) + r"/)?" + re.escape(soname) + "$"
    result = subprocess.run(["apt-file", "search", "--regexp", pattern],
                            env=system_env(), text=True, capture_output=True)
    if result.returncode not in (0, 1):
        raise RuntimeError("apt-file search failed: " + result.stderr)
    providers = sorted({line.split(": ", 1)[0] for line in result.stdout.splitlines()
                        if ": " in line})
    if len(providers) != 1:
        raise RuntimeError(f"Cannot uniquely resolve {soname}: {providers}")
    return providers[0]


def prepare_build_dependencies(groups):
    """CI-only opt-in: install scanner prerequisites on the disposable runner."""
    command("sudo", "apt-get", "install", "-y", "--no-install-recommends", *RUNTIME_PACKAGES)
    missing = missing_sonames(groups)
    if missing:
        command("sudo", "apt-file", "update")
        multiarch = command("dpkg-architecture", "-qDEB_HOST_MULTIARCH").strip()
        packages = sorted({apt_provider(soname, multiarch) for soname in missing})
        command("sudo", "apt-get", "install", "-y", "--no-install-recommends", *packages)


def dependency_list(root, *, resolve_build_deps=False):
    """Return Depends using Debian symbols/shlibs data, not build-prefix paths."""
    root = root.resolve()
    payload = root / "opt/optimizevdb"
    groups = elf_groups(payload)
    if not groups:
        raise RuntimeError("No ELF binaries in Linux installer")
    if resolve_build_deps:
        prepare_build_dependencies(groups)
    missing = missing_sonames(groups)
    if missing:
        raise RuntimeError("Missing ELF libraries on Debian build host: " + ", ".join(sorted(missing)))
    work = root.parent.parent
    (work / "debian/control").write_text(
        "Source: optimizevdb\nSection: graphics\nPriority: optional\n"
        "Maintainer: OptimizeVDB contributors\n\nPackage: optimizevdb\n"
        "Architecture: any\nDescription: OpenVDB optimizer\n", encoding="utf-8")
    multiarch = command("dpkg-architecture", "-qDEB_HOST_MULTIARCH").strip()
    dependencies = set(RUNTIME_PACKAGES)
    for files in groups.values():
        args = ["dpkg-shlibdeps", "-O", "-S" + str(root), "-xoptimizevdb",
                *("-l" + str(d) for d in private_dirs(files)),
                "-l/usr/lib/" + multiarch,
                *("-e" + str(p) for p in files)]
        output = command(*args, cwd=work)
        for line in output.splitlines():
            if line.startswith("shlibs:Depends="):
                dependencies.update(d.strip() for d in line.split("=", 1)[1].split(",") if d.strip())
    if not any(re.match(r"libc6(?:\s|:|$)", dep) for dep in dependencies):
        raise RuntimeError("dpkg-shlibdeps did not report the glibc dependency")
    return ", ".join(sorted(dependencies))
