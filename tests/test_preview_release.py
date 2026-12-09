from pathlib import Path
import hashlib
import json

import pytest

from scripts import preview_release as p


def report(name, runner):
    return {"installer": name, "bytes": 4,
            "sha256": hashlib.sha256(b"test").hexdigest(),
            "staged_smoke": "passed", "installer_smoke": "passed",
            "release_tag": None, "published": False,
            "installer_provider": p.RUNNERS[runner][1],
            "runtime_provider": "source-sdk" if runner == "windows-2022" else "qualified-bundle",
            "python_runtime": "standalone" if runner == "windows-2022" else "pyinstaller",
            "vc_runtime_provider": "microsoft-system"}


def test_draft_assembly_binds_all_three_installers(tmp_path):
    sha = "a" * 40
    incoming, out, notes = tmp_path / "incoming", tmp_path / "out", tmp_path / "notes.md"
    incoming.mkdir()
    for runner, (suffix, _) in p.RUNNERS.items():
        name = f"OptimizeVDB-0.1.0-{suffix}"
        (incoming / name).write_bytes(b"test")
        r = report(name, runner)
        proof = {"schema": 1, "runner": runner, "commit": sha,
                 "installer": name, "sha256": r["sha256"], "bytes": 4, "report": r}
        (incoming / f"preview-report-{runner}.json").write_text(json.dumps(proof))
    sums = p.assemble(incoming, out, sha, notes)
    assert sums.count("\n") == 3
    assert "DRAFT Release" in notes.read_text()
    assert {x.name for x in out.iterdir()} == {
        "OptimizeVDB-0.1.0-amd64.deb", "OptimizeVDB-0.1.0-arm64.pkg",
        "OptimizeVDB-0.1.0-win64-setup.exe", "SHA256SUMS"}
    bad = json.loads((incoming / "preview-report-windows-2022.json").read_text())
    bad["commit"] = "b" * 40
    (incoming / "preview-report-windows-2022.json").write_text(json.dumps(bad))
    with pytest.raises(RuntimeError, match="Mismatched technical preview commit"):
        p.assemble(incoming, tmp_path / "other", sha, tmp_path / "other.md")


def test_smoke_fail_not_accepted(tmp_path):
    name = "OptimizeVDB-0.1.0-amd64.deb"
    target = tmp_path / name
    target.write_bytes(b"test")
    r = report(name, "ubuntu-24.04")
    r["installer_smoke"] = "skipped"
    with pytest.raises(RuntimeError, match="Installer did not pass"):
        p.validate("ubuntu-24.04", r, target)
    r["installer_smoke"] = "passed"
    r["sha256"] = "b" * 64
    with pytest.raises(RuntimeError, match="Installer hash"):
        p.validate("ubuntu-24.04", r, target)
