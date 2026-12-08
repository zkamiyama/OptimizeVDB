from copy import deepcopy
import json
import zipfile

import pytest

from scripts import release_compliance as c
from scripts import redistribution_audit as a
from test_release_compliance import fixture


def conda(version, sha):
    return {"name": "example", "version": version, "build": "h123_0", "license": "MIT",
            "url": f"https://conda.anaconda.org/conda-forge/linux-64/example-{version}-h123_0.conda",
            "sha256": sha, "md5": None}


def test_automatic_notice_only_renewal(tmp_path, monkeypatch):
    root, policy, inventories, _ = fixture(tmp_path, monkeypatch)
    old_inputs = {"pixi.lock": "old", "scripts/package.py": "unchanged"}
    monkeypatch.setattr(c, "inputs", lambda root: old_inputs)
    old_hash = c.canonical_digest(old_inputs)
    policy["inputs_sha256"] = old_hash
    policy["renewal"] = {"input_files": old_inputs}
    key = "conda:app:example"
    runner = "ubuntu-24.04"
    for platform, record in inventories.items():
        review = record["review"]
        review["inputs_sha256"] = old_hash
        entry = policy["platforms"][platform]
        if platform == runner:
            review["components"][key] = conda("1.0", "a" * 64)
            review["observed_license_files"]["notices/conda-licenses/app/example/LICENSE"] = "c" * 64
            entry["decisions"][key] = {"distribution": "bundled", "reason": "reviewed actual attribution",
                                        "license": "MIT", "spdx": "MIT", "notice": "LICENSE.txt",
                                        "sources": [], "auto_update": True}
        record["inventory_sha256"] = c.canonical_digest(review)
        entry["inventory_sha256"] = record["inventory_sha256"]
        entry["baseline_review"] = deepcopy(review)
    c.write(root / c.POLICY, policy)
    monkeypatch.setenv("RC_APPROVAL", c.digest(root / c.POLICY))
    new_inputs = {"pixi.lock": "new", "scripts/package.py": "unchanged"}
    monkeypatch.setattr(c, "inputs", lambda root: new_inputs)
    effective = c.load_policy(root)
    record = deepcopy(inventories[runner])
    record["review"]["inputs_sha256"] = effective["inputs_sha256"]
    record["review"]["components"][key] = conda("1.1", "b" * 64)

    def rehash():
        record["inventory_sha256"] = c.canonical_digest(record["review"])

    rehash()
    assert c.validate_inventory(record, runner, effective)[key]["auto_update"]
    before = deepcopy(record)
    record["review"]["components"][key]["license"] = "GPL-3.0-only"
    rehash()
    with pytest.raises(RuntimeError, match="Unreviewed dependency"):
        c.validate_inventory(record, runner, effective)
    record = deepcopy(before)
    record["review"]["components"][key]["url"] = "https://example.org/example-1.1-h123_0.conda"
    rehash()
    with pytest.raises(RuntimeError, match="Unreviewed dependency"):
        c.validate_inventory(record, runner, effective)
    record = deepcopy(before)
    record["review"]["observed_license_files"]["notices/conda-licenses/app/example/LICENSE"] = "d" * 64
    rehash()
    with pytest.raises(RuntimeError, match="Observed license"):
        c.validate_inventory(record, runner, effective)
    record = deepcopy(before)
    record["review"]["components"]["conda:app:qt6-main"]["version"] = "new"
    rehash()
    with pytest.raises(RuntimeError, match="Unreviewed dependency"):
        c.validate_inventory(record, runner, effective)
    record = deepcopy(before)
    record["review"]["payload_paths"].append("unexpected.dll")
    rehash()
    with pytest.raises(RuntimeError, match="payload layout"):
        c.validate_inventory(record, runner, effective)
    monkeypatch.setattr(c, "inputs", lambda root: {"pixi.lock": "new", "scripts/package.py": "changed"})
    with pytest.raises(RuntimeError, match="recipes/patches changed"):
        c.load_policy(root)


