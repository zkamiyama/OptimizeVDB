import hashlib
from pathlib import Path

import pytest

from optimizevdb import service


def test_plan_sequence_and_nonrecursive(tmp_path):
    for name in ("煙.0002.vdb", "煙.0001.vdb", "note.txt"):
        (tmp_path / name).write_bytes(b"source")
    sub = tmp_path / "Optimized"
    sub.mkdir()
    (sub / "old.vdb").write_bytes(b"old")
    jobs = service.plan([tmp_path])
    assert [j.source.name for j in jobs] == ["煙.0001.vdb", "煙.0002.vdb"]
    assert all(j.target.parent == sub for j in jobs)


def test_no_overwrite_or_in_place(tmp_path):
    source = tmp_path / "a.vdb"
    source.write_bytes(b"original")
    with pytest.raises(ValueError):
        service.plan([source], tmp_path)
    target = tmp_path / "Optimized"
    target.mkdir()
    (target / source.name).write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        service.plan([source])


def test_collision_across_directories(tmp_path):
    sources = []
    for dirname in ("a", "b"):
        d = tmp_path / dirname
        d.mkdir()
        f = d / "same.vdb"
        f.write_bytes(b"source")
        sources.append(f)
    with pytest.raises(ValueError):
        service.plan(sources, tmp_path / "out")


def test_publish_and_preserve_original(tmp_path, monkeypatch):
    src = tmp_path / "煙.vdb"
    src.write_bytes(b"source")
    digest = hashlib.sha256(src.read_bytes()).digest()
    job = service.plan([src])[0]

    def fake(worker, command, input_path, output_path, precision, compression):
        assert command == "rewrite"
        assert input_path == src
        Path(output_path).write_bytes(b"new")
        return {"schema": 1, "output_bytes": 3, "input_bytes": 6}
    monkeypatch.setattr(service, "invoke", fake)
    result = service.optimize(job, Path("worker"))
    assert result["output_bytes"] == 3
    assert job.target.read_bytes() == b"new"
    assert hashlib.sha256(src.read_bytes()).digest() == digest
    assert not list(job.target.parent.glob(".optimizevdb-*"))
    with pytest.raises(FileExistsError):
        service.optimize(job, Path("worker"))


def test_worker_failure_cleans_staging(tmp_path, monkeypatch):
    src = tmp_path / "a.vdb"
    src.write_bytes(b"source")
    job = service.plan([src])[0]

    def fake(worker, command, input_path, output_path, precision, compression):
        Path(output_path).write_bytes(b"partial")
        raise RuntimeError("worker failure")
    monkeypatch.setattr(service, "invoke", fake)
    with pytest.raises(RuntimeError):
        service.optimize(job, Path("worker"))
    assert not job.target.exists()
    assert not list(job.target.parent.glob(".optimizevdb-*"))
    assert src.read_bytes() == b"source"
