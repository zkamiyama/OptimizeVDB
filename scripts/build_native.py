"""Build with the active Pixi environment (MSVC Developer shell on Windows)."""
import os
from pathlib import Path
import subprocess
import sys

from build_config import cmake_args, jobs

root = Path(__file__).resolve().parents[1]
prefix = Path(sys.prefix)
if os.name == "nt":
    prefix = prefix / "Library"
subprocess.run([
    "cmake", "-S", str(root), "-B", str(root / "build/native"), "-G", "Ninja",
    "-DCMAKE_BUILD_TYPE=Release", f"-DCMAKE_PREFIX_PATH={prefix}",
    "-DBUILD_TESTING=ON", *cmake_args(),
], check=True)
subprocess.run(["cmake", "--build", str(root / "build/native"), "--parallel", str(jobs())], check=True)
