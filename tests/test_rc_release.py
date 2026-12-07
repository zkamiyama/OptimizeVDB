import json
from pathlib import Path

import pytest

from scripts import rc_release as rc

TAG = "v0.1.0-rc.1"
SHA = "a" * 40


def fixture(tmp_path):
    root = tmp_path
    (root / "pixi.toml").write_text('[workspace]\nversion = "0.1.0"\n')
    for name in ("LICENSE", "LICENSING.md"):
        (root / name).write_text("license")
    review = root / "packaging/rc-compliance" / TAG
    review.mkdir(parents=True)
    (review / "README.md").write_text("reviewed materials")
    approval = {"tag": TAG, "sha": SHA, "review_url": "https://example.org/review",
                "locks": {r: {"app": "b" * 64, "renderer": "c" * 64} for r in rc.SUFFIXES}}
    python_lock = root / "packaging/python-runtime-win64.json"
    python_lock.write_text("{}")
    approval["locks"]["windows-2022"]["python_runtime"] = rc.sha256(python_lock)
    return root, approval


@pytest.mark.parametrize("tag", ["v0.1.0", "v0.1.0-rc.0", "v0.1.1-rc.1", "v0.1.0-rc.1/evil"])
def test_reject_non_rc_or_wrong_version(tag):
    with pytest.raises(RuntimeError):
        rc.validate_tag(tag, "0.1.0")


def test_approval_exact_candidate_and_all_platforms(tmp_path):
    root, approval = fixture(tmp_path)
    assert rc.approval_for(TAG, SHA, root, json.dumps(approval)) == approval
    with pytest.raises(RuntimeError, match="exact tag and commit"):
        rc.approval_for(TAG, "d" * 40, root, json.dumps(approval))
    del approval["locks"]["windows-2022"]
    with pytest.raises(RuntimeError, match="all three runners"):
        rc.approval_for(TAG, SHA, root, json.dumps(approval))


def test_review_material_required(tmp_path):
    root, approval = fixture(tmp_path)
    (root / "packaging/rc-compliance" / TAG / "README.md").unlink()
    with pytest.raises(RuntimeError, match="compliance materials"):
        rc.approval_for(TAG, SHA, root, json.dumps(approval))


def test_installer_and_reviewed_lock_gate(tmp_path):
    root, approval = fixture(tmp_path)
    notices = root / "dist/OptimizeVDB/notices"
    notices.mkdir(parents=True)
    (root / "renderer").mkdir()
    for key, original, copied in (("app", root / "pixi.lock", notices / "pixi.lock"),
                                  ("renderer", root / "renderer/pixi.lock", notices / "renderer-pixi.lock")):
        original.write_text(key)
        copied.write_text(key)
        approval["locks"]["windows-2022"][key] = rc.sha256(original)
    installer = root / "dist/OptimizeVDB-0.1.0-rc.1-win64-setup.exe"
    installer.write_bytes(b"tested installer")
    python_lock = root / "packaging/python-runtime-win64.json"
    (notices / python_lock.name).write_bytes(python_lock.read_bytes())
    (notices / "python-runtime-manifest.json").write_text(json.dumps({
        "lock_sha256": rc.sha256(python_lock), "files": {"python.exe": "test"}}))
    report = {"installer": installer.name, "release_tag": TAG, "staged_smoke": "passed",
              "installer_smoke": "passed", "installer_provider": "inno", "python_runtime": "standalone",
              **rc.record_file(installer)}
    (root / "dist/package-report.json").write_text(json.dumps(report))
    (root / "render-smoke.json").write_text(json.dumps({"renderer": "hdCycles", "device": {"backend": "CPU"},
        "volume_signal": 0.2, "lossless_max_abs": 0.0, "live_scene_index": {"initial_field_loads": 1}}))
    assert rc.verified_installer(root, TAG, "windows-2022", approval) == installer
    (root / "pixi.lock").write_text("changed")
    with pytest.raises(RuntimeError, match="lock differs"):
        rc.verified_installer(root, TAG, "windows-2022", approval)
    installer.write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="Size/hash mismatch"):
        rc.verified_installer(root, TAG, "windows-2022", approval)


def test_assemble_requires_every_platform_and_hash(monkeypatch, tmp_path):
    root, approval = fixture(tmp_path)
    monkeypatch.setenv("RC_APPROVAL", json.dumps(approval))
    monkeypatch.setattr(rc, "verify_checkout", lambda *args: None)
    directory = root / "rc-download"
    directory.mkdir()
    for runner, suffix in rc.SUFFIXES.items():
        names = {f"OptimizeVDB-{TAG[1:]}-{suffix}", f"build-evidence-{runner}.zip"}
        if runner == "ubuntu-24.04":
            names.update(("OptimizeVDB-source.tar.gz", "Cycles-patched-source.tar.gz", "redistribution-notices.zip"))
        for name in names:
            (directory / name).write_bytes(name.encode())
        (directory / f"manifest-{runner}.json").write_text(json.dumps({"tag": TAG, "sha": SHA, "runner": runner,
            "files": {name: rc.record_file(directory / name) for name in names}}))
    rc.assemble(TAG, SHA, directory, root)
    assert "OptimizeVDB-0.1.0-rc.1-win64-setup.exe" in (directory / "SHA256SUMS.txt").read_text()
    (directory / "SHA256SUMS.txt").unlink()
    (directory / "OptimizeVDB-0.1.0-rc.1-amd64.deb").write_text("tampered")
    with pytest.raises(RuntimeError, match="Size/hash mismatch"):
        rc.assemble(TAG, SHA, directory, root)
