"""Windows-first source-built native SDK. Pixi supplies tools, not C++ libraries."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

from optimizevdb.sdk_runtime import library_dirs, plugin_dirs
from optimizevdb.worker_process import windows_worker_environment
from scripts import sdk_layout
from scripts.package_environment import clean_runtime_env
from scripts.windows_dependencies import resolve_dependencies
from scripts.vc_runtime import is_vc_runtime

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "sdk"
DEFAULT = ROOT / "build/sdk"
TRIPLET = "ovdb-x64-windows"
CROSS_TRIPLET = "ovdb-x64-windows-clang"


def cross_host():
    return sys.platform.startswith("linux") and bool(os.environ.get("OVDB_XWIN_ROOT"))


def triplet():
    return CROSS_TRIPLET if cross_host() else TRIPLET


def host_triplet():
    return "x64-linux" if cross_host() else "x64-windows"
PINS = json.loads((SPEC / "sources.json").read_text(encoding="utf-8"))


def run(*args, cwd=ROOT, env=None, capture=False):
    print("+ " + ascii([str(a) for a in args]), flush=True)
    try:
        return subprocess.run([str(a) for a in args], cwd=cwd, env=env, check=True,
                              text=True, encoding="utf-8", errors="replace", capture_output=capture)
    except subprocess.CalledProcessError as error:
        if capture:
            print(ascii(error.stdout), ascii(error.stderr), flush=True)
        raise


def dependency_prefix(root):
    return root / "deps" / triplet()


def cmake_args(root):
    return [
        f"-DCMAKE_TOOLCHAIN_FILE={root / 'src/vcpkg/scripts/buildsystems/vcpkg.cmake'}",
        "-DVCPKG_MANIFEST_MODE=OFF",
        f"-DVCPKG_INSTALLED_DIR={root / 'deps'}",
        f"-DVCPKG_TARGET_TRIPLET={triplet()}",
        f"-DVCPKG_HOST_TRIPLET={host_triplet()}",
        f"-DVCPKG_OVERLAY_TRIPLETS={SPEC / 'triplets'}",
        f"-DCMAKE_PREFIX_PATH={root / 'install'};{dependency_prefix(root)}",
        "-DCMAKE_FIND_USE_CMAKE_ENVIRONMENT_PATH=OFF",
        "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=OFF",
        "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=OFF",
        "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreadedDLL",
        *([f"-DVCPKG_CHAINLOAD_TOOLCHAIN_FILE={SPEC/'toolchains/windows-clang.cmake'}",
           f"-DOVDB_TARGET_PREFIX={root/'install'}",
           f"-DOVDB_XWIN_ROOT={os.environ['OVDB_XWIN_ROOT']}",
           f"-DOVDB_SDK_HEADER_OVERLAY={os.environ['OVDB_SDK_HEADER_OVERLAY']}",
           f"-DOVDB_SDK_LIBRARY_OVERLAY={os.environ['OVDB_SDK_LIBRARY_OVERLAY']}"] if cross_host() else
          ["-DCMAKE_C_FLAGS_INIT=/arch:AVX2", "-DCMAKE_CXX_FLAGS_INIT=/arch:AVX2"]),
    ]


def checkout(root, name):
    pin = PINS[name]
    path = root / "src" / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        if name == "vcpkg":
            # The version database can refer to historical port trees.
            run("git", "clone", "--filter=blob:none", "--no-checkout",
                "--config", "core.longpaths=true", pin["url"], path)
        else:
            run("git", "init", path)
            run("git", "config", "core.longpaths", "true", cwd=path)
            run("git", "remote", "add", "origin", pin["url"], cwd=path)
    if name == "openusd":
        # Do not inherit Git for Windows' autocrlf or a previous cache's EOL settings.
        run("git", "config", "--local", "core.autocrlf", "false", cwd=path)
        run("git", "config", "--local", "core.eol", "lf", cwd=path)
    present = subprocess.run(["git", "cat-file", "-e", pin["sha"]+"^{commit}"],
                             cwd=path, capture_output=True).returncode == 0
    if not present:
        run("git", "fetch", "--depth", "1", "origin", pin["sha"], cwd=path)
    run("git", "checkout", "--detach", "--force", pin["sha"], cwd=path)
    actual = run("git", "rev-parse", "HEAD", cwd=path, capture=True).stdout.strip()
    if actual != pin["sha"]:
        raise RuntimeError(f"Source pin mismatch for {name}")
    return path


def apply_openusd_backport(usd, patch):
    # Git apply treats CR bytes in a patch's context as literal content. The
    # checked-in upstream patch is LF; normalize a legacy CRLF checkout too.
    data = patch.read_bytes().replace(b"\r\n", b"\n")
    with tempfile.TemporaryDirectory(prefix="ovdb-usd-patch-") as temp:
        normalized = Path(temp) / patch.name
        normalized.write_bytes(data)
        run("git", "apply", "--check", "--index", "--verbose", normalized, cwd=usd)
        run("git", "apply", "--index", "--verbose", normalized, cwd=usd)


def compiler_identity():
    if cross_host():
        from scripts.cross_windows import compiler_identity as cross_identity
        return cross_identity()
    cl = shutil.which("cl.exe")
    if sys.platform != "win32" or not cl or os.environ.get("VSCMD_ARG_TGT_ARCH", "").lower() != "x64":
        raise RuntimeError("Use the x64 VS 2022 developer environment for the Windows SDK proof")
    return {"cl_sha256": sdk_layout.digest(Path(cl)),
            "toolset": os.environ["VCToolsVersion"],
            "windows_sdk": os.environ["WindowsSDKVersion"],
            "cmake": run("cmake", "--version", capture=True).stdout.splitlines()[0],
            "ninja": run("ninja", "--version", capture=True).stdout.strip()}


def sdk_identity():
    inputs = [p for p in sorted(SPEC.rglob("*")) if p.is_file()]
    inputs += [ROOT / "scripts/build_sdk.py", ROOT / "scripts/sdk_layout.py",
               ROOT / "scripts/sdk_header_overlay.py", ROOT / "scripts/cross_windows.py",
               ROOT / "optimizevdb/sdk_runtime.py", ROOT / "pixi.toml"]
    record = {"compiler": compiler_identity(), "sources": PINS,
              "inputs": {p.relative_to(ROOT).as_posix(): sdk_layout.digest(p) for p in inputs}}
    record["fingerprint"] = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return record


def configure(root, source, name, jobs, options, install=True, first_targets=(), keep_going=False):
    build = root / name
    run("cmake", "-S", source, "-B", build, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
        *cmake_args(root), f"-DCMAKE_INSTALL_PREFIX={root / 'install'}", *options)
    ninja_args = ("--", "-k", "0") if keep_going else ()
    if first_targets:
        # Compile the affected upstream target before the full SDK build.
        run("cmake", "--build", build, "--parallel", str(jobs), "--target", *first_targets, *ninja_args)
    run("cmake", "--build", build, "--parallel", str(jobs), *ninja_args)
    if install:
        run("cmake", "--install", build)
    return build


def redist(root):
    path = Path(os.environ["VCToolsRedistDir"]) / "x64"
    crt = sorted(path.glob("Microsoft.VC*.CRT"))
    if len(crt) != 1:
        raise RuntimeError(f"Expected one x64 MSVC redistributable directory: {crt}")
    libraries = [p for p in crt[0].glob("*.dll") if not sdk_layout.os_crt(p.name.casefold())]
    if not {"msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"} <= {p.name.casefold() for p in libraries}:
        raise RuntimeError("Incomplete compiler redistributable")
    omp = sorted(path.glob("Microsoft.VC*.OpenMP"))
    if len(omp) > 1:
        raise RuntimeError(f"Ambiguous OpenMP redistributable: {omp}")
    if omp:
        libraries.extend(omp[0].glob("*.dll"))
    for source in libraries:
        sdk_layout.copy_file(source, root / "bin" / source.name)
    return {p.name.casefold(): p for p in libraries}


def runtime_env(root):
    env = windows_worker_environment(clean_runtime_env(), [str(p) for p in library_dirs(root)])
    env["PXR_PLUGINPATH_NAME"] = os.pathsep.join(str(p) for p in plugin_dirs(root) if p.is_dir())
    env["OPTIMIZEVDB_TRACE_RENDER"] = "1"
    env["OPTIMIZEVDB_CI_BACKTRACE"] = "1"
    return env


def assemble(root, dest, metadata, executables, cycles=None):
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    sdk_layout.stage_prefix(dependency_prefix(root), dest)
    sdk_layout.stage_prefix(root / "install", dest)
    canonical = {} if cross_host() else redist(dest)
    for executable in executables:
        sdk_layout.copy_file(executable, dest / executable.name)
    if cycles is not None:
        for path in sorted(cycles.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(cycles)
            name = path.name.casefold()
            if sdk_layout.ignored(relative) or sdk_layout.os_crt(name):
                continue
            if is_vc_runtime(name) or name == "vcomp140.dll":
                if cross_host():
                    # The target validates and supplies the redistributable CRT.
                    continue
                if name not in canonical or sdk_layout.digest(path) != sdk_layout.digest(canonical[name]):
                    raise RuntimeError(f"Cycles runtime differs from the selected compiler redist: {path}")
                continue
            # USD comes from the canonical SDK, not Cycles' optional copy.
            if relative.parts[0] == "usd":
                continue
            sdk_layout.copy_file(path, dest / relative)
    report = sdk_layout.seal(dest, metadata)
    # No dependency lookup outside the runtime itself (apart from OS DLLs).
    if not cross_host():
        system32 = Path(os.environ["SYSTEMROOT"]) / "System32"
        for executable in sorted(dest.glob("*.exe")):
            resolve_dependencies(executable, dest, dest, system32)
    return report


def probe(root, identity, jobs):
    built = configure(root, SPEC / "probe", "probe-build", jobs, [], install=False)
    with tempfile.TemporaryDirectory(prefix="ovdb-sdk-stage-") as temp:
        runtime = Path(temp) / "sdk"
        assemble(root, runtime, identity, [built / "usd-stage-probe.exe"])
        completed = run(runtime / "usd-stage-probe.exe", cwd=Path(temp), env=runtime_env(runtime), capture=True)
        print(completed.stdout, completed.stderr, flush=True)
        if not all(marker in completed.stdout for marker in ("OVDB_SDK_STAGE_OK", "OVDB_SDK_ARCH_INIT_OK")):
            raise RuntimeError("OpenUSD stage probe did not produce its success marker")


def bootstrap_vcpkg(root):
    vcpkg = checkout(root, "vcpkg")
    vcpkg_exe = vcpkg / ("vcpkg" if cross_host() else "vcpkg.exe")
    if not vcpkg_exe.is_file():
        if cross_host():
            run("bash", "bootstrap-vcpkg.sh", "-disableMetrics", cwd=vcpkg)
        else:
            run("cmd.exe", "/d", "/c", "bootstrap-vcpkg.bat", "-disableMetrics", cwd=vcpkg)
    return vcpkg_exe


def prepare_toolchain(root):
    if not cross_host():
        raise RuntimeError("Windows cross toolchain probe is Linux-only")
    bootstrap_vcpkg(root)
    # Exercise the pinned vcpkg chainload and real linker before the
    # dependency graph. Do not force the MSVC runtime in the probe:
    # legacy ports must inherit the correct release configuration too.
    probe_dir = root / "toolchain-probe-build"
    stamp=root/"toolchain-build.json"
    identity=sdk_identity()["fingerprint"]
    binaries=[probe_dir/name for name in ("ovdb-toolchain-probe.exe","ovdb-toolchain-dll.dll")]
    def record():
        return {"fingerprint":identity,"binaries":{p.name:sdk_layout.digest(p) for p in binaries}}
    if stamp.is_file() and all(p.is_file() for p in binaries) and json.loads(stamp.read_text(encoding="utf-8"))==record():
        return
    stamp.unlink(missing_ok=True)
    if probe_dir.exists():
        shutil.rmtree(probe_dir)
    probe_args = [arg for arg in cmake_args(root)
                  if not arg.startswith("-DCMAKE_MSVC_RUNTIME_LIBRARY=")]
    run("cmake", "-S", SPEC / "toolchain-probe", "-B", probe_dir,
        "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release", *probe_args,
        "-DVCPKG_CRT_LINKAGE=dynamic", "-DVCPKG_TARGET_ARCHITECTURE=x64")
    run("cmake", "--build", probe_dir, "--parallel", "2")
    from scripts.windows_dependencies import read_imports
    for name in ("ovdb-toolchain-probe.exe", "ovdb-toolchain-dll.dll"):
        imports=read_imports(probe_dir/name)
        if any(x.lower() in {"msvcrtd.dll","ucrtbased.dll","vcruntime140d.dll","msvcp140d.dll"} for x in imports):
            raise RuntimeError(f"Debug CRT in cross probe: {name}")
    stamp.write_text(json.dumps(record(),indent=2)+"\n",encoding="utf-8")


# These tree objects are the exact versions selected by the pinned baseline.
# Extract and patch only these ports; never modify the downloaded registry or
# relax its version pin. Overlay content is part of the SDK input identity.
CROSS_PORT_TREES = {
    "opengl": "c3ae71738f88449ebcd781cef60d9a253fa091d4",
    "vcpkg-tool-meson": "78475c1c9137887a9451f8bb9d953c35a18df2e7",
    "libpng": "129ad6200060f2e0cce22d36b954d7dff9dc4f8a",
    "blosc": "decfcf3c48609befc884d195937456a1c9676248",
    "openexr": "12b661c259e9af7babc5e9c5ad1fde58c18d3f03",
    "libjpeg-turbo": "c6ed1937a4a4ca36b7b1d98e5da68c63d4fa8dfa",
    "hwloc": "d04b47d9100fc1fb01c6c0e09cab47cdf398645d",
    "tbb": "290e22cf60b29f52a48f868b8091866df09e5bbe",
    "openimageio": "8213376ec356a67c7f21fa11827900025e9f7c55",
}


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise RuntimeError("Pinned cross-port patch context changed: " + old[:120])
    return text.replace(old, new, 1)


def prepare_cross_ports(root, registry):
    overlay = root / "cross-ports"
    if overlay.exists():
        shutil.rmtree(overlay)
    overlay.mkdir()
    for name, tree in CROSS_PORT_TREES.items():
        dest = overlay / name
        dest.mkdir()
        # Read the historical tree itself, not a possibly modified checkout.
        raw = subprocess.check_output(["git", "archive", "--format=tar", tree], cwd=registry)
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as stream:
            stream.extractall(dest, filter="data")
        if not (dest / "vcpkg.json").is_file():
            raise RuntimeError(f"Invalid pinned port tree: {name}")
        patch = SPEC / "patches" / f"cross-{name}.json"
        spec = json.loads(patch.read_text(encoding="utf-8"))
        if spec["tree"] != tree:
            raise RuntimeError(f"Cross overlay tree mismatch: {name}")
        for name_in_port, source in spec.get("files", {}).items():
            if (dest / name_in_port).exists():
                raise RuntimeError(f"Overlay file would replace upstream: {name_in_port}")
            shutil.copyfile(SPEC / "patches" / source, dest / name_in_port)
        for edit in spec["edits"]:
            file = dest / edit["file"]
            text = file.read_text(encoding="utf-8")
            file.write_text(replace_once(text, edit["old"], edit["new"]), encoding="utf-8")
        print(f"Cross overlay {name}: {tree}", flush=True)
    return overlay


PORT_FAILURE = re.compile(r"error: building ([a-z0-9-]+):([a-z0-9-]+) failed with: ([A-Z_]+)")
DIAGNOSTIC = re.compile(
    r"fatal error|error:|error [A-Z]+\d+|CMake Error|FAILED:|cannot |not found|"
    r"undefined (?:symbol|reference)|Exec format error|No such file|ninja:.*failed",
    re.IGNORECASE,
)


def diagnostic_excerpt(text, limit=18):
    lines = text.splitlines()
    hits = [i for i, line in enumerate(lines) if DIAGNOSTIC.search(line)]
    if not hits:
        return "\n".join(line[:2000] for line in lines[-limit:])
    # Preserve nearby context without dumping multi-megabyte configure logs.
    selected = set()
    for i in hits[-limit:]:
        selected.update(range(max(0, i - 1), min(len(lines), i + 4)))
    return "\n".join(lines[i][:2000] for i in sorted(selected))


def run_cross_vcpkg(root, command, env, *, report_path=None, buildtrees=None, write_summary=True):
    print("+ " + ascii([str(a) for a in command]), flush=True)
    failures = {}
    with subprocess.Popen([str(a) for a in command], cwd=ROOT, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace") as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            match = PORT_FAILURE.search(line)
            if match:
                port, target, status = match.groups()
                failures[(port, target)] = status
        code = process.wait()
    report = {"exit_code": code, "failures": [
        {"port": port, "triplet": target, "status": status}
        for (port, target), status in failures.items()
    ]}
    report_path = report_path or root / "vcpkg-result.json"
    buildtrees = buildtrees or root / "src/vcpkg/buildtrees"
    report["diagnostics"] = []
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if write_summary and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write("\n## Windows dependency gate\n\n")
            summary.write(f"vcpkg exit code: {code}\n\n")
            summary.write("| Port | Triplet | Result |\n|---|---|---|\n")
            for (port, target), status in failures.items():
                summary.write(f"| {port} | {target} | {status} |\n")
    if code or failures:
        for (port, target), status in failures.items():
            if status.startswith("CASCADED"):
                continue
            directory = buildtrees / port
            print(f"\n=== Actual compiler/configure diagnostics: {port}:{target} ({status}) ===",
                  flush=True)
            candidates = sorted(
                p for p in directory.glob("*.log")
                if p.is_file() and target in p.name and
                p.name.endswith(("-err.log", "-out.log", "-config.log", "-meson-log.txt.log"))
            )
            if not candidates:
                print("No retained detailed log files for this port", flush=True)
            for path in candidates:
                # Only diagnostic excerpts go to Actions output. Never archive
                # SDK headers, import libraries, source trees or raw build dirs.
                excerpt = diagnostic_excerpt(path.read_text(encoding="utf-8", errors="replace"))
                if excerpt:
                    print(f"--- {path.name} ---\n{excerpt}", flush=True)
                    # The machine report contains bounded diagnostics, not raw logs,
                    # compiler inputs, SDK contents or binary artifacts.
                    errors = [line[:1000] for line in excerpt.splitlines()
                              if DIAGNOSTIC.search(line)]
                    if errors:
                        report["diagnostics"].append({"port": port, "triplet": target,
                            "log": path.name, "errors": errors[-18:]})
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        raise subprocess.CalledProcessError(code or 1, command)
    return report


def prepare_dependencies(root, jobs):
    root.mkdir(parents=True,exist_ok=True)
    vcpkg_exe=bootstrap_vcpkg(root)
    stamp=root/"dependencies-build.json"
    identity=sdk_identity()["fingerprint"]
    status=root/"deps/vcpkg/status"
    cached=json.loads(stamp.read_text(encoding="utf-8")) if stamp.is_file() else {}
    if status.is_file() and cached=={"fingerprint":identity,"status_sha256":sdk_layout.digest(status)}:
        print("Reusing exact local dependency SDK",flush=True)
        return
    stamp.unlink(missing_ok=True)
    if (root/"deps").exists():
        shutil.rmtree(root/"deps")
    if cross_host():
        prepare_toolchain(root)
    cache = root / "vcpkg-cache"
    cache.mkdir(exist_ok=True)
    env = os.environ.copy()
    env["VCPKG_BINARY_SOURCES"] = f"clear;files,{cache},readwrite"
    env["VCPKG_MAX_CONCURRENCY"] = str(jobs)
    # Collect independent port failures in one run instead of discovering
    # them one CI invocation at a time. vcpkg still returns nonzero if any
    # required port fails, so no SDK stamp or later gate can be produced.
    command = [vcpkg_exe, "install", f"--x-manifest-root={SPEC}",
        f"--x-install-root={root / 'deps'}", f"--overlay-triplets={SPEC / 'triplets'}",
        f"--triplet={triplet()}", f"--host-triplet={host_triplet()}", "--disable-metrics",
        "--clean-after-build"]
    if cross_host():
        overlay = prepare_cross_ports(root, vcpkg_exe.parent)
        command += [f"--overlay-ports={overlay}", "--keep-going"]
        run_cross_vcpkg(root, command, env)
    else:
        run(*command, env=env)
    stamp.write_text(json.dumps({"fingerprint":identity,"status_sha256":sdk_layout.digest(status)},indent=2)+"\n",encoding="utf-8")


def prepare(root, jobs):
    root.mkdir(parents=True, exist_ok=True)
    identity = sdk_identity()
    stamp = root / "sdk-build.json"
    cached = json.loads(stamp.read_text(encoding="utf-8")) if stamp.is_file() else {}
    needs_rebuild = (cached.get("fingerprint") != identity["fingerprint"] or
            not (root / "install/include/pxr/pxr.h").is_file() or
            not (root / "install/include/openvdb/openvdb.h").is_file() or
            not (root / "install/include/nanovdb/NanoVDB.h").is_file() or
            not (root / "deps/vcpkg/status").is_file() or
            cached.get("vcpkg_status_sha256") != sdk_layout.digest(root / "deps/vcpkg/status"))
    if needs_rebuild:
        stamp.unlink(missing_ok=True)
        # Validate the exact pinned upstream source before spending time on
        # vcpkg dependencies or compiling OpenVDB. The index tracks the added
        # header so the forced checkout also resets it on the next rebuild.
        usd = checkout(root, "openusd")
        patch = SPEC / "patches/openusd-26.05-tbb-version.patch"
        apply_openusd_backport(usd, patch)
        apply_openusd_backport(usd, SPEC / "patches/openusd-26.05-msvc-compatible.patch")
        run("cmake", f"-DOVDB_OPENUSD_SOURCE={usd}",
            "-P", SPEC / "toolchain-probe/check-openusd-msvc-profile.cmake")
        if cross_host():
            # Test the real patched OpenUSD header using the pinned compiler.
            # This is a COFF compile-only test; the full Windows stage probe
            # still proves constructor/destructor registration at runtime.
            run(Path(os.environ["OVDB_LLVM_BIN"]) / "clang-cl",
                "--target=x86_64-pc-windows-msvc", "--no-default-config",
                "/nologo", "/c", "/std:c++17", "/clang:-march=x86-64-v3",
                f"/I{usd}", f"/Fo{root / 'openusd-msvc-profile.obj'}", "--",
                SPEC / "toolchain-probe/check-openusd-msvc.cpp")
    if needs_rebuild:
        for name in ("install", "vdb-build", "usd-build", "probe-build", "core-build", "runtime"):
            path = root / name
            if path.exists():
                shutil.rmtree(path)
        prepare_dependencies(root,jobs)
        vdb = checkout(root, "openvdb")
        configure(root, vdb, "vdb-build", jobs, [
            "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON",
            "-DOPENVDB_BUILD_BINARIES=OFF", "-DOPENVDB_BUILD_PYTHON_MODULE=OFF",
            "-DOPENVDB_BUILD_UNITTESTS=OFF", "-DOPENVDB_CORE_STATIC=OFF", "-DOPENVDB_CORE_SHARED=ON",
            "-DOPENVDB_INSTALL_CMAKE_MODULES=ON", "-DUSE_BLOSC=ON", "-DUSE_ZLIB=ON",
            "-DUSE_EXR=ON", "-DUSE_IMATH_HALF=ON", "-DUSE_PKGCONFIG=OFF",
            "-DOPENVDB_BUILD_NANOVDB=ON", "-DNANOVDB_BUILD_TOOLS=OFF",
            "-DNANOVDB_USE_OPENVDB=ON", "-DNANOVDB_USE_CUDA=OFF", "-DNANOVDB_ALLOW_FETCHCONTENT=OFF",
            "-DUSE_EXPLICIT_INSTANTIATION=OFF"])
        if os.environ.get("GITHUB_ACTIONS") == "true":
            shutil.rmtree(root / "vdb-build")
        configure(root, usd, "usd-build", jobs, [
            "-DBUILD_SHARED_LIBS=ON", "-DPXR_BUILD_MONOLITHIC=OFF",
            "-DPXR_ENABLE_PYTHON_SUPPORT=OFF", "-DPXR_BUILD_USDVIEW=OFF",
            "-DPXR_BUILD_USD_TOOLS=OFF", "-DPXR_BUILD_TESTS=OFF",
            "-DPXR_BUILD_EXAMPLES=OFF", "-DPXR_BUILD_TUTORIALS=OFF",
            "-DPXR_BUILD_USD_VALIDATION=OFF", "-DPXR_BUILD_EXEC=OFF",
            "-DPXR_BUILD_IMAGING=ON", "-DPXR_BUILD_USD_IMAGING=ON",
            "-DPXR_ENABLE_GL_SUPPORT=ON", "-DPXR_ENABLE_OPENVDB_SUPPORT=ON",
            "-DPXR_ENABLE_MATERIALX_SUPPORT=OFF", "-DPXR_BUILD_OPENIMAGEIO_PLUGIN=OFF",
            "-DPXR_ENABLE_VULKAN_SUPPORT=OFF"], first_targets=("usdVol",), keep_going=cross_host())
        if os.environ.get("GITHUB_ACTIONS") == "true":
            shutil.rmtree(root / "usd-build")
        # Keep copyright files with the SDK, including on a cache hit.
        notices = root / "install/ovdb-notices"
        sdk_layout.copy_file(vdb / "LICENSE", notices / "OpenVDB-LICENSE")
        sdk_layout.copy_file(usd / "LICENSE.txt", notices / "OpenUSD-LICENSE.txt")
        for copyright_file in sorted(dependency_prefix(root).glob("share/*/copyright")):
            sdk_layout.copy_file(copyright_file, notices / "vcpkg" / copyright_file.parent.name / "copyright")
    else:
        print("Reusing exact compiler/input-matched native SDK", flush=True)
    identity["vcpkg_status_sha256"] = sdk_layout.digest(root / "deps/vcpkg/status")
    # The Linux producer compiles the exact same stage probe. Its execution
    # is mandatory on the Windows consumer, not replaced by a compile test.
    if cross_host():
        configure(root, SPEC / "probe", "probe-build", jobs, [], install=False)
        identity["qualification"] = "compiled-awaiting-windows"
    else:
        probe(root, identity, jobs)
        identity["qualification"] = "stage-probe-passed"
    stamp.write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")
    print("SDK prepared:", identity["qualification"], flush=True)
    return identity


def checked_sdk(root):
    identity = sdk_identity()
    stamp = json.loads((root / "sdk-build.json").read_text(encoding="utf-8"))
    if (stamp.get("fingerprint") != identity["fingerprint"] or
            stamp.get("vcpkg_status_sha256") != sdk_layout.digest(root / "deps/vcpkg/status")):
        raise RuntimeError("SDK changed: run prepare first")
    return stamp


def renderer_identity(root):
    record = {"sdk": checked_sdk(root)["fingerprint"], "backend": "CPU",
              "inputs": {p.relative_to(ROOT).as_posix(): sdk_layout.digest(p)
                         for p in sorted((ROOT / "renderer").iterdir()) if p.is_file()}}
    record["fingerprint"] = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return record


def build_renderer(root, jobs):
    identity = renderer_identity(root)
    cycles = ROOT / "build/renderer-sdk-CPU"
    stamp = root / "renderer-build.json"
    old = json.loads(stamp.read_text(encoding="utf-8")) if stamp.is_file() else {}
    if (old.get("fingerprint") == identity["fingerprint"] and
            (cycles / "optimizevdb-render-worker.exe").is_file() and
            list((cycles / "hydra").rglob("plugInfo.json")) and
            old.get("files") == sdk_layout.inventory(cycles)):
        print("Reusing exact SDK/renderer-matched build", flush=True)
        return old
    stamp.unlink(missing_ok=True)
    for path in (cycles, ROOT / "build/cycles-sdk-CPU"):
        if path.exists():
            shutil.rmtree(path)
    run(sys.executable, ROOT / "renderer/build.py", "--sdk-root", root, "--jobs", jobs)
    identity["files"] = sdk_layout.inventory(cycles)
    stamp.write_text(json.dumps(identity, indent=2)+"\n", encoding="utf-8")
    return identity


def build(root, jobs):
    stamp = checked_sdk(root)
    core = configure(root, ROOT, "core-build", jobs,
                     ["-DBUILD_TESTING=ON", "-DCMAKE_FIND_PACKAGE_PREFER_CONFIG=ON"], install=False)
    # Both workers link the same OpenVDB and dependency SDK.
    renderer = build_renderer(root, jobs)
    cycles = ROOT / "build/renderer-sdk-CPU"
    runtime = root / "runtime"
    report = assemble(root, runtime, dict(stamp, renderer_fingerprint=renderer["fingerprint"]),
                      [core / "optimizevdb-worker.exe"], cycles)
    if cross_host():
        print("Cross-built runtime assembled; Windows execution is mandatory", flush=True)
        return
    probe_exe = root / "probe-build/usd-stage-probe.exe"
    # Also prove the same USD layout in the final renderer runtime.
    with tempfile.TemporaryDirectory(prefix="ovdb-sdk-final-") as temp:
        probe_runtime = Path(temp) / "sdk"
        shutil.copytree(runtime, probe_runtime)
        sdk_layout.copy_file(probe_exe, probe_runtime / probe_exe.name)
        result = run(probe_runtime / probe_exe.name, cwd=Path(temp), env=runtime_env(probe_runtime), capture=True)
        if not all(marker in result.stdout for marker in ("OVDB_SDK_STAGE_OK", "OVDB_SDK_ARCH_INIT_OK")):
            raise RuntimeError("Final runtime failed USD stage proof")
    # CTest uses the new C++ SDK only, not the Pixi native libraries.
    run(shutil.which("ctest"), "--test-dir", core, "--output-on-failure", env=runtime_env(runtime))
    # Keep Python/Qt in their own tool environment; SDK worker launches use
    # the marker to construct a restricted, independent DLL search path.
    env = os.environ.copy()
    env["OPTIMIZEVDB_WORKER"] = str(runtime / "optimizevdb-worker.exe")
    env["OPTIMIZEVDB_RENDERER"] = str(runtime / "optimizevdb-render-worker.exe")
    env["OPTIMIZEVDB_TRACE_RENDER"] = "1"
    env["OPTIMIZEVDB_CI_BACKTRACE"] = "1"
    env["QT_QPA_PLATFORM"] = "offscreen"
    run(sys.executable, "-m", "pytest", "-q", env=env)
    run(sys.executable, "-m", "scripts.render_smoke", "--report", ROOT / "sdk-render-smoke.json", env=env)
    sdk_layout.verify(runtime)
    (ROOT / "sdk-runtime-report.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    # Bind the proof to this exact runtime, not a report from an older build.
    proof = ROOT / "sdk-render-smoke.json"
    proof_record = json.loads(proof.read_text(encoding="utf-8"))
    proof_record["sdk_runtime_sha256"] = sdk_layout.digest(runtime / "sdk-runtime.json")
    proof.write_text(json.dumps(proof_record, indent=2)+"\n", encoding="utf-8")
    print("SDK native and actual CPU render gates passed", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "build"))
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    if not 1 <= args.jobs <= 8:
        parser.error("--jobs must be 1..8")
    root = (ROOT/"build/sdk-cross-win64" if cross_host() else DEFAULT).resolve()
    if args.action == "prepare":
        prepare(root, args.jobs)
    else:
        build(root, args.jobs)


if __name__ == "__main__":
    main()
