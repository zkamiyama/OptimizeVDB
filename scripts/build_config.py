"""Common build policy; prefer parallel, ABI-compatible Clang toolchains."""
import os
import shutil
import sys


def jobs():
    value = int(os.environ.get("OPTIMIZEVDB_BUILD_JOBS", min(os.cpu_count() or 2, 4)))
    if not 1 <= value <= 32:
        raise ValueError("OPTIMIZEVDB_BUILD_JOBS must be 1..32")
    return value


def cmake_args():
    if os.environ.get("OPTIMIZEVDB_FAST_BUILD") != "1":
        return []
    if sys.platform.startswith("linux"):
        # The conda Clang activation scripts retain the target sysroot and
        # libstdc++ ABI required by the qualified dependency prefix.
        cc, cxx = os.environ.get("CC"), os.environ.get("CXX")
        if not cc or not cxx or "clang" not in cxx or not shutil.which("mold"):
            raise RuntimeError("Activate the Clang/mold Pixi build environment")
        result = [f"-DCMAKE_C_COMPILER={cc}",f"-DCMAKE_CXX_COMPILER={cxx}",
                  "-DCMAKE_LINKER_TYPE=MOLD"]
        cache = shutil.which("sccache")
        if cache:
            result += [f"-DCMAKE_C_COMPILER_LAUNCHER={cache}",
                       f"-DCMAKE_CXX_COMPILER_LAUNCHER={cache}"]
        return result
    if os.name == "nt":
        if not shutil.which("clang-cl") or not shutil.which("lld-link"):
            raise RuntimeError("Activate the LLVM/VS x64 developer environment")
        return ["-DCMAKE_C_COMPILER=clang-cl","-DCMAKE_CXX_COMPILER=clang-cl",
                "-DCMAKE_LINKER_TYPE=LLD"]
    return []
