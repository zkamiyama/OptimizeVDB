import os
from pathlib import Path

import pytest

from scripts.package_environment import clean_runtime_env


@pytest.mark.parametrize("root_key,path_key", [("SYSTEMROOT", "PATH"), ("SystemRoot", "Path"), ("systemroot", "path")])
def test_windows_environment_keys_and_isolation(tmp_path, root_key, path_key):
    system = tmp_path / "Windows"
    payload = tmp_path / "payload"
    source = {root_key: str(system), path_key: "foreign;pixi;cuda", "PythonPath": "build",
              "Qt_Plugin_Path": "foreign", "OptimizeVDB_Renderer": "foreign", "LocalAppData": "user-data"}
    before = source.copy()
    env = clean_runtime_env(payload, environ=source, windows=True)
    assert env["SYSTEMROOT"] == str(system)
    assert env["PATH"].split(";") == [str(payload), str(system / "System32"), str(system)]
    assert env["LOCALAPPDATA"] == "user-data"
    assert env["QT_QPA_PLATFORM"] == "offscreen"
    assert not {"PYTHONPATH", "QT_PLUGIN_PATH", "OPTIMIZEVDB_RENDERER"} & env.keys()
    assert source == before


def test_windows_requires_systemroot():
    with pytest.raises(RuntimeError, match="SYSTEMROOT is required"):
        clean_runtime_env(environ={"Path": "foreign"}, windows=True)


def test_posix_preserves_case_and_filters_development_paths():
    env = clean_runtime_env("/payload", environ={"PATH": "/usr/bin:/x/.pixi/bin:/opt/conda/bin::/bin",
        "LD_LIBRARY_PATH": "/build", "PYTHONPATH": "/build", "Path": "case-sensitive"}, windows=False)
    assert env["PATH"] == "/payload:/usr/bin:/bin"
    assert env["Path"] == "case-sensitive"
    assert "LD_LIBRARY_PATH" not in env and "PYTHONPATH" not in env


def test_actual_runner_environment(tmp_path):
    env = clean_runtime_env(tmp_path)
    assert env["QT_QPA_PLATFORM"] == "offscreen"
    if os.name == "nt":
        root = Path(os.environ["SYSTEMROOT"])
        assert (root / "System32").is_dir()
        assert env["PATH"].split(";") == [str(tmp_path), str(root / "System32"), str(root)]
    else:
        assert env["PATH"].split(":")[0] == str(tmp_path)
