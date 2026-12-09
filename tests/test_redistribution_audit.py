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


@pytest.mark.parametrize("expression,expected,obligation", [
    ("BSD-3-Clause OR GPL-2.0-only", "BSD-3-Clause", "notice"),
    ("MIT AND Zlib", "MIT AND Zlib", "notice"),
    ("GPL-2.0-only OR FTL", "FTL", "notice"),
    ("(MIT OR GPL-3.0-only) AND LGPL-3.0-only", "LGPL-3.0-only AND MIT", "source"),
    ("GPL-3.0-only WITH GCC-exception-3.1", "GPL-3.0-only WITH GCC-exception-3.1", "source"),
])
def test_spdx_choice(expression, expected, obligation):
    from scripts.license_rules import license_choices
    assert license_choices(expression)["selected"] == expected
    assert license_choices(expression)["obligation"] == obligation


@pytest.mark.parametrize("expression", ["MIT AND LicenseRef-Unknown", "MIT OR", "GPL-2.0-only",
                                        "MIT WITH Unknown-exception", "(MIT AND BSD-3-Clause"])
def test_unknown_or_invalid_expression_is_not_accepted(expression):
    from scripts.license_rules import license_choices
    assert license_choices(expression) is None


def test_rattler_finalized_sources_use_actual_commit_and_resolved_recipe():
    pytest.importorskip("yaml")
    evidence = {"status": "exact-prefix-record", "rendered_recipe": """
recipe:
  source:
    - git: https://github.com/example/source
      rev: refs/tags/v1.0
  build:
    script: 'echo {{ignored}}'
finalized_sources:
  - git: https://github.com/example/source
    rev: 0123456789012345678901234567890123456789
  - url: https://ffmpeg.org/releases/ffmpeg-1.tar.gz
    sha256: """ + "a" * 64 + "\n"}
    sources, error = a.source_recipe(evidence)
    assert error is None
    assert sources[0]["revision"] == "0123456789012345678901234567890123456789"
    assert sources[1]["hashes"] == {"sha256": "a" * 64}


def test_legacy_md5_is_not_strong_source_approval():
    pytest.importorskip("yaml")
    evidence = {"status": "exact-prefix-record", "rendered_recipe":
        "source:\n  url: https://ftp.fau.de/qtproject/example.tar.xz\n  md5: " + "a"*32}
    result, error = a.source_recipe(evidence)
    assert error is None and result[0]["hashes"] == {"md5": "a"*32}


def test_sourceforge_mirror_is_scoped():
    url = "https://netix.dl.sourceforge.net/project/example/example.tar.gz"
    assert not a.approved_source_url(url)
    assert a.approved_source_url(url, sourceforge_mirror=True)
    for bad in ("https://netix.dl.sourceforge.net.evil.test/a", "http://netix.dl.sourceforge.net/a",
                "https://user@netix.dl.sourceforge.net/a", "https://netix.dl.sourceforge.net:8080/a"):
        assert not a.approved_source_url(bad, sourceforge_mirror=True)


def test_qt_exact_official_source_names(monkeypatch):
    monkeypatch.setattr(a, "qt_official_sha256", lambda url: "c"*64)
    sources, error = a.qt_wheel_sources({"version": "6.12.0"})
    assert error is None
    assert sources[0]["urls"][0].endswith("/PySide6-6.12.0-src/pyside-setup-everywhere-src-6.12.0.tar.xz")
    assert sources[1]["urls"][0].endswith("/6.12/6.12.0/single/qt-everywhere-src-6.12.0.tar.xz")
    monkeypatch.setattr(a, "qt_official_sha256", lambda url: None)
    assert a.qt_wheel_sources({"version": "6.12.0"})[1]

def test_conda_build_split_output_uses_hashed_parent_patch():
    pytest.importorskip("yaml")
    patch = "0009-string-h-dont-redeclare-macro-functions.patch"
    evidence = {"status": "exact-prefix-record",
                "recipe_name": "meta.yaml",
                "rendered_recipe": ("source:\n  url: https://ftp.gnu.org/pub/gnu/gettext/gettext-0.25.1.tar.xz\n"
                                    "  sha256: " + "a" * 64 + "\n  patches:\n    - " + patch + "\n"),
                "captured_recipe_files": {"parent/" + patch: "b" * 64}}
    sources, error = a.source_recipe(evidence, "macos-15")
    assert error is None
    assert sources[0]["patches"] == ["parent/" + patch]



@pytest.mark.parametrize("version,md5,sha", [
    ("6.11.1", "25d4d1dd74c92b978f164e8f20805985",
     "252acef8c5ae68074d91cadba2ee4a83465051bbb970dd26e8f0daa0f3904e03"),
    ("6.12.1", "c15b83ce17cb804cc71ec054afc5c87e",
     "cedb7a6dd4aec5d1c9d03df46028a523c9a274869528a6f3041667f47d14966f"),
])
def test_qt_recipe_md5_strengthened_by_independent_publisher_pin(version, md5, sha):
    series = ".".join(version.split(".")[:2])
    source = {"urls": [f"https://ftp.fau.de/qtproject/official_releases/qt/{series}/{version}/single/qt-everywhere-src-{version}.tar.xz"],
              "hashes": {"md5": md5}}
    hashes, publisher = a.qt_recipe_hashes(source)
    assert hashes == {"md5": md5, "sha256": sha}
    assert publisher.startswith("https://download.qt.io/")
    assert source["hashes"] == {"md5": md5}
    source["hashes"]["md5"] = "0" * 32
    assert a.qt_recipe_hashes(source) == (source["hashes"], None)


def test_qt_new_release_requires_publisher_checksum_and_exact_url(monkeypatch):
    url = "https://ftp.fau.de/qtproject/archive/qt/6.13/6.13.0/single/qt-everywhere-src-6.13.0.tar.xz"
    source = {"urls": [url], "hashes": {"md5": "a" * 32}}
    monkeypatch.setattr(a, "qt_official_sha256", lambda url: "c" * 64)
    assert a.qt_recipe_hashes(source)[0] == {"md5": "a" * 32, "sha256": "c" * 64}
    source["urls"] = [url.replace("ftp.fau.de", "example.org")]
    assert a.qt_recipe_hashes(source) == (source["hashes"], None)
    source["urls"] = [url]
    monkeypatch.setattr(a, "qt_official_sha256", lambda url: None)
    assert a.qt_recipe_hashes(source) == (source["hashes"], None)


def test_qt_download_checks_both_publisher_and_recipe_hashes(monkeypatch):
    import hashlib
    data = b"test source bytes"
    md5 = hashlib.md5(data).hexdigest()
    sha = hashlib.sha256(data).hexdigest()
    url = "https://ftp.fau.de/qtproject/archive/qt/6.13/6.13.0/single/qt-everywhere-src-6.13.0.tar.xz"
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def geturl(self): return url
        def read(self, n):
            if getattr(self, "done", False): return b""
            self.done = True
            return data
    class Opener:
        def open(self, url, timeout): return Response()
    monkeypatch.setattr(a.urllib.request, "build_opener", lambda *args: Opener())
    monkeypatch.setattr(a, "qt_official_sha256", lambda url: sha)
    source = {"urls": [url], "hashes": {"md5": md5}}
    assert a.check_source(source, [1000])["status"] == "archive-hash-verified"
    source["hashes"]["md5"] = "0" * 32
    assert a.check_source(source, [1000])["status"] == "source-download-unverified"
    source["hashes"]["md5"] = md5
    monkeypatch.setattr(a, "qt_official_sha256", lambda url: "0" * 64)
    assert a.check_source(source, [1000])["status"] == "source-download-unverified"
