from pathlib import Path
import hashlib
import pytest
from scripts.auto_release_policy import decision_for, source_assets
from scripts.license_rules import license_choices


def row(key, expression="MIT", status="notice-only-candidate"):
    return {"component": key, "status": status, "requirements": [],
            "license_choice": license_choices(expression), "notice_sha256": {},
            "owned_input_files": ["lib/libexample.so"]}


def test_permissive_component_requires_actual_notice(tmp_path):
    item = {"name": "example", "sha256": "a" * 64}
    record = {"review": {"components": {}, "payload_paths": []}, "files": {}}
    provenance = {"conda": {"conda:renderer:example": {"status": "exact-prefix-record"}}}
    with pytest.raises(ValueError, match="license/attribution"):
        decision_for(row("conda:renderer:example"), item, "ubuntu-24.04", record,
                     provenance, {}, tmp_path)
    decision, assets = decision_for(row("conda:renderer:example"), item,
                                     "ubuntu-24.04", record, provenance,
                                     {"LICENSE": "Copyright example; MIT license"}, tmp_path)
    assert decision["distribution"] == "bundled"
    assert decision["license"] == "MIT"
    assert assets == {}


def test_source_cannot_be_approved_without_bytes(tmp_path):
    candidate = row("conda:app:example", "LGPL-3.0-only", "source-or-license-choice-required")
    candidate["source_candidates"] = [
        {"verification": {"status": "archive-hash-verified", "asset": "a.tar.gz",
                          "sha256": "b" * 64}, "patches": []}
    ]
    with pytest.raises(ValueError, match="bytes missing or changed"):
        source_assets(candidate, {}, tmp_path)
    (tmp_path / "a.tar.gz").write_bytes(b"source")
    candidate["source_candidates"][0]["verification"]["sha256"] = hashlib.sha256(b"source").hexdigest()
    assert source_assets(candidate, {}, tmp_path) == {
        "a.tar.gz": hashlib.sha256(b"source").hexdigest()
    }


def test_unknown_grant_remains_blocked(tmp_path):
    with pytest.raises(ValueError, match="unknown"):
        r = row("vcpkg:example", "LicenseRef-unknown", "unknown")
        decision_for(r, {"name": "example"}, "windows-2022",
                     {"review": {"components": {}, "payload_paths": []}, "files": {}},
                     {}, {"LICENSE": "unreviewed terms"}, tmp_path)


def test_expression_alternative_and_conjunction():
    assert license_choices("BSD-3-Clause OR GPL-2.0-only")["selected"] == "BSD-3-Clause"
    assert license_choices("MIT AND LGPL-3.0-only")["obligation"] == "source"
    assert license_choices("MIT AND LicenseRef-unknown") is None


def test_conda_unowned_package_does_not_require_installer_notice(tmp_path):
    from scripts.auto_release_policy import decision_for
    row = {"component": "conda:app:graphite2", "owned_input_files": [], "status": "source-or-license-choice-required",
           "notice_sha256": {}, "requirements": [], "license_choice": None}
    package = {"name": "graphite2", "sha256": "a"*64}
    provenance = {"conda": {"conda:app:graphite2": {"status": "exact-prefix-record"}}}
    record = {"review": {"payload_paths": ["OptimizeVDB", "_internal/libQt6Core.so.6"], "components": {}}}
    decision, sources = decision_for(row, package, "ubuntu-24.04", record, provenance, {}, tmp_path)
    assert decision["distribution"] == "build-only"
    assert sources == {}


def test_qt_source_recipe_ignores_windows_only_mesa_on_unix():
    from scripts import redistribution_audit as a
    import pytest
    pytest.importorskip("yaml")
    evidence = {"status": "exact-prefix-record", "rendered_recipe":
        "source:\\n"
        "  - url: https://ftp.fau.de/qtproject/official_releases/qt/6.12/6.12.1/single/qt-everywhere-src-6.12.1.tar.xz\\n"
        "    md5: c15b83ce17cb804cc71ec054afc5c87e\\n"
        "  - url: https://download.qt.io/development_releases/prebuilt/llvmpipe/windows/opengl32sw-64-mesa_12_0_rc2.7z\\n"
        "    sha256: 2a0d2f92c60e0962ef5f6039d3793424c6f39e49ba27ac04a5b21ca4ae012e15\\n"
        "    target_directory: opengl32sw\\n"}
    src, error = a.source_recipe(evidence, "ubuntu-24.04")
    assert error is None and len(src) == 1
    assert src[0]["hashes"]["md5"] == "c15b83ce17cb804cc71ec054afc5c87e"


def test_qt_official_mirror_list_hash_normalization(monkeypatch):
    from scripts import redistribution_audit as a
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, n): return b"<div><th>SHA-256 Hash:</th><td><code>" + (b"a" * 64) + b"</code></td></div>"
    class Opener:
        def open(self, url, timeout):
            if url.endswith(".sha256"): raise OSError("not available")
            return Response()
    monkeypatch.setattr(a.urllib.request, "build_opener", lambda *a: Opener())
    assert a.qt_official_sha256("https://download.qt.io/release.tar.xz") == "a" * 64

def test_locked_qt_wheel_metadata_is_authoritative_not_missing_item_license(tmp_path):
    from scripts.auto_release_policy import verified_qt_wheel
    row = {"component": "wheel:pyside6-essentials", "source_candidates": []}
    item = {"name": "PySide6-Essentials", "version": "6.12.0", "sha256": "b" * 64}
    provenance = {"wheels": {"wheel:pyside6-essentials": {
        "name": "pyside6-essentials", "version": "6.12.0",
        "license": "LGPL-3.0-only OR GPL-3.0-only", "metadata_sha256": "c" * 64}}}
    with pytest.raises(ValueError, match="corresponding-source"):
        verified_qt_wheel(row, item, {}, tmp_path, provenance)
    provenance["wheels"]["wheel:pyside6-essentials"]["license"] = "commercial"
    with pytest.raises(ValueError, match="community license"):
        verified_qt_wheel(row, item, {}, tmp_path, provenance)