def test_recipe_is_data_and_requires_exact_source_hash():
    pytest.importorskip("yaml")
    evidence = {"status": "exact-prefix-record", "rendered_recipe":
                "source:\n  url: https://github.com/example/source/archive/v1.tar.gz\n  sha256: " + "a" * 64 + "\n"}
    sources, error = a.source_recipe(evidence)
    assert error is None and sources[0]["hashes"]["sha256"] == "a" * 64
    evidence["rendered_recipe"] = "source:\n  url: http://localhost/private.tar.gz\n  sha256: " + "a" * 64
    assert a.source_recipe(evidence)[1]
    evidence["rendered_recipe"] = "source:\n  git_url: https://github.com/example/source.git\n  git_rev: main"
    assert a.source_recipe(evidence)[1]
    evidence["rendered_recipe"] = "source:\n  url: {{ bad }}"
    assert a.source_recipe(evidence)[1]


def test_evidence_rejects_changed_notice(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    notice = "notices/LICENSE"
    payload = b"license"
    import hashlib
    sha = hashlib.sha256(payload).hexdigest()
    review = {"runner": "ubuntu-24.04", "inputs_sha256": "x",
              "components": {}, "observed_license_files": {notice: sha}, "payload_paths": ["file"]}
    record = {"schema": 2, "review": review, "inventory_sha256": c.canonical_digest(review),
              "files": {notice: {"sha256": sha}, "file": {"sha256": "a" * 64}}}
    c.write(dist / "release-inventory.json", record)
    c.write(dist / "package-report.json",
            {"inventory_sha256": record["inventory_sha256"], "inventory_file_sha256": c.digest(dist / "release-inventory.json"),
             "staged_smoke": "passed", "installer_smoke": "passed"})
    with zipfile.ZipFile(dist / "observed-notices.zip", "w") as archive:
        archive.writestr(notice, payload)
    assert a.checked_evidence(tmp_path)[0] == record
    with zipfile.ZipFile(dist / "observed-notices.zip", "w") as archive:
        archive.writestr(notice, b"changed")
    with pytest.raises(RuntimeError, match="Notice digest differs"):
        a.checked_evidence(tmp_path)


def test_qt_not_approved_from_commercial_notice():
    row = a.classify("wheel:pyside6-essentials", {"name": "PySide6-Essentials", "version": "6.12.0"},
                     {"runner": "windows-2022"},
                     {"python/site-packages/pyside6_essentials-6.12.0.dist-info/licenses/LicenseRef-Qt-Commercial.txt": "a"*64},
                     {}, {})
    assert not row["auto_update_candidate"]
    assert any("lack a named GPL/LGPL" in req for req in row["requirements"])


def test_current_evidence_requires_provenance_binding(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    review = {"runner": "ubuntu-24.04", "inputs_sha256": "x",
              "components": {}, "observed_license_files": {}, "payload_paths": ["file"]}
    record = {"schema": 2, "review": review, "inventory_sha256": c.canonical_digest(review),
              "files": {"file": {"sha256": "a" * 64}}}
    c.write(dist / "release-inventory.json", record)
    report = {"inventory_sha256": record["inventory_sha256"],
              "inventory_file_sha256": c.digest(dist / "release-inventory.json"),
              "staged_smoke": "passed", "installer_smoke": "passed"}
    c.write(dist / "package-report.json", report)
    with zipfile.ZipFile(dist / "observed-notices.zip", "w"):
        pass
    with pytest.raises(RuntimeError, match="provenance digest"):
        a.checked_evidence(tmp_path, "x")
    path = dist / "audit-provenance.json"
    c.write(path, {"schema": 1, "runner": "ubuntu-24.04",
                   "inventory_sha256": record["inventory_sha256"]})
    report["audit_provenance_sha256"] = c.digest(path)
    c.write(dist / "package-report.json", report)
    assert a.checked_evidence(tmp_path, "x")[0] == record
    path.write_text("{}")
    with pytest.raises(RuntimeError, match="provenance digest"):
        a.checked_evidence(tmp_path, "x")
