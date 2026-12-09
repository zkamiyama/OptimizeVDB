"""Fail-closed collection and publication of tested, reviewed RC installers."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tomllib
import zipfile

from scripts import release_compliance as compliance
from scripts import cross_artifact

ROOT = compliance.ROOT
SUFFIXES = {"ubuntu-24.04": "amd64.deb", "windows-2022": "win64-setup.exe", "macos-15": "arm64.pkg"}
require = compliance.require
sha256 = compliance.digest


def validate_tag(tag, version):
    require(re.fullmatch(r"v" + re.escape(version) + r"-rc\.[1-9][0-9]*", tag),
            f"Expected v{version}-rc.N (N >= 1): {tag!r}")
    return tag[1:]


def approval_for(tag, sha, root=ROOT, raw=None):
    version = tomllib.loads((root / "pixi.toml").read_text(encoding="utf-8"))["workspace"]["version"]
    validate_tag(tag, version)
    require(re.fullmatch(r"[0-9a-f]{40}", sha), "Expected full candidate commit SHA")
    # Reusable review of exact dependency inputs and actual per-platform
    # inventory, not a new approval for each application version or RC tag.
    return compliance.load_policy(root, raw)


def verify_checkout(sha, root=ROOT):
    actual = compliance.git(root, "rev-parse", "HEAD").strip()
    require(actual == sha, f"Checkout mismatch: {actual} != {sha}")


def verify_file(path, record):
    require(path.is_file() and path.stat().st_size > 0, f"Missing release asset: {path}")
    require(path.stat().st_size == record["bytes"] and sha256(path) == record["sha256"],
            f"Size/hash mismatch: {path}")


def record_file(path):
    return {"bytes": path.stat().st_size, "sha256": sha256(path)}


def proof_path(root, runner):
    return root / ("sdk-render-smoke.json" if runner == "windows-2022" else "render-smoke.json")


def verify_installer_report(report, installer, tag, runner, inventory, approval):
    require(report.get("installer") == f"OptimizeVDB-{tag[1:]}-{SUFFIXES[runner]}"
            and report.get("installer") == installer.name and report.get("release_tag") == tag,
            "Installer name or RC version mismatch")
    require(report.get("staged_smoke") == report.get("installer_smoke") == "passed",
            "Installer has not passed both smoke tests")
    verify_file(installer, report)
    compliance.validate_inventory(inventory, runner, approval)
    require(report.get("inventory_sha256") == inventory["inventory_sha256"],
            "Installer is not bound to the reviewed dependency inventory")
    if runner == "windows-2022":
        require(report.get("runtime_provider") == "source-sdk"
                and report.get("installer_provider") == "inno"
                and report.get("python_runtime") == "standalone"
                and report.get("vc_runtime_provider") == "microsoft-system",
                "Windows RC must use the qualified cross SDK/Inno/private Python and system VC runtime")
    else:
        require(report.get("runtime_provider") == "qualified-bundle"
                and report.get("python_runtime") == "pyinstaller",
                "Unix RC must use the qualified native bundle")


def verified_installer(root, tag, runner, approval, sha):
    dist = root / "dist"
    report = compliance.read(dist / "package-report.json")
    inventory_path = dist / "release-inventory.json"
    inventory = compliance.read(inventory_path)
    installer = dist / f"OptimizeVDB-{tag[1:]}-{SUFFIXES[runner]}"
    verify_installer_report(report, installer, tag, runner, inventory, approval)
    require(report.get("inventory_file_sha256") == sha256(inventory_path),
            "Installer inventory evidence was changed")
    notices = dist / "OptimizeVDB/notices"
    for original, copied in ((root / "pixi.lock", notices / "pixi.lock"),):
        require(original.is_file() and copied.is_file() and sha256(original) == sha256(copied),
                "Staged application lock differs")
    if runner == "windows-2022":
        from scripts.python_runtime import verify
        from scripts.system_vc import assert_no_redistributables, validate_prerequisite, MANIFEST
        assert_no_redistributables(dist / "OptimizeVDB")
        prerequisite = validate_prerequisite(compliance.read(notices / MANIFEST))
        require(dict(prerequisite, name="Microsoft VC14 runtime (system prerequisite)") ==
                inventory["review"]["components"]["runtime:vc14"],
                "System VC prerequisite differs from reviewed inventory")
        verify(dist / "OptimizeVDB/python")
        python_lock = root / "packaging/python-runtime-win64.json"
        require(sha256(python_lock) == sha256(notices / python_lock.name),
                "Staged Python runtime lock differs")
        manifest = compliance.read(notices / "python-runtime-manifest.json")
        require(manifest.get("lock_sha256") == sha256(python_lock) and bool(manifest.get("files")),
                "Missing exact standalone Python inventory")
        payload = root / "build/cross-windows"
        cross = payload / cross_artifact.MARKER
        require(compliance.read(cross)["producer_sha"] == sha
                and sha256(cross) == sha256(notices / "cross-build" / cross_artifact.MARKER),
                "Windows RC must use this candidate's cross artifact")
        qualification = compliance.read(root / "build/cross-qualified.json")
        cross_artifact.verify_qualification(payload, qualification)
        require(qualification["installer"] == report
                and qualification["render"] == compliance.read(proof_path(root, runner)),
                "Windows target proof does not cover this installer")
        compliance.verify_cycles(runner, root / "rc-cross-source", sha, approval, cross)
    else:
        require(sha256(root / "renderer/pixi.lock") == sha256(notices / "renderer-pixi.lock"),
                "Staged renderer lock differs")
    render = compliance.read(proof_path(root, runner))
    require(render.get("renderer") == "hdCycles" and render.get("device", {}).get("backend") == "CPU"
            and render.get("volume_signal", 0) > .01 and render.get("lossless_max_abs", 1) < .005
            and bool(render.get("live_scene_index")), "Missing real CPU render proof")
    for name, digest in approval["materials"].items():
        require(sha256(notices / "reviewed" / compliance.relative_path(name)) == digest,
                f"Reviewed material missing or changed in installer: {name}")
    require(sha256(notices / "reviewed-policy.json") == sha256(root / compliance.POLICY),
            "Installer review policy differs")
    sbom = compliance.read(notices / "SBOM.spdx.json")
    require(sbom["documentNamespace"].endswith(f"/{sha}/{runner}"), "SBOM candidate mismatch")
    return installer


def source_names(runner):
    return {f"source-cycles-{runner}.tar.gz", f"source-cycles-{runner}.json"}


def asset_names(tag, runner):
    names = {f"OptimizeVDB-{tag[1:]}-{SUFFIXES[runner]}",
             f"build-evidence-{runner}.zip", f"SBOM-{runner}.spdx.json"} | source_names(runner)
    if runner == "ubuntu-24.04":
        names |= {"OptimizeVDB-source.tar.gz", "redistribution-notices.zip"}
    return names


def native_manifest_hash(inventory):
    marker = inventory["files"].get("native-bundle.json", {})
    value = marker.get("sha256")
    require(isinstance(value, str) and compliance.HEX.fullmatch(value),
            "Missing qualified native manifest in installer inventory")
    return value


def verified_unix_native_manifest(root, inventory):
    from scripts import native_bundle
    expected = native_manifest_hash(inventory)
    staged = root / "dist/OptimizeVDB" / native_bundle.MARKER
    require(staged.is_file() and sha256(staged) == expected,
            "Staged qualified native manifest differs from installer inventory")
    manifest = compliance.read(staged)
    # This validates the actual cached runtime, real-render proof, full input
    # key (including patches, generated source and dependency locks), and
    # manifest bytes; no rebuilding or weaker qualification for cache hits.
    native_bundle.verify_consumer(root / "build/qualified-native", manifest["key"], expected)
    return expected


def bundle(tag, sha, runner, root=ROOT):
    approval = approval_for(tag, sha, root)
    verify_checkout(sha, root)
    installer = verified_installer(root, tag, runner, approval, sha)
    out = root / "rc-assets"
    out.mkdir(exist_ok=False)
    shutil.copy2(installer, out / installer.name)
    if runner == "windows-2022":
        for name in source_names(runner):
            shutil.copy2(root / "rc-cross-source" / name, out / name)
    else:
        inventory = compliance.read(root / "dist/release-inventory.json")
        native_hash = verified_unix_native_manifest(root, inventory)
        compliance.cycles_source(runner, out, root, native_manifest_sha256=native_hash)
        compliance.verify_cycles(runner, out, sha, approval, native_manifest_sha256=native_hash)

    notices = root / "dist/OptimizeVDB/notices"
    shutil.copy2(notices / "SBOM.spdx.json", out / f"SBOM-{runner}.spdx.json")
    with zipfile.ZipFile(out / f"build-evidence-{runner}.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in (proof_path(root, runner), root / "dist/package-report.json", root / "dist/release-inventory.json"):
            archive.write(path, path.name)
        if runner == "windows-2022":
            archive.write(root / "build/cross-qualified.json", "cross-qualified.json")
        for path in sorted(notices.rglob("*")):
            if path.is_file():
                archive.write(path, "notices/" + path.relative_to(notices).as_posix())
    if runner == "ubuntu-24.04":
        subprocess.run(["git", "archive", "--format=tar.gz", f"--prefix=OptimizeVDB-{tag}/",
                        "-o", str(out / "OptimizeVDB-source.tar.gz"), sha], cwd=root, check=True)
        with zipfile.ZipFile(out / "redistribution-notices.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in (root / "LICENSE", root / "LICENSING.md", root / compliance.POLICY):
                archive.write(path, path.name)
            for name in sorted(approval["materials"]):
                archive.write(root / compliance.MATERIALS / compliance.relative_path(name), "review/" + name)
    require({p.name for p in out.iterdir()} == asset_names(tag, runner), "Incomplete RC assets")
    manifest = {"tag": tag, "sha": sha, "runner": runner, "policy_sha256": sha256(root / compliance.POLICY),
                "files": {p.name: record_file(p) for p in sorted(out.iterdir())}}
    compliance.write(out / f"manifest-{runner}.json", manifest)


def verify_evidence(tag, sha, runner, directory, approval, root):
    with zipfile.ZipFile(directory / f"build-evidence-{runner}.zip") as archive:
        report = json.loads(archive.read("package-report.json"))
        inv_bytes = archive.read("release-inventory.json")
        inventory = json.loads(inv_bytes)
        installer = directory / f"OptimizeVDB-{tag[1:]}-{SUFFIXES[runner]}"
        verify_installer_report(report, installer, tag, runner, inventory, approval)
        require(hashlib.sha256(inv_bytes).hexdigest() == report["inventory_file_sha256"],
                "Downloaded inventory hash mismatch")
        require(hashlib.sha256(archive.read("notices/reviewed-policy.json")).hexdigest()
                == sha256(root / compliance.POLICY), "Downloaded policy mismatch")
        for name, digest in approval["materials"].items():
            require(hashlib.sha256(archive.read("notices/reviewed/" + name)).hexdigest() == digest,
                    f"Missing or changed release notice: {name}")
        require(archive.read("notices/SBOM.spdx.json") ==
                (directory / f"SBOM-{runner}.spdx.json").read_bytes(), "SBOM evidence mismatch")
        render = json.loads(archive.read(proof_path(root, runner).name))
        require(render.get("renderer") == "hdCycles" and render.get("device", {}).get("backend") == "CPU"
                and render.get("volume_signal", 0) > .01 and render.get("lossless_max_abs", 1) < .005
                and bool(render.get("live_scene_index")), "Downloaded CPU render proof missing")
        cross_hash = None
        if runner == "windows-2022":
            cross = archive.read("notices/cross-build/cross-manifest.json")
            cross_hash = hashlib.sha256(cross).hexdigest()
            q = json.loads(archive.read("cross-qualified.json"))
            require(json.loads(cross)["producer_sha"] == sha and q["status"] == "qualified"
                    and q["manifest_sha256"] == cross_hash and q["installer"] == report
                    and q["render"] == render and cross_artifact.real_proof(render)
                    and render.get("toolchain_probe") == "passed"
                    and render.get("late_registry_probe") == "passed",
                    "Downloaded Windows cross qualification mismatch")
        native_hash = None if runner == "windows-2022" else native_manifest_hash(inventory)
        compliance.verify_cycles(runner, directory, sha, approval, cross_hash,
                                 native_manifest_sha256=native_hash)


def assemble(tag, sha, directory, root=ROOT, source_directory=None):
    approval = approval_for(tag, sha, root)
    verify_checkout(sha, root)
    expected = set()
    for runner in SUFFIXES:
        manifest_name = f"manifest-{runner}.json"
        manifest = compliance.read(directory / manifest_name)
        require((manifest.get("tag"), manifest.get("sha"), manifest.get("runner")) == (tag, sha, runner)
                and manifest.get("policy_sha256") == sha256(root / compliance.POLICY),
                "Mixed release candidates or policies in downloaded artifacts")
        names = asset_names(tag, runner)
        require(set(manifest["files"]) == names, f"Unexpected assets from {runner}")
        for name in names:
            verify_file(directory / name, manifest["files"][name])
        verify_evidence(tag, sha, runner, directory, approval, root)
        expected.update(names | {manifest_name})
    require({p.name for p in directory.iterdir()} == expected, "Unexpected or missing downloaded files")
    source_directory = source_directory or root / "rc-reviewed-sources"
    compliance.verify_sources(approval, source_directory)
    for path in sorted(source_directory.iterdir()):
        require(path.name not in expected, "Reviewed source asset name collision")
        shutil.copy2(path, directory / path.name)
        expected.add(path.name)
    (directory / "SHA256SUMS.txt").write_text(
        "".join(f"{sha256(directory / name)}  {name}\n" for name in sorted(expected)), encoding="utf-8")
    (directory.parent / "release-notes.md").write_text(
        f"# OptimizeVDB {tag}\n\nCandidate commit: `{sha}`\n\n"
        "CPU-only experimental prerelease. Core CI, real CPU rendering and installer smoke passed on "
        "Windows x64, Ubuntu 24.04 x64 and macOS ARM64. Windows and Linux installation tested; "
        "macOS pkg payload expansion tested, not a clean-machine GUI installer. Unsigned; not notarized. "
        "GPU rendering, production VDB/DCC compatibility and stable distribution are not certified.\n\n"
        f"Redistribution review: {approval['review_url']}\n\n"
        "See SHA256SUMS.txt, the platform SPDX SBOMs and build evidence, redistribution-notices.zip, "
        "OptimizeVDB-source.tar.gz and the platform-specific patched Cycles and reviewed corresponding "
        "source archives. Replacement/relinking instructions are included in the reviewed notices.\n",
        encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("preflight", "bundle", "assemble"))
    parser.add_argument("--tag", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--runner", choices=SUFFIXES)
    parser.add_argument("--directory", type=Path, default=ROOT / "rc-download")
    args = parser.parse_args()
    if args.mode == "preflight":
        approval_for(args.tag, args.sha)
        verify_checkout(args.sha)
    elif args.mode == "bundle":
        require(args.runner, "--runner required")
        bundle(args.tag, args.sha, args.runner)
    else:
        assemble(args.tag, args.sha, args.directory)


if __name__ == "__main__":
    main()
