from pathlib import Path
import pytest
from optimizevdb.service import invoke, optimize, plan, worker_path


def test_synthetic_comparison(tmp_path):
    try:
        worker = worker_path()
    except FileNotFoundError:
        pytest.skip("Native build is required; pixi run -e native test builds it")
    source = tmp_path / "煙.0001.vdb"
    invoke(worker, "fixture", source)
    job = plan([source])[0]
    result = optimize(job, worker)
    assert result["output_bytes"] > 0
    report = invoke(worker, "compare", source, job.target)
    assert len(report["grids"]) == 2
    for grid in report["grids"]:
        assert grid["active"]["max_abs"] == 0
    half_job = plan([source], tmp_path / "half")[0]
    optimize(half_job, worker, "half")
    report = invoke(worker, "compare", source, half_job.target)
    assert report["grids"][0]["active"]["max_abs"] < 0.001
