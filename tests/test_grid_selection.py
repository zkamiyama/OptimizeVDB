import pytest
from optimizevdb.service import worker_path,invoke,plan,optimize,run_jobs

def test_only_selected_grid(tmp_path):
    try:
        worker=worker_path()
    except FileNotFoundError:
        pytest.skip("native worker not built")
    source=tmp_path/"grid.vdb"
    invoke(worker,"fixture",source)
    job=plan([source])[0]
    optimize(job,worker,"half",half_grids=("density",))
    info=invoke(worker,"inspect",job.target)
    flags={g["name"]:g["save_float_as_half"] for g in info["grids"]}
    assert flags["density"] and not flags["temperature"]
    bad=plan([source],tmp_path/"bad")[0]
    with pytest.raises(RuntimeError):
        optimize(bad,worker,"half",half_grids=("missing",))
    assert not bad.target.exists()

def test_bounded_parallel_frames(tmp_path):
    try:
        worker=worker_path()
    except FileNotFoundError:
        pytest.skip("native worker not built")
    for i in range(3):
        invoke(worker,"fixture",tmp_path/f"f{i}.vdb")
    jobs=plan([tmp_path])
    result=run_jobs(jobs,worker,"preserve","auto",parallelism=2)
    assert [r["source"] for r in result]==[str(j.source) for j in jobs]
    assert all(j.target.is_file() for j in jobs)
