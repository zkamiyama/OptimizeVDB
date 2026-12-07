import copy

import pytest

from scripts import cross_dependency_matrix as m


PLAN = """
The following packages will be built and installed:
    blosc:ovdb-x64-windows-clang@1.21.7
  * libpng:ovdb-x64-windows-clang@1.6.59#1 -- /some/overlay/libpng
    boost-iostreams[bzip2,core,lzma,zlib,zstd]:ovdb-x64-windows-clang@1.92.0
  * vcpkg-cmake:x64-linux@2026-11-09
Additional packages (*) will be modified to complete this operation.
"""


def test_plan_and_exact_feature_manifest():
    full = m.parse_plan(PLAN)
    assert len(full) == 4
    port = next(p for p in full if p["name"] == "boost-iostreams")
    assert port["features"] == ["bzip2", "lzma", "zlib", "zstd"]
    manifest = m.case_manifest({"builtin-baseline": "pin", "overrides": [{"name": "x"}]}, port)
    assert manifest["builtin-baseline"] == "pin"
    assert manifest["dependencies"] == [{"name": "boost-iostreams", "host": False,
                                          "default-features": False, "features": port["features"]}]
    host = next(p for p in full if p["triplet"] == m.HOST)
    assert m.case_manifest({}, host)["dependencies"][0]["host"] is True
    m.check_case_plan(full, [port, host], port)
    wrong = copy.deepcopy(port)
    wrong["features"] = []
    with pytest.raises(RuntimeError, match="exact full plan"):
        m.check_case_plan(full, [wrong, host], port)
    wrong = copy.deepcopy(host)
    wrong["version"] = "different"
    with pytest.raises(RuntimeError, match="dependency differs"):
        m.check_case_plan(full, [port, wrong], port)


def test_plan_fails_closed():
    with pytest.raises(RuntimeError, match="No packages"):
        m.parse_plan("No packages")
    with pytest.raises(RuntimeError, match="Duplicate"):
        m.parse_plan(PLAN + PLAN)
    with pytest.raises(RuntimeError, match="Unexpected"):
        m.parse_plan("foo:x64-windows@1.0")


def test_coverage_and_blocked_status(tmp_path):
    full = m.parse_plan(PLAN)
    for index in range(m.SHARDS):
        cases = [{"target": target, "status": "passed", "detail": {}}
                 for target in full[index::m.SHARDS]]
        m.write_json(tmp_path / f"shard-{index}.json", {
            "schema": 1, "shard": index, "shards": m.SHARDS, "sha": "commit",
            "plan": full, "plan_sha256": m.plan_hash(full), "cases": cases})
    result = m.collect(tmp_path, "commit")
    assert result["expected"] == result["counts"]["passed"] == 4
    assert not result["problems"]
    (tmp_path / "shard-0.json").unlink()
    result = m.collect(tmp_path, "commit")
    assert result["counts"]["incomplete"] == 1 and result["problems"]
    target = full[0]
    assert m.outcome(target, {"failures": [{"port": target["name"],
        "triplet": target["triplet"], "status": "CASCADED_DUE_TO_MISSING_DEPENDENCIES"}]}) == "blocked"
    assert m.outcome(target, {"failures": []}) == "incomplete"


def test_installed_status_requires_features(tmp_path):
    port = {"name": "example", "triplet": m.TARGET, "features": ["extra"]}
    status = tmp_path / "status"
    core = f"Package: example\nArchitecture: {m.TARGET}\nStatus: install ok installed\n"
    status.write_text(core)
    assert not m.installed(status, port)
    status.write_text(core + "\n" + core + "Feature: extra\n")
    assert m.installed(status, port)
