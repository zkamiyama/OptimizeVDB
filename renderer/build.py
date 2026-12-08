"""Build pinned hdCycles and an OpenUSD-only headless renderer host."""
import argparse
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PIN = (HERE / "cycles-pin.txt").read_text().strip()

def run(*args, cwd=ROOT):
    subprocess.run([str(a) for a in args], check=True, cwd=cwd)

def architecture_args(prefix: Path, system: str, machine: str) -> list[str]:
    """Match the native compiler target and locate conda-forge's nested SSE2NEON header."""
    if system != "darwin":
        return []
    arch = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "x86_64"}.get(machine.lower())
    if arch is None:
        raise RuntimeError(f"Unsupported macOS architecture: {machine}")
    args = [f"-DCMAKE_OSX_ARCHITECTURES:STRING={arch}"]
    if arch == "arm64":
        # conda-forge installs include/sse2neon/sse2neon.h.
        # Upstream Findsse2neon only looks for sse2neon.h in include/.
        candidates = (prefix / "include/sse2neon", prefix / "include")
        directory = next((p for p in candidates if (p / "sse2neon.h").is_file()), None)
        if directory is None:
            raise RuntimeError("Apple Silicon requires SSE2NEON in the active renderer Pixi environment")
        args.append(f"-DSSE2NEON_INCLUDE_DIR:PATH={directory}")
    return args


def configure_upstream(source: str) -> str:
    """Install CPU baseline and explicit-linkage guards for the pinned Cycles root."""
    marker = "add_subdirectory(src)"
    if source.count(marker) != 1:
        raise RuntimeError("Pinned Cycles CMake layout changed; review compatibility patch")
    # Conda-forge provides tbb.lib; oneTBB's MSVC header implicitly requests
    # tbb12.lib. Cycles already explicitly links the discovered TBB library.
    # This must cover all Cycles translation units, not only the adapter.
    return source.replace(marker, """include("${CMAKE_CURRENT_SOURCE_DIR}/optimizevdb-cpu-baseline.cmake")
ovdb_apply_cpu_baseline()

if(MSVC)
  add_compile_definitions(__TBB_NO_IMPLICIT_LINKAGE=1)
endif()

# The Linux conda-forge OpenUSD SDK is compiled with GCC. Its public
# TfHashMap/TfHashSet headers otherwise select a different base class
# under Clang, even when the C++ standard library is still libstdc++.
if(OPTIMIZEVDB_USD_GNU_STL_ABI AND CMAKE_SYSTEM_NAME STREQUAL "Linux"
   AND CMAKE_CXX_COMPILER_ID MATCHES "^Clang$")
  add_compile_definitions(ARCH_HAS_GNU_STL_EXTENSIONS=1)
endif()

""" + marker, 1)


