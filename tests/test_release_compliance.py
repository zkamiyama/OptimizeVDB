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
        if runner != "windows-2022":
            for key in ("conda:app:openvdb", "conda:renderer:openvdb",
                        "conda:renderer:openusd", "conda:app:pyside6",
                        "conda:app:pyinstaller", "conda:app:pyinstaller-hooks-contrib",
                        "conda:renderer:qt6-main", "conda:renderer:pyside6"):
                components[key] = {"name": key.rsplit(":", 1)[-1]}
        if runner == "windows-2022":
            for key in ("source:openvdb", "source:openusd", "runtime:python", "runtime:vc14", "tool:inno",
                        "wheel:pyside6-essentials"):
                components[key] = {"name": key}
            from scripts.system_vc import PROVIDER, URL, REQUIRED
            components["runtime:vc14"].update(provider=PROVIDER, url=URL,
                                              required={name: "14.52.37029.0" for name in REQUIRED})
        review = {"runner": runner, "inputs_sha256": policy["inputs_sha256"],
                  "components": components, "observed_license_files": {}, "payload_paths": ["file"]}
        record = {"schema": 2, "review": review, "inventory_sha256": c.canonical_digest(review),
                  "files": {"file": {"sha256": "a" * 64}}}
        decisions = {key: {"distribution": "bundled", "reason": "fixture",
                           "license": "MIT", "spdx": "MIT", "notice": "LICENSE.txt",
                           "sources": []} for key in components}
        if runner == "windows-2022":
            decisions["runtime:vc14"] = {"distribution": "system", "reason": "Official Microsoft prerequisite"}
        if runner != "windows-2022":
            for key in ("conda:app:pyinstaller-hooks-contrib", "conda:renderer:qt6-main",
                        "conda:renderer:pyside6"):
                decisions[key] = {"distribution": "build-only", "reason": "No owned payload inputs"}
            decisions["conda:app:pyinstaller"].update(
                license="GPL-2.0-or-later WITH Bootloader-exception",
                spdx="GPL-2.0-or-later WITH Bootloader-exception", sources=[source.name])
        for key in ("conda:app:qt6-main", "conda:app:pyside6", "wheel:pyside6-essentials"):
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


def test_policy_uses_checked_in_evidence_without_external_approval(tmp_path, monkeypatch):
    root, policy, _, _ = fixture(tmp_path, monkeypatch)
    monkeypatch.delenv("RC_APPROVAL", raising=False)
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
    assert len(bom["packages"]) == sum(d["distribution"] == "bundled" for d in decisions.values()) + 1


def test_draft_is_not_approval(tmp_path, monkeypatch):
    root, _, inventories, _ = fixture(tmp_path, monkeypatch)
    paths = []
    for runner, data in inventories.items():
        path = root / f"{runner}.json"
        c.write(path, data)
        paths.append(path)
    draft = c.draft(paths, root)
    assert not draft["review_url"] and not draft["sources"]
    assert all(d["distribution"] is None for p in draft["platforms"].values()
               for key, d in p["decisions"].items() if key != "runtime:vc14")
    assert draft["platforms"]["windows-2022"]["decisions"]["runtime:vc14"]["distribution"] == "system"


def inno_fixture(directory):
    directory.mkdir(parents=True)
    for name in ("IsCc.ExE", "ISCmplr.dll", "ISPP.dll", "Setup.e32",
                 "SetupLdr.e32", "Default.isl", "LICENSE.TXT", "Setup.e32.issig"):
        (directory / name).write_bytes(name.encode())
    return directory / "IsCc.ExE"


