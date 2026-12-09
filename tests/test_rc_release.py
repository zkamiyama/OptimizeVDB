import json
import shutil

import pytest

from scripts import rc_release as rc
from scripts import release_compliance as c
from test_release_compliance import fixture

TAG = "v0.1.0-rc.1"
SHA = "a" * 40


@pytest.mark.parametrize("tag", ["v0.1.0", "v0.1.0-rc.0", "v0.1.1-rc.1", "v0.1.0-rc.1/evil"])
def test_reject_non_rc_or_wrong_version(tag):
    with pytest.raises(RuntimeError):
        rc.validate_tag(tag, "0.1.0")


def test_approval_reused_for_unchanged_dependencies_not_wrong_tag(tmp_path, monkeypatch):
    root, policy, _, _ = fixture(tmp_path, monkeypatch)
    assert rc.approval_for(TAG, SHA, root) == policy
    assert rc.approval_for("v0.1.0-rc.2", "d" * 40, root) == policy
    (root / "pixi.toml").write_text('[workspace]\nversion = "0.1.1"\n')
    assert rc.approval_for("v0.1.1-rc.1", "e" * 40, root) == policy
    with pytest.raises(RuntimeError):
        rc.approval_for(TAG, SHA, root)


def test_windows_installer_report_bound_to_inventory(tmp_path, monkeypatch):
    root, policy, inventories, _ = fixture(tmp_path, monkeypatch)
    runner = "windows-2022"
    installer = root / "OptimizeVDB-0.1.0-rc.1-win64-setup.exe"
    installer.write_bytes(b"tested installer")
    record = inventories[runner]
    report = {"installer": installer.name, "release_tag": TAG, "staged_smoke": "passed",
              "installer_smoke": "passed", "runtime_provider": "source-sdk",
              "installer_provider": "inno", "python_runtime": "standalone",
              "vc_runtime_provider": "microsoft-system",
              "inventory_sha256": record["inventory_sha256"], **rc.record_file(installer)}
    rc.verify_installer_report(report, installer, TAG, runner, record, policy)
    report["runtime_provider"] = "legacy-pixi"
    with pytest.raises(RuntimeError, match="qualified cross"):
        rc.verify_installer_report(report, installer, TAG, runner, record, policy)
    report["runtime_provider"] = "source-sdk"
    report["inventory_sha256"] = "c" * 64
    with pytest.raises(RuntimeError, match="not bound"):
        rc.verify_installer_report(report, installer, TAG, runner, record, policy)
    installer.write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="Size/hash mismatch"):
        rc.verify_installer_report(report, installer, TAG, runner, record, policy)


def test_assemble_requires_all_assets_and_approved_source_bytes(tmp_path, monkeypatch):
    root, _, _, source = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(rc, "verify_checkout", lambda *args: None)
    monkeypatch.setattr(rc, "verify_evidence", lambda *args: None)
    directory = root / "rc-download"
    directory.mkdir()
    sources = root / "rc-reviewed-sources"
    sources.mkdir()
    shutil.copy2(source, sources / source.name)
    for runner in rc.SUFFIXES:
        names = rc.asset_names(TAG, runner)
        for name in names:
            (directory / name).write_bytes(name.encode())
        c.write(directory / f"manifest-{runner}.json", {
            "tag": TAG, "sha": SHA, "runner": runner,
            "policy_sha256": rc.sha256(root / c.POLICY),
            "files": {name: rc.record_file(directory / name) for name in names}})
    rc.assemble(TAG, SHA, directory, root)
    checksums = (directory / "SHA256SUMS.txt").read_text()
    assert "OptimizeVDB-0.1.0-rc.1-win64-setup.exe" in checksums
    assert source.name in checksums
    (directory / "SHA256SUMS.txt").unlink()
    (directory / source.name).unlink()
    (sources / source.name).write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="source hash mismatch"):
        rc.assemble(TAG, SHA, directory, root)
    (directory / "OptimizeVDB-0.1.0-rc.1-amd64.deb").write_text("tampered")
    with pytest.raises(RuntimeError, match="Size/hash mismatch"):
        rc.assemble(TAG, SHA, directory, root)

@pytest.mark.parametrize("version,existing,expected", [
    ("0.1.0", [], "v0.1.0-rc.1"),
    ("0.1.0", ["v0.1.0-rc.1", "v0.1.0-rc.4", "v0.2.0-rc.99",
               "v0.1.0-rc.0", "v0.1.0-rc.04"], "v0.1.0-rc.5"),
    ("0.1.1", ["v0.1.0", "v0.1.0-rc.8"], "v0.1.1-rc.1"),
])
def test_automatic_rc_numbering(version, existing, expected):
    from scripts.rc_version import next_rc_tag
    assert next_rc_tag(version, existing) == expected


@pytest.mark.parametrize("version,existing", [
    ("0.1.0", ["v0.1.0"]), ("0.01.0", []), ("0.1.0-rc.1", []),
])
def test_automatic_rc_rejects_stable_or_invalid_base(version, existing):
    from scripts.rc_version import next_rc_tag
    with pytest.raises(ValueError):
        next_rc_tag(version, existing)



def test_unix_source_manifest_is_bound_to_installer_inventory(tmp_path, monkeypatch):
    from scripts import native_bundle
    staged = tmp_path / "dist/OptimizeVDB/native-bundle.json"
    staged.parent.mkdir(parents=True)
    c.write(staged, {"key": "a" * 64})
    expected = c.digest(staged)
    inventory = {"files": {"native-bundle.json": {"sha256": expected}}}
    calls = []

    def verify(root, key, digest):
        calls.append((root, key, digest))

    monkeypatch.setattr(native_bundle, "verify_consumer", verify)
    assert rc.verified_unix_native_manifest(tmp_path, inventory) == expected
    assert calls == [(tmp_path / "build/qualified-native", "a" * 64, expected)]
    with pytest.raises(RuntimeError, match="Missing qualified native manifest"):
        rc.native_manifest_hash({"files": {}})
    staged.write_bytes(b"modified")
    with pytest.raises(RuntimeError, match="differs from installer inventory"):
        rc.verified_unix_native_manifest(tmp_path, inventory)
