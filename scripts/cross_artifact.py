"""Cross-build artifact contract: immutable bytes, not just a successful link."""
from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath
import re
import tarfile

MARKER = "cross-manifest.json"
TARGET = "windows-x64"
STATUS = "compiled-awaiting-windows"
LAUNCHERS = ("OptimizeVDB.exe", "OptimizeVDB-cli.exe")
PROBES = ("usd-stage-probe.exe", "optimizevdb-roundtrip.exe", "ovdb-toolchain-probe.exe")
TOOLCHAIN_DLL = "ovdb-toolchain-dll.dll"
REGISTRY_DLL = "ovdb-usd-registry-probe.dll"
WORKERS = ("optimizevdb-worker.exe", "optimizevdb-render-worker.exe")
HEX = re.compile(r"[0-9a-f]{64}")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identity_key(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def inventory(root):
    files = {}
    names = set()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        require(not path.is_symlink(), f"Unexpected cross artifact symlink: {relative}")
        require(relative.casefold() not in names, f"Case-colliding cross artifact: {relative}")
        names.add(relative.casefold())
        require(path.suffix.casefold() not in {".lib", ".a", ".obj", ".o", ".pdb", ".exp"},
                f"Development-only file in runtime artifact: {relative}")
        if path.is_file() and relative != MARKER:
            files[relative] = digest(path)
    for relative in ("VC", "Windows Kits", "crt", "include", "sdk/include"):
        require(not (root / relative).exists(), f"Development SDK in artifact: {relative}")
    return files


def seal(root, identity, producer_sha):
    record = {"target": TARGET, "status": STATUS, "key": identity_key(identity),
              "identity": identity, "producer_sha": producer_sha, "files": inventory(root)}
    (root / MARKER).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def verify(root, source, key=None):
    record = json.loads((root / MARKER).read_text(encoding="utf-8"))
    require(record.get("target") == TARGET and record.get("status") == STATUS,
            "Wrong cross artifact target or status")
    require(record.get("key") == identity_key(record["identity"]), "Cross artifact identity mismatch")
    if key is not None:
        require(record["key"] == key, "Cross artifact key mismatch")
    require(record["identity"].get("source") == source, "Cross artifact source inputs differ")
    require(record.get("files") == inventory(root), "Cross artifact inventory mismatch")
    for folder, names in (("sdk", WORKERS), ("tests", (*PROBES, TOOLCHAIN_DLL, REGISTRY_DLL)), ("launchers", LAUNCHERS)):
        for name in names:
            require((root / folder / name).is_file(), f"Cross artifact lacks {name}")
    return record


def archive(root, output):
    with tarfile.open(output, "w") as stream:
        stream.add(root, arcname="cross-windows")
    return digest(output)


def extract(archive_path, root, expected_digest):
    require(HEX.fullmatch(expected_digest), "Expected SHA-256 from Linux producer")
    require(digest(archive_path) == expected_digest, "Cross archive hash mismatch")
    require(root.name == "cross-windows" and not root.exists(),
            "Refusing to replace an existing cross artifact")
    root.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    with tarfile.open(archive_path, "r") as stream:
        for member in stream.getmembers():
            parts = PurePosixPath(member.name).parts
            require(parts and parts[0] == "cross-windows" and ".." not in parts
                    and "\\" not in member.name and ":" not in member.name
                    and (member.isfile() or member.isdir()), "Unsafe cross archive member")
            key = member.name.rstrip("/").casefold()
            require(key not in seen, "Duplicate/case-colliding cross archive member")
            seen.add(key)
        stream.extractall(root.parent, filter="data")


def real_proof(report):
    return (report.get("renderer") == "hdCycles" and report.get("device", {}).get("backend") == "CPU"
            and report.get("volume_signal", 0) > .01 and report.get("lossless_max_abs", 1) < .005
            and report.get("world_spread", 1) < .005 and bool(report.get("live_scene_index")))


def verify_qualification(root, proof):
    require(proof.get("status") == "qualified" and proof.get("manifest_sha256") == digest(root / MARKER),
            "Cache is not bound to the Windows-qualified artifact")
    require(real_proof(proof.get("render", {})), "Cache has no real CPU render proof")
    require(proof["render"].get("toolchain_probe") == "passed", "Cache has no Windows DLL ABI proof")
    require(proof["render"].get("late_registry_probe") == "passed", "Cache has no late-loaded TfType registry proof")
    require(proof.get("installer", {}).get("installer_provider") == "inno" and
            proof["installer"].get("staged_smoke") == proof["installer"].get("installer_smoke") == "passed",
            "Cache has no installed Inno smoke proof")
