import json
from pathlib import Path
import subprocess
import tarfile
import zipfile

import pytest

from scripts import release_compliance as c


def fixture(tmp_path, monkeypatch):
    root = tmp_path
    monkeypatch.setattr(c, "inputs", lambda root: {"deps": "pinned"})
    material = root / c.MATERIALS
    material.mkdir(parents=True)
    (material / "README.md").write_text("Reviewed source/replacement instructions", encoding="utf-8")
    (material / "LICENSE.txt").write_text("Test license", encoding="utf-8")
    source = root / "source-reviewed-qt.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("source.txt", "test source")
    sources = {source.name: {"url": "https://example.org/source.zip", "sha256": c.digest(source)}}
    policy = {"schema": 2, "review_url": "https://example.org/review",
              "inputs_sha256": c.canonical_digest(c.inputs(root)),
              "materials": {p.name: c.digest(p) for p in material.iterdir()},
              "sources": sources, "platforms": {}}
    inventories = {}
    for runner in c.RUNNERS:
        components = {"source:cycles": {"name": "Cycles"}, "conda:app:qt6-main": {"name": "Qt"}}
        if runner == "windows-2022":
            for key in ("source:openvdb", "source:openusd", "runtime:python", "runtime:vc14", "tool:inno",
                        "wheel:pyside6-essentials"):
                components[key] = {"name": key}
        review = {"runner": runner, "inputs_sha256": policy["inputs_sha256"],
                  "components": components, "observed_license_files": {}, "payload_paths": ["file"]}
        record = {"schema": 2, "review": review, "inventory_sha256": c.canonical_digest(review),
                  "files": {"file": {"sha256": "a" * 64}}}
        decisions = {key: {"distribution": "bundled", "reason": "fixture",
                           "license": "MIT", "spdx": "MIT", "notice": "LICENSE.txt",
                           "sources": []} for key in components}
        for key in ("conda:app:qt6-main", "wheel:pyside6-essentials"):
            if key in decisions:
                decisions[key].update(license="LGPL-3.0-only", spdx="LGPL-3.0-only",
                                      sources=[source.name], relinking="README.md")
        decisions["source:cycles"].update(license="GPL-3.0-or-later", spdx="GPL-3.0-or-later",
                                         sources=[f"source-cycles-{runner}.tar.gz"])
        policy["platforms"][runner] = {"inventory_sha256": record["inventory_sha256"],
                                      "decisions": decisions}
        inventories[runner] = record
    c.write(root / c.POLICY, policy)
    (root / "pixi.toml").write_text('[workspace]\nversion = "0.1.0"\n')
    monkeypatch.setenv("RC_APPROVAL", c.digest(root / c.POLICY))
    return root, policy, inventories, source


def test_policy_requires_explicit_digest_and_exact_inputs(tmp_path, monkeypatch):
    root, policy, _, _ = fixture(tmp_path, monkeypatch)
    assert c.load_policy(root) == policy
    with pytest.raises(RuntimeError, match="No reviewed"):
        c.load_policy(root, '{"tag":"legacy"}')
    with pytest.raises(RuntimeError, match="SHA-256 differs"):
        c.load_policy(root, "b" * 64)
    monkeypatch.setattr(c, "inputs", lambda root: {"deps": "changed"})
    with pytest.raises(RuntimeError, match="inputs changed"):
        c.load_policy(root)


def test_notice_hash_is_required(tmp_path, monkeypatch):
    root, _, _, _ = fixture(tmp_path, monkeypatch)
    (root / c.MATERIALS / "LICENSE.txt").write_text("tampered")
    with pytest.raises(RuntimeError, match="changed reviewed material"):
        c.load_policy(root)


def test_inventory_change_and_unknown_dependency_fail_closed(tmp_path, monkeypatch):
    _, policy, inventories, _ = fixture(tmp_path, monkeypatch)
    runner = "windows-2022"
    record = inventories[runner]
    assert c.validate_inventory(record, runner, policy)
    record["review"]["components"]["vcpkg:new"] = {"name": "new"}
    record["inventory_sha256"] = c.canonical_digest(record["review"])
    with pytest.raises(RuntimeError, match="Unreviewed"):
        c.validate_inventory(record, runner, policy)
    policy["platforms"][runner]["inventory_sha256"] = record["inventory_sha256"]
    with pytest.raises(RuntimeError, match="cover all"):
        c.validate_inventory(record, runner, policy)


