import io
import json
import tarfile

import pytest

from scripts import cross_artifact as c


def fixture(tmp_path):
    root = tmp_path / "cross-windows"
    for folder, names in (("sdk", c.WORKERS), ("tests", (*c.PROBES, c.TOOLCHAIN_DLL, c.REGISTRY_DLL)), ("launchers", c.LAUNCHERS)):
        (root / folder).mkdir(parents=True)
        for name in names:
            (root / folder / name).write_bytes(name.encode())
    identity = {"source": {"core.cpp": "hash"}, "compiler": "clang-cl"}
    record = c.seal(root, identity, "a" * 40)
    return root, identity, record


def test_roundtrip(tmp_path):
    root, identity, record = fixture(tmp_path)
    path = tmp_path / "payload.tar"
    digest = c.archive(root, path)
    target = tmp_path / "new" / "cross-windows"
    c.extract(path, target, digest)
    assert c.verify(target, identity["source"], record["key"]) == record


def test_reject_tampered_payload(tmp_path):
    root, identity, record = fixture(tmp_path)
    (root / "sdk" / c.WORKERS[0]).write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="inventory mismatch"):
        c.verify(root, identity["source"])


def test_reject_stale_source_and_key(tmp_path):
    root, identity, record = fixture(tmp_path)
    with pytest.raises(RuntimeError, match="source inputs differ"):
        c.verify(root, {})
    with pytest.raises(RuntimeError, match="key mismatch"):
        c.verify(root, identity["source"], "b" * 64)


def test_reject_sdk_import_library(tmp_path):
    root, _, _ = fixture(tmp_path)
    (root / "sdk" / "kernel32.lib").touch()
    with pytest.raises(RuntimeError, match="Development-only"):
        c.inventory(root)


def test_reject_wrong_archive_hash(tmp_path):
    root, _, _ = fixture(tmp_path)
    path = tmp_path / "payload.tar"
    c.archive(root, path)
    with pytest.raises(RuntimeError, match="hash mismatch"):
        c.extract(path, tmp_path / "new" / "cross-windows", "b" * 64)


@pytest.mark.parametrize("name", ["cross-windows/../escape", "other/file", "cross-windows/C:bad", "cross-windows/a\\b"])
def test_reject_unsafe_archive(tmp_path, name):
    path = tmp_path / "payload.tar"
    with tarfile.open(path, "w") as stream:
        member = tarfile.TarInfo(name)
        member.size = 1
        stream.addfile(member, io.BytesIO(b"x"))
    with pytest.raises(RuntimeError, match="Unsafe cross archive member"):
        c.extract(path, tmp_path / "cross-windows", c.digest(path))


def test_qualification_requires_real_render_and_installer(tmp_path):
    root, _, _ = fixture(tmp_path)
    proof = {"status": "qualified", "manifest_sha256": c.digest(root / c.MARKER),
             "render": {"renderer": "hdCycles", "device": {"backend": "CPU"},
                        "volume_signal": .1, "lossless_max_abs": 0, "world_spread": 0,
                        "live_scene_index": {"initial_field_loads": 1}, "toolchain_probe": "passed", "late_registry_probe": "passed"},
             "installer": {"installer_provider": "inno", "staged_smoke": "passed", "installer_smoke": "passed"}}
    c.verify_qualification(root, proof)
    proof["render"].pop("toolchain_probe")
    with pytest.raises(RuntimeError, match="Windows DLL ABI proof"):
        c.verify_qualification(root, proof)
    proof["render"]["toolchain_probe"] = "passed"
    proof["render"].pop("late_registry_probe")
    with pytest.raises(RuntimeError, match="late-loaded TfType registry proof"):
        c.verify_qualification(root, proof)
    proof["render"]["late_registry_probe"] = "passed"
    proof["installer"]["installer_smoke"] = "failed"
    with pytest.raises(RuntimeError, match="installed Inno smoke"):
        c.verify_qualification(root, proof)
    proof["installer"]["installer_smoke"] = "passed"
    proof["manifest_sha256"] = "b" * 64
    with pytest.raises(RuntimeError, match="Windows-qualified artifact"):
        c.verify_qualification(root, proof)


def test_cross_toolchain_pin_contract():
    import tomllib
    from scripts import cross_windows as w
    pin=w.TOOLCHAIN_PIN
    w.validate_sdk_versions({"crt":pin["crt"], "windows_sdk":pin["windows_sdk"]})
    with pytest.raises(RuntimeError, match="Unexpected crt"):
        w.validate_sdk_versions({"crt":"14.99", "windows_sdk":pin["windows_sdk"]})
    with pytest.raises(RuntimeError, match="Unexpected windows_sdk"):
        w.validate_sdk_versions({"crt":pin["crt"], "windows_sdk":"10.0.99999"})
    assert pin["cpu_baseline"] == "x86-64-v3"
    assert c.HEX.fullmatch(pin["sysroot_sha256"])
    assert c.HEX.fullmatch(pin["llvm_sha256"])
    assert pin["llvm_archive"]=="LLVM-"+pin["llvm"]+"-Linux-X64.tar.xz"
    with (w.ROOT/"pixi.toml").open("rb") as stream:
        deps=tomllib.load(stream)["feature"]["cross-tools"]["dependencies"]
    assert "pefile" in deps and "clang" not in deps
    base=w.llvm_bin().parent.name
    assert w.selected_llvm_member(base+"/bin/llvm-lib")
    assert w.selected_llvm_member(base+"/lib/clang/21/include/stddef.h")
    assert w.selected_llvm_member(base+"/lib/libLLVM.so.21")
    assert not w.selected_llvm_member(base+"/lib/libLLVM.a")
    assert not w.selected_llvm_member(base+"/bin/../../outside")
    assert not w.selected_llvm_member("other/bin/clang-cl")


def test_llvm_tools_reject_incomplete_distribution(tmp_path):
    from scripts import cross_windows as w
    directory=tmp_path/"bin"
    directory.mkdir()
    with pytest.raises(RuntimeError, match="lacks clang-cl"):
        w.llvm_tools(directory)



def test_missing_toolchain_binary_rejected(tmp_path):
    root, identity, record = fixture(tmp_path)
    (root/"tests"/c.TOOLCHAIN_DLL).unlink()
    c.seal(root, identity, "a"*40)
    with pytest.raises(RuntimeError, match="lacks ovdb-toolchain-dll"):
        c.verify(root, identity["source"], record["key"])

def test_missing_late_registry_dll_rejected(tmp_path):
    root, identity, record = fixture(tmp_path)
    (root/"tests"/c.REGISTRY_DLL).unlink()
    c.seal(root, identity, "a"*40)
    with pytest.raises(RuntimeError, match="lacks ovdb-usd-registry-probe"):
        c.verify(root, identity["source"], record["key"])
