"""Test the common Git patch path without network or proprietary SDK inputs."""
import json
import os
import stat
import subprocess

import pytest

from scripts import patches


def git(repo, *args):
    return patches.git(repo, *args, capture=True)


def repository(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    git(tmp_path, "init", "-q")
    patches.configure_lf(tmp_path)
    git(tmp_path, "config", "user.name", "Patch test")
    git(tmp_path, "config", "user.email", "patch-test@example.invalid")
    git(tmp_path, "config", "commit.gpgsign", "false")
    return tmp_path


def commit(repo):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD").decode().strip()


def test_manifest_is_complete_and_baseline_consistent():
    patches.load_manifest()
    inputs = set(patches.input_files("openusd", "cycles", "cycles_sdk", "ports"))
    assert {p for p in inputs if p.suffix == ".patch"} == set(patches.PATCH_ROOT.rglob("*.patch"))
    assert patches.MANIFEST in inputs
    assert patches.registry_baseline() == json.loads(
        (patches.ROOT / "sdk/sources.json").read_text())["vcpkg"]["sha"]


@pytest.mark.parametrize("patch_eol", [b"\n", b"\r\n"], ids=["lf", "crlf-transport"])
def test_git_patch_applies_and_refuses_drift(tmp_path, patch_eol):
    repo = repository(tmp_path / "upstream")
    file = repo / "file.txt"
    file.write_text("first\nold\nlast\n", encoding="utf-8", newline="\n")
    # Python text writes otherwise translate LF into CRLF on Windows;
    # configure_lf() deliberately does not rewrite raw fixture bytes.
    base = commit(repo)
    assert file.read_bytes() == b"first\nold\nlast\n"
    file.write_text("first\nnew\nlast\n", encoding="utf-8", newline="\n")
    (repo / "added.txt").write_text("added\n", encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    patch = tmp_path / "fixture.patch"
    diff = git(repo, "diff", "--cached", "--full-index", "--binary")
    assert b"\r" not in diff
    # Simulate a CRLF checkout of the patch, not of the upstream source.
    patch.write_bytes(diff.replace(b"\n", patch_eol))
    expected = git(repo, "write-tree")
    for _ in range(2):
        git(repo, "checkout", "--detach", "--force", base)
        patches.apply_patch(repo, patch)
        assert git(repo, "write-tree") == expected
        assert file.read_bytes() == b"first\nnew\nlast\n"
        assert (repo / "added.txt").read_bytes() == b"added\n"
        with pytest.raises(subprocess.CalledProcessError):
            patches.apply_patch(repo, patch)
        assert git(repo, "write-tree") == expected
    git(repo, "checkout", "--detach", "--force", base)
    file.write_text("first\nchanged upstream\nlast\n", encoding="utf-8", newline="\n")
    commit(repo)
    before = git(repo, "write-tree")
    with pytest.raises(subprocess.CalledProcessError):
        patches.apply_patch(repo, patch)
    assert git(repo, "write-tree") == before
    assert not (repo / "added.txt").exists()


def test_overlay_rejects_stale_port_tree_and_keeps_registry_clean(tmp_path, monkeypatch):
    registry = repository(tmp_path / "registry")
    port = registry / "ports/example"
    port.mkdir(parents=True)
    (port / "vcpkg.json").write_text('{"name":"example","version":"1"}\n', encoding="utf-8", newline="\n")
    file = port / "portfile.cmake"
    file.write_text("before\nold\nafter\n", encoding="utf-8", newline="\n")
    baseline = commit(registry)
    tree = git(registry, "rev-parse", "HEAD:ports/example").decode().strip()
    file.write_text("before\nnew\nafter\n", encoding="utf-8", newline="\n")
    git(registry, "add", "-A")
    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()
    patch = patch_dir / "example.patch"
    patch.write_bytes(git(registry, "diff", "--cached", "--relative=ports/example", "--full-index", "--", "ports/example"))
    git(registry, "checkout", "--detach", "--force", baseline)
    monkeypatch.setattr(patches, "PATCH_ROOT", patch_dir)
    monkeypatch.setattr(patches, "load_manifest",
                        lambda: {"ports": {"example": {"tree": tree, "patches": ["example.patch"]}}})
    monkeypatch.setattr(patches, "registry_baseline", lambda: baseline)
    overlay = patches.prepare_ports(tmp_path / "work", registry)
    assert (overlay / "example/portfile.cmake").read_bytes() == b"before\nnew\nafter\n"
    assert not (overlay / "example/.git").exists()
    assert not git(registry, "status", "--porcelain")
    assert file.read_bytes() == b"before\nold\nafter\n"

    # Also rebuild an already-generated overlay, including a leftover Git
    # object from an interrupted attempt. Never modify the upstream registry.
    stale_git = repository(overlay / "example/.git-fixture")
    (stale_git / "tracked.txt").write_bytes(b"old")
    commit(stale_git)
    (overlay / "example" / "stale.txt").write_bytes(b"stale")
    assert patches.prepare_ports(tmp_path / "work", registry) == overlay
    assert (overlay / "example/portfile.cmake").read_bytes() == b"before\nnew\nafter\n"
    assert not (overlay / "example/.git").exists()
    assert not (overlay / "example/.git-fixture").exists()
    assert not (overlay / "example/stale.txt").exists()
    assert not git(registry, "status", "--porcelain")

    file.write_text("before\nupstream version 2\nafter\n", encoding="utf-8", newline="\n")
    newer = commit(registry)
    monkeypatch.setattr(patches, "registry_baseline", lambda: newer)
    with pytest.raises(RuntimeError, match="changed at the selected baseline"):
        patches.prepare_ports(tmp_path / "work", registry)
    assert (overlay / "example/portfile.cmake").read_bytes() == b"before\nnew\nafter\n"

@pytest.mark.skipif(os.name != "nt", reason="Windows read-only deletion semantics")
def test_remove_generated_readonly_git_object(tmp_path):
    generated = tmp_path / "generated"
    generated.mkdir()
    obj = generated / "object"
    obj.write_bytes(b"fixture")
    obj.chmod(stat.S_IREAD)
    assert obj.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
    with pytest.raises(PermissionError):
        obj.unlink()
    patches.remove_generated_tree(generated)
    assert not generated.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows read-only deletion semantics")
def test_readonly_retry_does_not_hide_other_access_denied(tmp_path):
    writable = tmp_path / "writable"
    writable.write_bytes(b"must not modify")
    error = PermissionError(13, "simulated access denied", str(writable), 5)
    with pytest.raises(PermissionError) as caught:
        patches._retry_readonly_unlink(os.unlink, str(writable), error)
    assert caught.value is error
    assert writable.read_bytes() == b"must not modify"
    assert not writable.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
