from pathlib import Path
import csv

import pytest

from scripts import system_vc as vc


def put(root, name, data=b"fixture"):
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


@pytest.mark.parametrize("name,canonical", [
    ("MSVCP140.DLL", "msvcp140.dll"),
    ("msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll", "msvcp140.dll"),
    ("VCOMP140.dll", "vcomp140.dll"),
    ("vcruntime140_threads.dll", "vcruntime140_threads.dll"),
    ("msvcrt.dll", None), ("msvcp140d.dll", None),
    ("libopenblas.dll", None),
])
def test_system_runtime_names(name, canonical):
    assert vc.runtime_name(name) == canonical


def test_import_name_only_changes_verified_slot():
    old = b"msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll"
    new = b"msvcp140.dll"
    data = bytearray(b"prefix" + old + b"\0suffix")
    vc.replace_import_name(data, 6, old, new)
    assert data == b"prefix" + (new + b"\0").ljust(len(old) + 1, b"\0") + b"suffix"
    with pytest.raises(RuntimeError, match="Invalid PE import"):
        vc.replace_import_name(data, 7, old, new)


def test_externalize_all_copies_and_update_record(tmp_path):
    alias = "msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll"
    for name in vc.REQUIRED:
        put(tmp_path, "sdk/" + name)
    put(tmp_path, "python/vcruntime140.dll")
    site = "python/Lib/site-packages/"
    put(tmp_path, site + "PySide6/VCOMP140.DLL")
    put(tmp_path, site + "numpy.libs/" + alias)
    consumer = put(tmp_path, site + "numpy.libs/openblas.dll")
    order = put(tmp_path, site + "numpy.libs/.load-order-numpy-1", (alias + "\nopenblas.dll\n").encode())
    record = put(tmp_path, site + "numpy-1.dist-info/RECORD",
                 f"numpy.libs/{alias},hash,7\nnumpy.libs/openblas.dll,hash,7\nnumpy.libs/.load-order-numpy-1,hash,7\n".encode())
    def inspect(path, aliases):
        assert aliases == {alias: "msvcp140.dll"}
        if path == consumer:
            path.write_bytes(b"modified")
            return {"msvcp140.dll"}, [{"from": alias, "to": "msvcp140.dll"}]
        return set(), []
    prerequisite, changes = vc.externalize_tree(tmp_path, version_of=lambda _: (14, 52, 37029, 0), inspect_pe=inspect)
    vc.assert_no_redistributables(tmp_path)
    assert prerequisite["required"]["msvcp140.dll"] == "14.52.37029.0"
    assert prerequisite["required"]["vcomp140.dll"] == "14.52.37029.0"
    assert site + "numpy.libs/" + alias in changes["removed"]
    assert order.read_bytes() == b"openblas.dll\n"
    with record.open(newline="") as stream:
        rows = list(csv.reader(stream))
    assert len(rows) == 2
    assert rows[0][1].startswith("sha256=")
    assert rows[0][2] == str(len(b"modified"))


def test_forbidden_runtime_guard(tmp_path):
    for name in ("vc_redist.x64.exe", "msvcp140d.dll", "VCOMP140.DLL", "ucrtbase.dll"):
        path = put(tmp_path, "nested/" + name)
        with pytest.raises(RuntimeError, match="Microsoft runtime binaries"):
            vc.assert_no_redistributables(tmp_path)
        path.unlink()
    put(tmp_path, "nested/libopenblas.dll")
    vc.assert_no_redistributables(tmp_path)


def test_unknown_redistributable_is_not_silently_deleted(tmp_path):
    path = put(tmp_path, "nested/msvcp140d.dll")
    with pytest.raises(RuntimeError, match="Unrecognized"):
        vc.externalize_tree(tmp_path)
    assert path.is_file()


def test_prerequisite_must_point_to_microsoft_and_known_files():
    spec = {"provider": vc.PROVIDER, "url": vc.URL,
            "required": {name: "14.52.37029.0" for name in vc.REQUIRED}}
    assert vc.validate_prerequisite(spec) == spec
    with pytest.raises(RuntimeError):
        vc.validate_prerequisite(dict(spec, url="https://example.org/runtime.exe"))
    with pytest.raises(RuntimeError):
        vc.validate_prerequisite(dict(spec, required={"../bad.dll": "14.52.37029.0"}))
