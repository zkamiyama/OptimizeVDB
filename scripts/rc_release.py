"""Fail-closed collection of tested RC installers and release evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tomllib
from urllib.parse import urlparse
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SUFFIXES = {
    "ubuntu-24.04": "amd64.deb",
    "windows-2022": "win64-setup.exe",
    "macos-15": "arm64.pkg",
}
HEX = re.compile(r"[0-9a-f]{64}")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_tag(tag, version):
    require(re.fullmatch(r"v" + re.escape(version) + r"-rc\.[1-9][0-9]*", tag),
            f"Expected v{version}-rc.N (N >= 1): {tag!r}")
    return tag[1:]


def approval_for(tag, sha, root=ROOT, raw=None):
    version = tomllib.loads((root / "pixi.toml").read_text(encoding="utf-8"))["workspace"]["version"]
    validate_tag(tag, version)
    require(re.fullmatch(r"[0-9a-f]{40}", sha), "Expected full candidate commit SHA")
    try:
        approval = json.loads(os.environ.get("RC_APPROVAL", "") if raw is None else raw)
    except ValueError as exc:
        raise RuntimeError("RC_APPROVAL repository variable must contain the reviewed release record") from exc
    require(isinstance(approval, dict), "Invalid RC_APPROVAL object")
    require(approval.get("tag") == tag and approval.get("sha") == sha,
            "Redistribution approval does not cover this exact tag and commit")
    review = urlparse(approval.get("review_url", ""))
    require(review.scheme == "https" and bool(review.netloc), "Missing review record HTTPS URL")
    locks = approval.get("locks", {})
    require(isinstance(locks, dict) and set(locks) == set(SUFFIXES), "Review must cover all three runners")
    for runner, record in locks.items():
        expected = {"app", "renderer", "python_runtime"} if runner == "windows-2022" else {"app", "renderer"}
        require(isinstance(record, dict) and set(record) == expected and
                all(isinstance(v, str) and HEX.fullmatch(v) for v in record.values()),
                f"Missing or invalid reviewed lock hashes: {runner}")
    python_lock = root / "packaging/python-runtime-win64.json"
    require(python_lock.is_file() and sha256(python_lock) == locks["windows-2022"]["python_runtime"],
            "Windows standalone Python runtime lock differs from redistribution review")
    compliance = root / "packaging" / "rc-compliance" / tag
    require((root / "LICENSE").is_file() and (root / "LICENSING.md").is_file(), "Project license files missing")
    require((compliance / "README.md").is_file() and (compliance / "README.md").stat().st_size > 0,
            f"Missing reviewed license/source compliance materials: {compliance}")
    return approval


def verify_checkout(sha, root=ROOT):
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    require(actual == sha, f"Checkout mismatch: {actual} != {sha}")


def verify_file(path, record):
    require(path.is_file() and path.stat().st_size > 0, f"Missing release asset: {path}")
    require(path.stat().st_size == record["bytes"] and sha256(path) == record["sha256"],
            f"Size/hash mismatch: {path}")


def record_file(path):
    return {"bytes": path.stat().st_size, "sha256": sha256(path)}


def verified_installer(root, tag, runner, approval):
    dist = root / "dist"
    report = json.loads((dist / "package-report.json").read_text(encoding="utf-8"))
    name = f"OptimizeVDB-{tag[1:]}-{SUFFIXES[runner]}"
    require(report.get("installer") == name and report.get("release_tag") == tag,
            "Installer name or RC version mismatch")
    require(report.get("staged_smoke") == report.get("installer_smoke") == "passed",
            "Installer has not passed both smoke tests")
    verify_file(dist / name, report)
    notices = dist / "OptimizeVDB" / "notices"
    for key, path, copied in (("app", root / "pixi.lock", notices / "pixi.lock"),
                               ("renderer", root / "renderer/pixi.lock", notices / "renderer-pixi.lock")):
        expected = approval["locks"][runner][key]
        require(path.is_file() and copied.is_file() and sha256(path) == sha256(copied) == expected,
                f"Resolved {runner} {key} lock differs from redistribution review")
    if runner == "windows-2022":
        python_lock = root / "packaging/python-runtime-win64.json"
        copied = notices / python_lock.name
        expected = approval["locks"][runner]["python_runtime"]
        require(report.get("installer_provider") == "inno" and report.get("python_runtime") == "standalone",
                "Windows RC must use the reviewed Inno/Python runtime")
        require(copied.is_file() and sha256(python_lock) == sha256(copied) == expected,
                "Windows Python runtime lock differs from redistribution review")
        manifest = json.loads((notices / "python-runtime-manifest.json").read_text(encoding="utf-8"))
        require(manifest.get("lock_sha256") == expected and bool(manifest.get("files")),
                "Missing standalone Python runtime inventory")
    render = json.loads((root / "render-smoke.json").read_text(encoding="utf-8"))
    require(render.get("renderer") == "hdCycles" and render.get("device", {}).get("backend") == "CPU" and
            render.get("volume_signal", 0) > 0.01 and render.get("lossless_max_abs", 1) < 0.005 and
            bool(render.get("live_scene_index")), "Missing real CPU render proof")
    return dist / name


def bundle(tag, sha, runner, root=ROOT):
    approval = approval_for(tag, sha, root)
    verify_checkout(sha, root)
    installer = verified_installer(root, tag, runner, approval)
    out = root / "rc-assets"
    out.mkdir(exist_ok=False)
    shutil.copy2(installer, out / installer.name)
    evidence = out / f"build-evidence-{runner}.zip"
    with zipfile.ZipFile(evidence, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in (root / "render-smoke.json", root / "dist/package-report.json"):
            archive.write(path, path.name)
        notices = root / "dist/OptimizeVDB/notices"
        for path in sorted(notices.rglob("*")):
            if path.is_file():
                archive.write(path, "notices/" + path.relative_to(notices).as_posix())
    if runner == "ubuntu-24.04":
        subprocess.run(["git", "archive", "--format=tar.gz", f"--prefix=OptimizeVDB-{tag}/",
                        "-o", str(out / "OptimizeVDB-source.tar.gz"), sha], cwd=root, check=True)
        source = root / "build/cycles-src"
        require((source / "src").is_dir(), "Patched Cycles source tree missing")
        pin = (root / "renderer/cycles-pin.txt").read_text(encoding="utf-8").strip()
        actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
        require(actual == pin, "Cycles source pin mismatch")
        with tarfile.open(out / "Cycles-patched-source.tar.gz", "w:gz") as archive:
            archive.add(source, arcname="cycles", filter=lambda info:
                        None if ".git" in Path(info.name).parts else info)
        compliance = root / "packaging/rc-compliance" / tag
        with zipfile.ZipFile(out / "redistribution-notices.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in (root / "LICENSE", root / "LICENSING.md"):
                archive.write(path, path.name)
            for path in sorted(compliance.rglob("*")):
                if path.is_file():
                    archive.write(path, "review/" + path.relative_to(compliance).as_posix())
    manifest = {"tag": tag, "sha": sha, "runner": runner,
                "files": {p.name: record_file(p) for p in sorted(out.iterdir())}}
    (out / f"manifest-{runner}.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def assemble(tag, sha, directory, root=ROOT):
    approval = approval_for(tag, sha, root)
    verify_checkout(sha, root)
    expected = set()
    for runner, suffix in SUFFIXES.items():
        manifest_name = f"manifest-{runner}.json"
        manifest = json.loads((directory / manifest_name).read_text(encoding="utf-8"))
        require((manifest.get("tag"), manifest.get("sha"), manifest.get("runner")) == (tag, sha, runner),
                "Mixed release candidates in downloaded artifacts")
        names = {f"OptimizeVDB-{tag[1:]}-{suffix}", f"build-evidence-{runner}.zip"}
        if runner == "ubuntu-24.04":
            names.update(("OptimizeVDB-source.tar.gz", "Cycles-patched-source.tar.gz", "redistribution-notices.zip"))
        require(set(manifest["files"]) == names, f"Unexpected assets from {runner}")
        for name in names:
            verify_file(directory / name, manifest["files"][name])
        expected.update(names | {manifest_name})
    require({p.name for p in directory.iterdir()} == expected, "Unexpected or missing downloaded files")
    (directory / "SHA256SUMS.txt").write_text(
        "".join(f"{sha256(directory / name)}  {name}\n" for name in sorted(expected)), encoding="utf-8")
    (directory.parent / "release-notes.md").write_text(
        f"# OptimizeVDB {tag}\n\nCandidate commit: `{sha}`\n\n"
        "CPU-only experimental prerelease. Core CI, real CPU rendering and installer smoke passed on "
        "Windows x64, Ubuntu 24.04 x64 and macOS ARM64. Windows and Linux installation tested; "
        "macOS pkg payload expansion tested, not a clean-machine GUI installer. Unsigned; not notarized. "
        "GPU rendering, production VDB/DCC compatibility and stable distribution are not certified.\n\n"
        f"Redistribution review: {approval['review_url']}\n\n"
        "See SHA256SUMS.txt, per-platform build evidence, license notices and source archives.\n",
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