def build(backends, jobs, extra, sdk_root=None):
    checkout = ROOT / "build" / "cycles-src"
    checkout.parent.mkdir(exist_ok=True)
    if not checkout.exists():
        run("git", "init", checkout)
        run("git", "remote", "add", "origin", "https://github.com/blender/cycles.git", cwd=checkout)
    run("git", "fetch", "--depth", "1", "origin", PIN, cwd=checkout)
    run("git", "checkout", "--detach", "--force", PIN, cwd=checkout)
    from hydra_patches import PATCHES, apply
    external=checkout/"src/cmake/external_libs.cmake"
    run("git", "restore", "--source", PIN, "--", "CMakeLists.txt", "src/app/CMakeLists.txt",
        *PATCHES, cwd=checkout)
    apply(checkout)
    if sdk_root is not None:
        from hydra_patches import replace_once
        external.write_text(replace_once(external.read_text(encoding="utf-8"),
            "  set(WITH_PYTHON ON)", "  set(WITH_PYTHON OFF)"), encoding="utf-8")
    shutil.copy2(ROOT / "sdk/toolchains/cpu-baseline.cmake",
                 checkout / "optimizevdb-cpu-baseline.cmake")
    root_cmake = checkout / "CMakeLists.txt"
    root_cmake.write_text(configure_upstream(root_cmake.read_text(encoding="utf-8")), encoding="utf-8")
    run("git", "submodule", "update", "--init", "--recursive", "--depth", "1", cwd=checkout)
    app = checkout / "src/app"
    shutil.copy2(HERE / "worker.cpp", app / "optimizevdb_render_worker.cpp")
    shutil.copy2(ROOT/"packaging/windows-utf8.manifest", app/"optimizevdb-windows.manifest")
    shutil.copy2(HERE/"usd_abi_probe.cpp", app/"optimizevdb_usd_abi_probe.cpp")
    with (app / "CMakeLists.txt").open("a", encoding="utf-8") as f:
        f.write((HERE / "CMakeLists.append.txt").read_text(encoding="utf-8"))
    tag = "-".join(sorted(backends))
    build_dir = ROOT / "build" / (f"cycles-sdk-{tag}" if sdk_root else f"cycles-{tag}")
    dest = ROOT / "build" / (f"renderer-sdk-{tag}" if sdk_root else f"renderer-{tag}")
    prefix = Path(sys.prefix) / ("Library" if os.name == "nt" else "")
    cmake_prefix = [f"-DCMAKE_PREFIX_PATH={prefix}"]
    if sdk_root is None and backends == {"CPU"}:
        sys.path.insert(0, str(ROOT))
        from scripts.build_config import cmake_args as fast_args
        cmake_prefix += fast_args()
    linux_pixi_usd = sdk_root is None and sys.platform.startswith("linux")
    if linux_pixi_usd:
        cmake_prefix.append("-DOPTIMIZEVDB_USD_GNU_STL_ABI=ON")
    cross_build = False
    if sdk_root is not None:
        sys.path.insert(0, str(ROOT))
        from scripts.build_sdk import cmake_args, cross_host
        cross_build = cross_host()
        if (os.name != "nt" and not cross_build) or backends != {"CPU"}:
            raise RuntimeError("The source SDK is a Windows CPU target")
        prefix=sdk_root/"install"
        cmake_prefix=cmake_args(sdk_root)+["-DOPTIMIZEVDB_SDK_NO_PYTHON=ON"]
    flags = {
        "WITH_LIBS_PRECOMPILED": False, "WITH_CYCLES_STANDALONE_GUI": False,
        "WITH_CYCLES_OPENVDB": True, "WITH_CYCLES_NANOVDB": True,
        "WITH_CYCLES_OSL": False, "WITH_CYCLES_USD": True,
        "WITH_CYCLES_ALEMBIC": False, "WITH_CYCLES_OPENSUBDIV": False,
        "WITH_CYCLES_EMBREE": False, "WITH_CYCLES_OPENIMAGEDENOISE": False,
        "WITH_CYCLES_HYDRA_RENDER_DELEGATE": True,
        "WITH_CYCLES_DEVICE_CUDA": "CUDA" in backends,
        "WITH_CYCLES_DEVICE_OPTIX": "OPTIX" in backends,
        "WITH_CYCLES_CUDA_BINARIES": "CUDA" in backends,
        "WITH_CYCLES_DEVICE_HIP": "HIP" in backends,
        "WITH_CYCLES_HIP_BINARIES": "HIP" in backends,
        "WITH_CYCLES_DEVICE_ONEAPI": "ONEAPI" in backends,
        "WITH_CYCLES_ONEAPI_BINARIES": "ONEAPI" in backends,
        "WITH_CYCLES_DEVICE_METAL": "METAL" in backends,
    }
    debug_symbols = sdk_root is None and sys.platform.startswith("linux") and os.environ.get("OPTIMIZEVDB_RENDER_DEBUG_SYMBOLS") == "1"
    build_type = "RelWithDebInfo" if debug_symbols else "Release"
    debug_args = ["-DCMAKE_CXX_FLAGS_RELWITHDEBINFO=-O2 -g1 -DNDEBUG"] if debug_symbols else []
    run("cmake","-S",checkout,"-B",build_dir,"-G","Ninja",
        f"-DCMAKE_BUILD_TYPE={build_type}",*cmake_prefix, *debug_args,
        f"-DCMAKE_INSTALL_PREFIX={dest}", "-DBUILD_TESTING=OFF",
        f"-DPXR_ROOT={prefix.as_posix()}", f"-DPython3_EXECUTABLE={Path(sys.executable).as_posix()}",
        f"-DPython_EXECUTABLE={sys.executable}",
        *(f"-D{k}={'ON' if v else 'OFF'}" for k,v in flags.items()),
        *architecture_args(prefix, sys.platform, platform.machine()), *extra)
    if linux_pixi_usd:
        # A real C++ ABI boundary test before spending time compiling Cycles:
        # the probe constructs a settings map, passes it to the OpenUSD DLL/so,
        # then reads a value written by the library. No rendering is mocked.
        run("cmake", "--build", build_dir, "--target", "optimizevdb-usd-abi-probe",
            "--parallel", str(jobs))
        run(build_dir/"ovdb-abi-probe"/"optimizevdb-usd-abi-probe")
    # Host links only public USD/OpenVDB; hdCycles is a dynamically loaded plugin.
    # Like the source USD build, collect independent cross-build errors in
    # one run, but fail closed and never install a failed build.
    ninja_args = ("--", "-k", "0") if cross_build else ()
    run("cmake","--build",build_dir,"--target","optimizevdb-render-worker","hdCycles","--parallel",str(jobs), *ninja_args)
    run("cmake","--build",build_dir,"--parallel",str(jobs), *ninja_args)
    run("cmake","--install",build_dir)
    if os.name == "nt" and sdk_root is None:
        # Cycles installs the compiler's redist DLLs independently of Pixi.
        # Normalize before *any* proof render so the tested runtime is also
        # the runtime later used by the relocated installer.
        sys.path.insert(0, str(ROOT))
        from scripts.vc_runtime import normalize_vc_runtime
        report = normalize_vc_runtime(dest, Path(sys.prefix))
        (dest / "build-vc-runtime-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("Normalized renderer VC runtime: " + json.dumps(report), flush=True)
    if not list((dest / "hydra").rglob("plugInfo.json")):
        raise RuntimeError("Missing installed hdCycles plugin resources")
    print(f"Renderer install: {dest}")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--backends",nargs="+",choices=["CPU","CUDA","OPTIX","HIP","ONEAPI","METAL"],default=["CPU"])
    sys.path.insert(0,str(ROOT))
    from scripts.build_config import jobs
    p.add_argument("--jobs",type=int,default=jobs())
    p.add_argument("--cmake",action="append",default=[],help="Additional CMake -D argument (SDK path etc.)")
    p.add_argument("--sdk-root",type=Path,help="Use the source-built native SDK rather than Pixi C++ packages")
    a=p.parse_args()
    build(set(a.backends)|{"CPU"},a.jobs,a.cmake,a.sdk_root.resolve() if a.sdk_root else None)
