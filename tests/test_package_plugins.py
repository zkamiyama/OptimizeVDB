import json
from pathlib import Path
from scripts.package import stage_usd_plugins

def test_relocatable_usd_plugin_manifest(tmp_path):
    prefix=tmp_path/"prefix"
    root=prefix/"lib/usd"
    resources=root/"mockPlugin/resources"
    resources.mkdir(parents=True)
    (root/"plugInfo.json").write_text('{"Includes":["*/resources/"]}',encoding="utf-8")
    lib=prefix/"lib/libmock.so"
    lib.write_bytes(b"mock shared library")
    manifest={"Plugins":[{"Type":"library","Name":"mock","Root":"..",
        "ResourcePath":"resources","LibraryPath":"../../libmock.so"}]}
    (resources/"plugInfo.json").write_text("# generated schema\n"+json.dumps(manifest),encoding="utf-8")
    destination=tmp_path/"relocated/renderer"
    destination.mkdir(parents=True)
    assert stage_usd_plugins(prefix,destination)=={lib.resolve()}
    copied=destination/"usd-resources/0/mockPlugin/resources/plugInfo.json"
    data=json.loads(copied.read_text(encoding="utf-8"))
    plugin=data["Plugins"][0]
    root=(copied.parent/plugin["Root"]).resolve()
    assert (root/plugin["LibraryPath"]).resolve()==destination/"libmock.so"
    assert (root/plugin["ResourcePath"]).is_dir()
    assert (destination/"libmock.so").read_bytes()==lib.read_bytes()
