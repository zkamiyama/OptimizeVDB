"""Mandatory tests for the isolated, YAML-enabled redistribution auditor.

Run with the pinned audit requirements, not in the application environment.
No importorskip: a missing YAML parser must fail this gate.
"""
import hashlib
import pytest
import yaml
from scripts import redistribution_audit as a

def test_qt_source_recipe_ignores_windows_only_mesa_on_unix():
    from scripts import redistribution_audit as a
    evidence = {"status": "exact-prefix-record", "rendered_recipe":
        "source:\n"
        "  - url: https://ftp.fau.de/qtproject/official_releases/qt/6.12/6.12.1/single/qt-everywhere-src-6.12.1.tar.xz\n"
        "    md5: c15b83ce17cb804cc71ec054afc5c87e\n"
        "  - url: https://download.qt.io/development_releases/prebuilt/llvmpipe/windows/opengl32sw-64-mesa_12_0_rc2.7z\n"
        "    sha256: 2a0d2f92c60e0962ef5f6039d3793424c6f39e49ba27ac04a5b21ca4ae012e15\n"
        "    target_directory: opengl32sw\n"}
    src, error = a.source_recipe(evidence, "ubuntu-24.04")
    assert error is None and len(src) == 1
    assert src[0]["hashes"]["md5"] == "c15b83ce17cb804cc71ec054afc5c87e"


def test_freetype_split_notice_requires_exact_parent_source_and_notice(tmp_path):
    import zipfile
    from copy import deepcopy
    from scripts.auto_release_policy import split_freetype_notices
    key, sibling = "conda:app:libfreetype6", "conda:renderer:freetype"
    item = {"name": "libfreetype6", "version": "2.15.0", "sha256": "a" * 64,
            "license": "GPL-2.0-only OR FTL"}
    other = dict(item, name="freetype", sha256="b" * 64)
    text = b"The FreeType Project LICENSE\nRedistribution\nCopyright"
    path = "notices/conda-licenses/renderer/freetype/docs/FTL.TXT"
    record = {"review": {"runner": "ubuntu-24.04", "components": {key: item, sibling: other},
                         "observed_license_files": {path: hashlib.sha256(text).hexdigest()}}}
    recipe = "source:\n  url: https://download.savannah.gnu.org/releases/freetype/freetype-2.15.0.tar.gz\n  sha256: " + "c" * 64
    files = {"parent/meta.yaml": "d" * 64, "parent/build.sh": "e" * 64}
    provenance = {"conda": {k: {"status": "exact-prefix-record", "package_sha256": p["sha256"],
                               "rendered_recipe": recipe, "recipe_files": dict(files),
                               "captured_recipe_files": dict(files)}
                            for k, p in ((key, item), (sibling, other))}}
    archive_path = tmp_path / "notices.zip"
    with zipfile.ZipFile(archive_path, "w") as z:
        z.writestr(path, text)
    with zipfile.ZipFile(archive_path) as z:
        candidate = {"component": key}
        assert split_freetype_notices(z, candidate, item, record, provenance) == {path: text.decode()}
        changed = deepcopy(provenance)
        changed["conda"][sibling]["captured_recipe_files"]["parent/meta.yaml"] = "f" * 64
        assert not split_freetype_notices(z, candidate, item, record, changed)
        changed = deepcopy(provenance)
        changed["conda"][sibling]["rendered_recipe"] = recipe.replace("c" * 64, "f" * 64)
        assert not split_freetype_notices(z, candidate, item, record, changed)
        changed = deepcopy(provenance)
        changed["conda"][sibling]["package_sha256"] = "f" * 64
        assert not split_freetype_notices(z, candidate, item, record, changed)
        record["review"]["observed_license_files"][path] = "f" * 64
        with pytest.raises(RuntimeError, match="Notice differs"):
            split_freetype_notices(z, candidate, item, record, provenance)


def test_recipe_is_data_and_requires_exact_source_hash():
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


def test_rattler_finalized_sources_use_actual_commit_and_resolved_recipe():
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
    evidence = {"status": "exact-prefix-record", "rendered_recipe":
        "source:\n  url: https://ftp.fau.de/qtproject/example.tar.xz\n  md5: " + "a"*32}
    result, error = a.source_recipe(evidence)
    assert error is None and result[0]["hashes"] == {"md5": "a"*32}


def test_conda_build_split_output_uses_hashed_parent_patch():
    patch = "0009-string-h-dont-redeclare-macro-functions.patch"
    evidence = {"status": "exact-prefix-record",
                "recipe_name": "meta.yaml",
                "rendered_recipe": ("source:\n  url: https://ftp.gnu.org/pub/gnu/gettext/gettext-0.25.1.tar.xz\n"
                                    "  sha256: " + "a" * 64 + "\n  patches:\n    - " + patch + "\n"),
                "captured_recipe_files": {"parent/" + patch: "b" * 64}}
    sources, error = a.source_recipe(evidence, "macos-15")
    assert error is None
    assert sources[0]["patches"] == ["parent/" + patch]