def test_inno_compiler_skips_path_shim_and_hashes_real_installation(tmp_path, monkeypatch):
    shim = tmp_path / "chocolatey/bin/ISCC.exe"
    shim.parent.mkdir(parents=True)
    shim.write_bytes(b"shim")
    monkeypatch.setattr(c.shutil, "which", lambda _: str(shim))
    for key in ("ProgramW6432", "LOCALAPPDATA"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "Program Files (x86)"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "Program Files"))
    real = inno_fixture(tmp_path / "Program Files (x86)/Inno Setup 6")
    # Include the actual pathname as an existing candidate on case-sensitive
    # CI as well; on Windows the conventional ISCC.exe spelling already works.
    if not (real.parent / "ISCC.exe").is_file():
        real.rename(real.parent / "ISCC.exe")
        real = real.parent / "ISCC.exe"
    assert c.find_inno_compiler() == real
    with pytest.raises(RuntimeError, match="Incomplete Inno Setup installation"):
        c.inno_inventory(shim)
    report = c.inno_inventory(real)
    assert report["files"]["iscc.exe"] == c.digest(real)
    assert report["files"]["setup.e32"] == c.digest(real.parent / "Setup.e32")
    assert report["files"]["setupldr.e32"] == c.digest(real.parent / "SetupLdr.e32")
    assert "setup.e32.issig" in report["files"]
    (real.parent / "unins000.exe").write_bytes(b"machine-specific")
    assert c.inno_inventory(real) == report
    c.collect_inno_notices(real, tmp_path / "notices")
    assert (tmp_path / "notices/LICENSE.TXT").read_bytes() == b"LICENSE.TXT"
    (real.parent / "SetupLdr.e32").unlink()
    with pytest.raises(RuntimeError, match="setupldr.e32"):
        c.find_inno_compiler()


def test_inno_inventory_handles_mixed_case_and_detects_changed_engine(tmp_path):
    compiler = inno_fixture(tmp_path / "compiler")
    first = c.inno_inventory(compiler)
    assert first["files"]["iscc.exe"] == c.digest(compiler)
    (compiler.parent / "Setup.e32").write_bytes(b"new engine")
    assert c.inno_inventory(compiler) != first
    (compiler.parent / "Setup.e32").write_bytes(b"")
    with pytest.raises(RuntimeError, match="setup.e32"):
        c.inno_inventory(compiler)


def test_windows_policy_rejects_bundled_vc_runtime(tmp_path, monkeypatch):
    root, policy, inventories, _ = fixture(tmp_path, monkeypatch)
    runner = "windows-2022"
    record = inventories[runner]
    assert c.validate_inventory(record, runner, policy)["runtime:vc14"]["distribution"] == "system"
    policy["platforms"][runner]["decisions"]["runtime:vc14"]["distribution"] = "bundled"
    with pytest.raises(RuntimeError, match="system prerequisite"):
        c.validate_inventory(record, runner, policy)
    policy["platforms"][runner]["decisions"]["runtime:vc14"]["distribution"] = "system"
    record["files"]["python/Lib/site-packages/numpy.libs/msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll"] = {"sha256": "b" * 64}
    with pytest.raises(RuntimeError, match="Microsoft runtime binaries"):
        c.validate_inventory(record, runner, policy)



@pytest.mark.parametrize("runner", ["ubuntu-24.04", "macos-15"])
def test_unix_required_runtime_roles_not_environment_package_names(tmp_path, monkeypatch, runner):
    from copy import deepcopy
    _, policy, inventories, _ = fixture(tmp_path, monkeypatch)
    record = inventories[runner]
    entry = policy["platforms"][runner]
    required = {"source:cycles", "conda:app:openvdb", "conda:renderer:openvdb",
                "conda:renderer:openusd", "conda:app:qt6-main", "conda:app:pyside6",
                "conda:app:pyinstaller"}
    assert c.required_bundled_components(runner, record["review"]["components"]) == required
    decisions = c.validate_inventory(record, runner, policy)
    for key in ("conda:app:pyinstaller-hooks-contrib", "conda:renderer:pyside6",
                "conda:renderer:qt6-main"):
        assert decisions[key]["distribution"] == "build-only"
    for key in required:
        before = deepcopy(entry["decisions"][key])
        entry["decisions"][key] = {"distribution": "build-only", "reason": "incorrect classification"}
        with pytest.raises(RuntimeError, match="Required bundled component"):
            c.validate_inventory(record, runner, policy)
        entry["decisions"][key] = before
        component = record["review"]["components"].pop(key)
        decision = entry["decisions"].pop(key)
        record["inventory_sha256"] = c.canonical_digest(record["review"])
        entry["inventory_sha256"] = record["inventory_sha256"]
        with pytest.raises(RuntimeError, match="Missing required bundled components"):
            c.validate_inventory(record, runner, policy)
        record["review"]["components"][key] = component
        entry["decisions"][key] = decision
        record["inventory_sha256"] = c.canonical_digest(record["review"])
        entry["inventory_sha256"] = record["inventory_sha256"]
    assert c.validate_inventory(record, runner, policy)



