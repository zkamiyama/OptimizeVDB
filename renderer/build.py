"""Build the pinned standalone Cycles adapter; no Blender checkout or SDK download."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PIN = (HERE / "cycles-pin.txt").read_text().strip()

def run(*args, cwd=ROOT):
    subprocess.run([str(a) for a in args], check=True, cwd=cwd)

def build(backends, jobs, extra):
    checkout = ROOT / "build" / "cycles-src"
    checkout.parent.mkdir(exist_ok=True)
    if not checkout.exists():
        run("git", "init", checkout)
        run("git", "remote", "add", "origin", "https://github.com/blender/cycles.git", cwd=checkout)
    run("git", "fetch", "--depth", "1", "origin", PIN, cwd=checkout)
    run("git", "checkout", "--detach", "--force", PIN, cwd=checkout)
    run("git", "restore", "--source", PIN, "--", "src/app/CMakeLists.txt", cwd=checkout)
    run("git", "submodule", "update", "--init", "--recursive", "--depth", "1", cwd=checkout)
    app = checkout / "src/app"
    shutil.copy2(HERE / "worker.cpp", app / "optimizevdb_render_worker.cpp")
    with (app / "CMakeLists.txt").open("a", encoding="utf-8") as f:
        f.write((HERE / "CMakeLists.append.txt").read_text(encoding="utf-8"))
    tag = "-".join(sorted(backends))
    build_dir = ROOT / "build" / f"cycles-{tag}"
    dest = ROOT / "build" / f"renderer-{tag}"
    prefix = Path(sys.prefix) / ("Library" if os.name == "nt" else "")
    flags = {
        "WITH_LIBS_PRECOMPILED": False, "WITH_CYCLES_STANDALONE_GUI": False,
        "WITH_CYCLES_OPENVDB": True, "WITH_CYCLES_NANOVDB": True,
        "WITH_CYCLES_OSL": False, "WITH_CYCLES_USD": False,
        "WITH_CYCLES_ALEMBIC": False, "WITH_CYCLES_OPENSUBDIV": False,
        "WITH_CYCLES_EMBREE": False, "WITH_CYCLES_OPENIMAGEDENOISE": False,
        "WITH_CYCLES_HYDRA_RENDER_DELEGATE": False,
        "WITH_CYCLES_DEVICE_CUDA": "CUDA" in backends,
        "WITH_CYCLES_DEVICE_OPTIX": "OPTIX" in backends,
        "WITH_CYCLES_CUDA_BINARIES": "CUDA" in backends,
        "WITH_CYCLES_DEVICE_HIP": "HIP" in backends,
        "WITH_CYCLES_HIP_BINARIES": "HIP" in backends,
        "WITH_CYCLES_DEVICE_ONEAPI": "ONEAPI" in backends,
        "WITH_CYCLES_ONEAPI_BINARIES": "ONEAPI" in backends,
        "WITH_CYCLES_DEVICE_METAL": "METAL" in backends,
    }
    run("cmake","-S",checkout,"-B",build_dir,"-G","Ninja",
        "-DCMAKE_BUILD_TYPE=Release",f"-DCMAKE_PREFIX_PATH={prefix}",
        f"-DCMAKE_INSTALL_PREFIX={dest}", "-DBUILD_TESTING=OFF",
        *(f"-D{k}={'ON' if v else 'OFF'}" for k,v in flags.items()), *extra)
    run("cmake","--build",build_dir,"--parallel",str(jobs))
    run("cmake","--install",build_dir)
    print(f"Renderer install: {dest}")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--backends",nargs="+",choices=["CPU","CUDA","OPTIX","HIP","ONEAPI","METAL"],default=["CPU"])
    p.add_argument("--jobs",type=int,default=2)
    p.add_argument("--cmake",action="append",default=[],help="Additional CMake -D argument (SDK path etc.)")
    a=p.parse_args()
    build(set(a.backends)|{"CPU"},a.jobs,a.cmake)
