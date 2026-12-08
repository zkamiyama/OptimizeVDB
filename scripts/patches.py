"""Apply the repository's ordered, checked Git patch stacks.

No custom patch algorithm, fuzzy fallback, dependency resolver or auto-merge.
The source pins remain in sdk/sources.json and renderer/cycles-pin.txt.
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PATCH_ROOT = ROOT / "patches"
MANIFEST = PATCH_ROOT / "manifest.toml"


def git(directory, *args, input=None, capture=False):
    return subprocess.run(
        ["git", "-C", str(directory), *map(str, args)],
        input=input, check=True, capture_output=capture,
    ).stdout


def configure_lf(directory):
    git(directory, "config", "--local", "core.autocrlf", "false")
    git(directory, "config", "--local", "core.eol", "lf")


def load_manifest():
    with MANIFEST.open("rb") as stream:
        data = tomllib.load(stream)
    records = [data[name] for name in ("openusd", "cycles", "cycles_sdk")]
    for name, port in data["ports"].items():
        if not re.fullmatch(r"[a-z0-9-]+", name) or not re.fullmatch(r"[0-9a-f]{40}", port["tree"]):
            raise RuntimeError(f"Invalid patched port: {name}")
        records.append(port)
    paths = [name for record in records for name in record["patches"]]
    actual = {p.relative_to(PATCH_ROOT).as_posix() for p in PATCH_ROOT.rglob("*.patch")}
    if len(set(paths)) != len(paths) or set(paths) != actual:
        raise RuntimeError("Patch manifest has duplicate, missing or unlisted patch files")
    return data


def apply_patch(directory, patch):
    """Git owns context validation, additions, removals and application."""
    # Patch bytes are LF in the repository; also accept a CRLF checkout.
    data = patch.read_bytes().replace(b"\r\n", b"\n")
    if Path(git(directory, "rev-parse", "--show-toplevel", capture=True).decode().strip()).resolve() != directory.resolve():
        raise RuntimeError(f"Patch target is not a standalone Git checkout: {directory}")
    print(f"Applying {patch.name} to {directory}", flush=True)
    git(directory, "apply", "--check", "--index", "--verbose", "-", input=data)
    git(directory, "apply", "--index", "--verbose", "-", input=data)


def apply_stack(directory, name):
    for patch in load_manifest()[name]["patches"]:
        apply_patch(directory, PATCH_ROOT / patch)


def input_files(*groups):
    """Exact patch inputs for native/cache fingerprints."""
    data = load_manifest()
    records = [data[name] for name in groups if name != "ports"]
    if "ports" in groups:
        records.extend(data["ports"].values())
    return [MANIFEST, Path(__file__).resolve(),
            *(PATCH_ROOT / name for record in records for name in record["patches"])]


def registry_baseline():
    pins = json.loads((ROOT / "sdk/sources.json").read_text(encoding="utf-8"))
    manifest = json.loads((ROOT / "sdk/vcpkg.json").read_text(encoding="utf-8"))
    baseline = manifest["builtin-baseline"]
    if pins["vcpkg"]["sha"] != baseline:
        raise RuntimeError("vcpkg source pin and builtin-baseline must be updated together")
    patched = load_manifest()["ports"]
    if any(item["name"] in patched for item in manifest.get("overrides", [])):
        raise RuntimeError("A patched port cannot silently override a separate version pin; update its baseline/tree")
    return baseline


def verify_port_tree(registry, baseline, name, expected):
    actual = git(registry, "rev-parse", f"{baseline}:ports/{name}", capture=True).decode().strip()
    if actual != expected:
        raise RuntimeError(
            f"Patched vcpkg port {name} changed at the selected baseline: "
            f"{expected} -> {actual}. Review/rebase or retire its patch and update manifest.toml."
        )
    return actual


def _retry_readonly_unlink(function, path, error):
    """Clear only Windows' read-only attribute on a generated regular file."""
    if function is not os.unlink or not isinstance(error, PermissionError) or getattr(error, "winerror", None) != 5:
        raise error
    info = os.lstat(path)
    attributes = info.st_file_attributes
    if (not stat.S_ISREG(info.st_mode)
            or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not attributes & stat.FILE_ATTRIBUTE_READONLY):
        raise error
    os.chmod(path, info.st_mode | stat.S_IWRITE)
    function(path)  # A second failure (e.g. an open handle or ACL) must propagate.