@pytest.mark.parametrize("runner", ["ubuntu-24.04", "macos-15"])
def test_cycles_source_cold_and_cache_only_replay_match(tmp_path, monkeypatch, runner):
    from scripts import patches
    root = tmp_path / "project"
    root.mkdir()
    upstream = tmp_path / "upstream"
    upstream.mkdir()

    def git(repo, *args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    for repo in (root, upstream):
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "test@example.org")
        git(repo, "config", "user.name", "test")
        git(repo, "config", "core.autocrlf", "false")
    (upstream / "src/app").mkdir(parents=True)
    (upstream / "src/app/main.cpp").write_bytes(b"upstream\n")
    git(upstream, "add", ".")
    git(upstream, "commit", "-qm", "upstream")
    # Reproduce the real Cycles gitlink layout without fetching huge binaries.
    binary_name = "lib/legacy/linux_x64"
    binary_sha = git(upstream, "rev-parse", "HEAD")
    (upstream / ".gitmodules").write_text(
        '[submodule "lib/legacy/linux_x64"]\n'
        '\tpath = lib/legacy/linux_x64\n\tupdate = none\n'
        '\turl = https://projects.blender.org/blender/lib-linux_x64.git\n',
        encoding="utf-8")
    git(upstream, "add", ".gitmodules")
    git(upstream, "update-index", "--add", "--cacheinfo", f"160000,{binary_sha},{binary_name}")
    git(upstream, "commit", "-qm", "disabled binary gitlink")
    pin = git(upstream, "rev-parse", "HEAD")
    for original, _ in c.CYCLES_COPIED_INPUTS:
        path = root / original
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(original.encode() + b"\n")
    (root / "renderer/cycles-pin.txt").write_text(pin + "\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "project")
    sha = git(root, "rev-parse", "HEAD")
    monkeypatch.setattr(c, "inputs", lambda root: {"fixture": "exact"})
    actual_checkout = patches.checkout_for_check

    def local_checkout(path, url, revision):
        assert url == "https://github.com/blender/cycles.git"
        actual_checkout(path, str(upstream), revision)

    def fixture_patch(path, group):
        assert group == "cycles"
        (path / "src/app/main.cpp").write_bytes(b"patched\n")
        git(path, "add", "src/app/main.cpp")

    monkeypatch.setattr(patches, "checkout_for_check", local_checkout)
    monkeypatch.setattr(patches, "apply_stack", fixture_patch)
    manifest_hash = "b" * 64
    policy = {"inputs_sha256": c.canonical_digest(c.inputs(root))}
    cache = tmp_path / "cache-only"
    assert not (root / "build/cycles-src").exists()
    c.cycles_source(runner, cache, root, native_manifest_sha256=manifest_hash)
    assert not (root / "build/cycles-src").exists()
    c.verify_cycles(runner, cache, sha, policy, native_manifest_sha256=manifest_hash)
    with pytest.raises(RuntimeError, match="installed qualified native manifest"):
        c.verify_cycles(runner, cache, sha, policy, native_manifest_sha256="c" * 64)
    checkout = root / "build/cycles-src"
    checkout.parent.mkdir()
    c.reconstruct_cycles_checkout(checkout, pin, root)
    (checkout / "private-sdk.lib").write_bytes(b"must not leak")
    cold = tmp_path / "cold"
    c.cycles_source(runner, cold, root, native_manifest_sha256=manifest_hash)
    c.verify_cycles(runner, cold, sha, policy, native_manifest_sha256=manifest_hash)
    cold_record = c.read(cold / f"source-cycles-{runner}.json")
    cache_record = c.read(cache / f"source-cycles-{runner}.json")
    assert cold_record["trees"] == cache_record["trees"]
    assert cold_record["omitted_precompiled_submodules"] == cache_record["omitted_precompiled_submodules"] == {binary_name: binary_sha}
    assert cold_record["source_origin"] == "build-checkout"
    assert cache_record["source_origin"] == "qualified-cache-source-replay"

    def contents(directory):
        with tarfile.open(directory / f"source-cycles-{runner}.tar.gz") as archive:
            return {m.name: archive.extractfile(m).read() for m in archive if m.isfile()}

    assert contents(cold) == contents(cache)
    assert contents(cache)["cycles/src/app/main.cpp"] == b"patched\n"
    assert "cycles/private-sdk.lib" not in contents(cold)
    (checkout / "src/app/main.cpp").write_bytes(b"unstaged change\n")
    with pytest.raises(subprocess.CalledProcessError):
        c.cycles_source(runner, tmp_path / "dirty", root, native_manifest_sha256=manifest_hash)


def test_cycles_cache_replay_requires_unix_native_identity(tmp_path):
    (tmp_path / "renderer").mkdir()
    (tmp_path / "renderer/cycles-pin.txt").write_text("a" * 40, encoding="utf-8")
    for runner, value in (("ubuntu-24.04", None), ("macos-15", "bad"),
                          ("windows-2022", "b" * 64)):
        with pytest.raises(RuntimeError, match="Missing Cycles build checkout"):
            c.cycles_source(runner, tmp_path / "out", tmp_path, native_manifest_sha256=value)



@pytest.mark.parametrize("kind", ["unknown", "changed-url", "changed-update", "populated"])
def test_only_reviewed_empty_disabled_binary_gitlinks_can_be_omitted(tmp_path, kind):
    repo = tmp_path / "cycles"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    git("init", "-q")
    git("config", "user.email", "test@example.org")
    git("config", "user.name", "test")
    (repo / "source.cpp").write_text("source", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "source")
    pin = git("rev-parse", "HEAD")
    name = "lib/real-source" if kind == "unknown" else "lib/linux_x64"
    url = ("https://example.org/unknown.git" if kind == "changed-url" else
           "https://projects.blender.org/blender/lib-linux_x64.git")
    update = "checkout" if kind == "changed-update" else "none"
    (repo / ".gitmodules").write_text(
        f'[submodule "{name}"]\n\tpath = {name}\n\turl = {url}\n\tupdate = {update}\n',
        encoding="utf-8")
    git("add", ".gitmodules")
    git("update-index", "--add", "--cacheinfo", f"160000,{pin},{name}")
    git("commit", "-qm", "gitlink")
    (repo / name).mkdir(parents=True)
    if kind == "populated":
        (repo / name / "unreviewed.lib").write_bytes(b"private binary")
    if kind == "unknown":
        assert c.cycles_precompiled_gitlinks(repo) == {}
        with tarfile.open(tmp_path / "source.tar.gz", "w:gz") as archive:
            with pytest.raises(RuntimeError, match="Uninitialized or mismatched submodule"):
                c.archive_tracked(archive, repo, "cycles", {}, {})
    else:
        with pytest.raises(RuntimeError, match="identity or update policy changed|populated precompiled"):
            c.cycles_precompiled_gitlinks(repo)


def test_precompiled_archive_layout_rejects_binary_and_missing_copies(tmp_path):
    import io
    path = tmp_path / "cycles.tar.gz"
    omitted = {"lib/linux_x64": "b" * 40}
    with tarfile.open(path, "w:gz") as archive:
        for name in [*(f"cycles/{copied}" for _, copied in c.CYCLES_COPIED_INPUTS),
                     "cycles/lib/linux_x64/private.lib"]:
            member = tarfile.TarInfo(name)
            member.size = 1
            archive.addfile(member, io.BytesIO(b"x"))
    with pytest.raises(RuntimeError, match="Unexpected precompiled binary"):
        c.verify_cycles_archive_layout(path, omitted)
    with tarfile.open(path, "w:gz"):
        pass
    with pytest.raises(RuntimeError, match="Missing generated"):
        c.verify_cycles_archive_layout(path, omitted)
    with pytest.raises(RuntimeError, match="Invalid omitted"):
        c.verify_cycles_archive_layout(path, {"lib/source": "a" * 40})
