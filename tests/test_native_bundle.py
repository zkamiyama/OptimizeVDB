import json
from pathlib import Path

import pytest

from scripts import native_bundle as bundle


def fixture(root):
    root.mkdir()
    suffix=".exe" if bundle.os.name=="nt" else ""
    for folder,name in (("native","optimizevdb-worker"),("renderer","optimizevdb-render-worker")):
        (root/folder).mkdir()
        (root/folder/(name+suffix)).write_bytes(b"worker")
    (root/"qualified-render.json").write_text(json.dumps({
        "renderer":"hdCycles","device":{"backend":"CPU"},"volume_signal":.1,
        "lossless_max_abs":0,"world_spread":0,"live_scene_index":{"initial_field_loads":1}}))
    record={"target":bundle.target(),"key":"sdk-a","status":"qualified","files":bundle.inventory(root)}
    (root/bundle.MARKER).write_text(json.dumps(record))
    return record


def test_bundle_roundtrip(tmp_path):
    root=tmp_path/"bundle"
    expected=fixture(root)
    assert bundle.verify(root,"sdk-a")==expected
    app=tmp_path/"app"
    app.mkdir()
    bundle.copy_verified(root,app)
    assert bundle.verify(app,"sdk-a")==expected


def test_bundle_wrong_key_and_modified_data(tmp_path):
    root=tmp_path/"bundle"
    fixture(root)
    with pytest.raises(RuntimeError,match="identity mismatch"):
        bundle.verify(root,"sdk-b")
    next((root/"native").iterdir()).write_bytes(b"modified")
    with pytest.raises(RuntimeError,match="inventory mismatch"):
        bundle.verify(root)


def test_bundle_rejects_unqualified(tmp_path):
    root=tmp_path/"bundle"
    record=fixture(root)
    record["status"]="qualifying"
    (root/bundle.MARKER).write_text(json.dumps(record))
    with pytest.raises(RuntimeError,match="Unqualified"):
        bundle.verify(root)


def test_archive_preserves_worker_permissions(tmp_path):
    root=tmp_path/"bundle"
    fixture(root)
    worker=next((root/"native").iterdir())
    worker.chmod(0o755)
    archive=tmp_path/"native.tar"
    bundle.archive_bundle(root,archive)
    target=tmp_path/"extracted"/"qualified-native"
    bundle.extract_bundle(archive,target)
    assert bundle.verify(target)["key"]=="sdk-a"
    if bundle.os.name!="nt":
        assert next((target/"native").iterdir()).stat().st_mode & 0o111


def test_consumer_requires_manifest_digest(tmp_path):
    root=tmp_path/"bundle"
    fixture(root)
    with pytest.raises(RuntimeError,match="manifest SHA-256"):
        bundle.verify_consumer(root,"a"*64,"b"*64)