def remove_generated_tree(path):
    """Delete only caller-owned generated port trees, never a source checkout."""
    if os.name == "nt":
        shutil.rmtree(path, onexc=_retry_readonly_unlink)
    else:
        shutil.rmtree(path)


def prepare_ports(root, registry):
    baseline = registry_baseline()
    ports = load_manifest()["ports"]
    # Check every selected tree before materializing any overlay. Never allow
    # an old overlay to silently pin a port after a baseline upgrade.
    if git(registry, "rev-parse", "HEAD", capture=True).decode().strip() != baseline:
        raise RuntimeError("vcpkg checkout does not match the selected baseline")
    for name, port in ports.items():
        verify_port_tree(registry, baseline, name, port["tree"])
    overlay = root / "cross-ports"
    if overlay.exists():
        remove_generated_tree(overlay)
    overlay.mkdir(parents=True)
    for name, port in ports.items():
        dest = overlay / name
        dest.mkdir()
        archive = git(registry, "archive", "--format=tar", port["tree"], capture=True)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as stream:
            stream.extractall(dest, filter="data")
        # A private index lets all three upstreams use exactly the same
        # git apply --index path, including new files in an overlay port.
        git(dest, "init", "-q")
        configure_lf(dest)
        git(dest, "add", "-f", "-A")
        for patch in port["patches"]:
            apply_patch(dest, PATCH_ROOT / patch)
        remove_generated_tree(dest / ".git")
        if not (dest / "vcpkg.json").is_file():
            raise RuntimeError(f"Invalid patched port: {name}")
    return overlay


def checkout_for_check(directory, url, revision):
    directory.mkdir()
    git(directory, "init", "-q")
    configure_lf(directory)
    git(directory, "fetch", "--depth=1", url, revision)
    git(directory, "checkout", "--detach", "--force", revision)
    if git(directory, "rev-parse", "HEAD", capture=True).decode().strip() != revision:
        raise RuntimeError(f"Source pin mismatch: {directory}")


def check():
    """Early source-only compatibility check; no SDK, compiler or build."""
    pins = json.loads((ROOT / "sdk/sources.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="ovdb-patch-check-") as temp:
        root = Path(temp)
        usd, cycles, vcpkg = (root / name for name in ("openusd", "cycles", "vcpkg"))
        checkout_for_check(usd, pins["openusd"]["url"], pins["openusd"]["sha"])
        apply_stack(usd, "openusd")
        checkout_for_check(cycles, "https://github.com/blender/cycles.git",
                           (ROOT / "renderer/cycles-pin.txt").read_text().strip())
        apply_stack(cycles, "cycles")
        apply_stack(cycles, "cycles_sdk")
        # Exercise the exact patched upstream CMake policy before allocating
        # the cross SDK or compiling any dependencies. Configure twice to
        # catch cache overwrites and accumulating project flags.
        cmake_probe = ROOT / "tests/cmake/cycles-cross-flags"
        probe_build = root / "cycles-flag-probe"
        for _ in range(2):
            subprocess.run(["cmake", "-S", str(cmake_probe), "-B", str(probe_build),
                            f"-DCYCLES_SOURCE={cycles}"], check=True)
        checkout_for_check(vcpkg, pins["vcpkg"]["url"], registry_baseline())
        prepare_ports(root, vcpkg)
    print("OVDB_PATCH_STACKS_OK", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check",))
    parser.parse_args()
    check()
