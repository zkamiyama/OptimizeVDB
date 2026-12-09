"""Package CI-verified installers into an owner-only draft GitHub Release.

A technical preview does NOT certify third-party redistribution. Never publish
these assets publicly until the independent source-and-license gate passes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil

RUNNERS = {
    "ubuntu-24.04": ("amd64.deb", "deb"),
    "macos-15": ("arm64.pkg", "pkgbuild"),
    "windows-2022": ("win64-setup.exe", "inno"),
}


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def hash_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def validate(runner, report, installer, inventory=None):
    require(runner in RUNNERS, f"Unsupported target: {runner}")
    suffix, provider = RUNNERS[runner]
    name = report.get("installer")
    require(isinstance(name, str) and Path(name).name == name
            and name.startswith("OptimizeVDB-") and name.endswith("-" + suffix),
            f"Unexpected installer: {name}")
    require(report.get("installer_provider") == provider, "Unexpected installer provider")
    require(report.get("staged_smoke") == report.get("installer_smoke") == "passed",
            "Installer did not pass staged AND installed smoke")
    require(report.get("release_tag") is None and report.get("published") is False,
            "Technical preview must use a qualified development package")
    require(installer.is_file() and not installer.is_symlink(), "Missing verified installer")
    require(installer.stat().st_size == report.get("bytes")
            and hash_file(installer) == report.get("sha256"),
            "Installer hash or byte count does not match the successful CI report")
    if inventory is not None:
        from scripts import release_compliance as c
        record = read(inventory)
        require(record.get("inventory_sha256") == report.get("inventory_sha256")
                and c.canonical_digest(record["review"]) == record["inventory_sha256"]
                and hash_file(inventory) == report.get("inventory_file_sha256"),
                "Redistribution inventory does not match the smoke-tested package")
    if runner == "windows-2022":
        require(report.get("vc_runtime_provider") == "microsoft-system"
                and report.get("runtime_provider") == "source-sdk"
                and report.get("python_runtime") == "standalone",
                "Windows package is not the qualified system-VC/standalone-Python installer")
    return name


def export(runner, dist, out, commit):
    """Runs on the original packaging runner after the real installer smoke."""
    report_file = dist / "package-report.json"
    report = read(report_file)
    name = validate(runner, report, dist / report["installer"], dist / "release-inventory.json")
    require(len(commit) == 40 and all(ch in "0123456789abcdef" for ch in commit),
            "Expected immutable Git commit SHA")
    out.mkdir(parents=True, exist_ok=False)
    shutil.copy2(dist / name, out / name)
    proof = {"schema": 1, "runner": runner, "commit": commit,
             "installer": name, "sha256": report["sha256"],
             "bytes": report["bytes"], "report": report}
    (out / f"preview-report-{runner}.json").write_text(
        json.dumps(proof, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return proof


def assemble(directory, output, commit, notes):
    """Verify independent CI reports again after GitHub artifact transfer."""
    require(len(commit) == 40 and all(ch in "0123456789abcdef" for ch in commit),
            "Expected full immutable Git commit SHA")
    expected = set()
    proofs = {}
    for runner in RUNNERS:
        proof_name = f"preview-report-{runner}.json"
        proof_path = directory / proof_name
        require(proof_path.is_file() and not proof_path.is_symlink(),
                "Missing technical installer proof for " + runner)
        proof = read(proof_path)
        require(proof.get("schema") == 1 and proof.get("runner") == runner
                and proof.get("commit") == commit, "Mismatched technical preview commit")
        report = proof["report"]
        name = validate(runner, report, directory / proof["installer"])
        require(proof["installer"] == name and proof["sha256"] == report["sha256"]
                and proof["bytes"] == report["bytes"], "Transferred proof mismatch")
        expected.update({name, proof_name})
        proofs[runner] = proof
    require({p.name for p in directory.iterdir()} == expected,
            "Extra/missing files in technical preview artifact transfer")
    output.mkdir(parents=True, exist_ok=False)
    for runner, proof in proofs.items():
        shutil.copy2(directory / proof["installer"], output / proof["installer"])
    checksums = "".join(
        f"{proofs[runner]['sha256']}  {proofs[runner]['installer']}\n"
        for runner in sorted(proofs)
    )
    (output / "SHA256SUMS").write_text(checksums, encoding="utf-8")
    notes.write_text(
        "# OptimizeVDB — owner-only technical preview\n\n"
        f"Commit: {commit}\n\n"
        "**This is a DRAFT Release, not a public redistribution or cleared RC.** "
        "The three native installers passed CI, package smoke tests and relevant "
        "target execution tests; third-party corresponding-source/notice review "
        "is not yet complete. The project owner may download these private draft "
        "assets to perform real-machine testing. Do not publish or redistribute "
        "them until the redistribution audit is complete.\n\n"
        "The Windows Setup installs the official Microsoft VC++ x64 runtime "
        "only when required. The macOS PKG is unsigned and not notarized.\n\n"
        "The files are unchanged from the successful packaging jobs and "
        "SHA256SUMS is derived from their individually verified reports.\n",
        encoding="utf-8",
    )
    return checksums


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    e = commands.add_parser("export")
    e.add_argument("--runner", choices=RUNNERS, required=True)
    e.add_argument("--dist", type=Path, default=Path("dist"))
    e.add_argument("--out", type=Path, default=Path("preview-out"))
    e.add_argument("--sha", required=True)
    a = commands.add_parser("assemble")
    a.add_argument("--directory", type=Path, default=Path("preview-download"))
    a.add_argument("--out", type=Path, default=Path("preview-assets"))
    a.add_argument("--notes", type=Path, default=Path("preview-notes.md"))
    a.add_argument("--sha", required=True)
    args = parser.parse_args()
    if args.command == "export":
        export(args.runner, args.dist, args.out, args.sha)
    else:
        assemble(args.directory, args.out, args.sha, args.notes)


if __name__ == "__main__":
    main()