def test_copyleft_source_qt_relink_and_wrong_cycles_variant_rejected(tmp_path, monkeypatch):
    _, policy, inventories, source = fixture(tmp_path, monkeypatch)
    runner = "windows-2022"
    record = inventories[runner]
    decisions = policy["platforms"][runner]["decisions"]
    qt = decisions["wheel:pyside6-essentials"]
    qt["sources"] = []
    with pytest.raises(RuntimeError, match="Missing corresponding source"):
        c.validate_inventory(record, runner, policy)
    qt["sources"] = [source.name]
    qt["relinking"] = ""
    with pytest.raises(RuntimeError, match="relinking"):
        c.validate_inventory(record, runner, policy)
    qt["relinking"] = "README.md"
    decisions["source:cycles"]["sources"] = ["source-cycles-ubuntu-24.04.tar.gz"]
    with pytest.raises(RuntimeError, match="Unknown corresponding-source"):
        c.validate_inventory(record, runner, policy)


def test_vcpkg_target_status_only(tmp_path):
    p = tmp_path / "status"
    p.write_text("Package: zlib\nVersion: 1.2.3\nArchitecture: ovdb-x64-windows-clang\n"
                 "Status: install ok installed\n\nPackage: zlib\nFeature: tools\n"
                 "Architecture: ovdb-x64-windows-clang\nStatus: install ok installed\n\n"
                 "Package: cmake\nVersion: 3.0\nArchitecture: x64-linux\nStatus: install ok installed\n")
    assert c.vcpkg_components(p) == {
        "zlib": {"name": "zlib", "version": "1.2.3", "port_version": "0", "features": ["tools"]}}


def test_sdk_development_files_are_rejected(tmp_path):
    app = tmp_path / "payload"
    app.mkdir()
    (app / "worker.exe").write_bytes(b"test")
    assert "worker.exe" in c.payload_inventory(app)
    sdk = app / "sdk"
    sdk.mkdir()
    (sdk / "forbidden.lib").write_bytes(b"test")
    with pytest.raises(RuntimeError, match="Development-only"):
        c.payload_inventory(app)
    (sdk / "forbidden.lib").unlink()
    (app / "Windows Kits").mkdir()
    with pytest.raises(RuntimeError, match="Microsoft development SDK"):
        c.payload_inventory(app)


def test_reviewed_source_must_match_bytes(tmp_path, monkeypatch):
    root, policy, _, source = fixture(tmp_path, monkeypatch)
    dest = root / "downloads"
    dest.mkdir()
    (dest / source.name).write_bytes(source.read_bytes())
    c.verify_sources(policy, dest)
    (dest / source.name).write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="hash mismatch"):
        c.verify_sources(policy, dest)


def test_archive_tracks_patched_index_not_untracked_build_tree(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    git("init")
    git("config", "user.email", "test@example.org")
    git("config", "user.name", "test")
    (repo / "source.cpp").write_text("upstream")
    git("add", "source.cpp")
    git("commit", "-m", "upstream")
    (repo / "source.cpp").write_text("patched")
    git("add", "source.cpp")
    (repo / "private-sdk.lib").write_text("must not archive")
    archive = tmp_path / "source.tar.gz"
    trees = {}
    with tarfile.open(archive, "w:gz") as stream:
        c.archive_tracked(stream, repo, "cycles", trees)
    with tarfile.open(archive) as stream:
        assert stream.getnames() == ["cycles/source.cpp"]
        assert stream.extractfile("cycles/source.cpp").read() == b"patched"
    assert trees["cycles"]["tree"]
    (repo / "source.cpp").write_text("unstaged")
    with tarfile.open(archive, "w:gz") as stream, pytest.raises(subprocess.CalledProcessError):
        c.archive_tracked(stream, repo, "cycles", {})


def test_spdx_is_based_on_reviewed_decisions(tmp_path, monkeypatch):
    root, policy, inventories, _ = fixture(tmp_path, monkeypatch)
    runner = "windows-2022"
    decisions = c.validate_inventory(inventories[runner], runner, policy)
    bom = c.spdx(inventories[runner], decisions, "a" * 40, root)
    assert bom["spdxVersion"] == "SPDX-2.3"
    assert any(p["licenseConcluded"] == "LGPL-3.0-only" for p in bom["packages"])
    assert len(bom["packages"]) == len(decisions) + 1


def test_draft_is_not_approval(tmp_path, monkeypatch):
    root, _, inventories, _ = fixture(tmp_path, monkeypatch)
    paths = []
    for runner, data in inventories.items():
        path = root / f"{runner}.json"
        c.write(path, data)
        paths.append(path)
    draft = c.draft(paths, root)
    assert not draft["review_url"] and not draft["sources"]
    assert all(d["distribution"] is None for p in draft["platforms"].values() for d in p["decisions"].values())
