"""Linux producer and Windows execution-only consumer.

Source-built OpenVDB/OpenUSD/hdCycles, test binaries and launchers all use
one MSVC-ABI cross toolchain. Microsoft development SDK files stay local.
"""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

from scripts import build_sdk as sdk, sdk_layout, cross_artifact as artifact
from scripts.sdk_header_overlay import header_overlay, library_overlay

ROOT = sdk.ROOT
BUILD = ROOT / "build"
SDK = BUILD / "sdk-cross-win64"
SYSROOT = BUILD / "xwin"
HEADER_OVERLAY = BUILD / "windows-sdk-headers.vfs.json"
LIBRARY_OVERLAY = BUILD / "windows-sdk-libraries.vfs.json"
PAYLOAD = BUILD / "cross-windows"
ARCHIVE = BUILD / "cross-windows.tar"
QUALIFIED = BUILD / "cross-qualified.json"
XWIN_URL = "https://github.com/Jake-Shadle/xwin/releases/download/0.10.0/xwin-0.10.0-x86_64-unknown-linux-musl.tar.gz"
XWIN_SHA256 = "d870eb4b2f390878af6da1ccd3cf321d22fcb72720984853b4be732ae597fc88"
TOOLCHAIN_PIN = json.loads((ROOT / "sdk/windows-toolchain.json").read_text(encoding="utf-8"))
GATES = BUILD / "windows-cross-gates.json"
LLVM_ROOT = BUILD / "llvm-cross"
LLVM_TOOLS = ("clang-cl", "lld-link", "llvm-lib", "llvm-rc", "llvm-mt", "llvm-ar",
              "llvm-readobj", "llvm-objdump", "llvm-dlltool", "llvm-nm", "llvm-ranlib",
              "llvm-strip", "llvm-cvtres")
require = artifact.require
digest = artifact.digest
run = sdk.run


def source_inputs():
    # Hash tracked native/build inputs, not application Python or installer
    # configuration. Normalize Git checkout line endings across the hosts.
    paths = subprocess.check_output(["git", "ls-files", "-z", "--",
        "CMakeLists.txt", "pixi.toml", "sdk", "patches", "native", "renderer",
        "scripts/build_sdk.py", "scripts/patches.py", "scripts/sdk_layout.py", "scripts/cross_windows.py",
        "scripts/cross_artifact.py", "scripts/sdk_header_overlay.py", "packaging/launcher",
        "packaging/windows-utf8.manifest", "optimizevdb/sdk_runtime.py"], cwd=ROOT)
    names = [p for p in paths.decode("utf-8").split("\0") if p and not p.endswith("pixi.lock")]
    return {name: hashlib.sha256((ROOT/name).read_bytes().replace(b"\r\n",b"\n")).hexdigest()
            for name in sorted(names)}


def sdk_versions(root):
    crt = sorted(p.name for p in (root/"VC/Tools/MSVC").iterdir() if p.is_dir())
    win = sorted(p.name for p in (root/"Windows Kits/10/Include").iterdir() if p.is_dir())
    require(len(crt)==len(win)==1, "Expected a single CRT and Windows SDK version")
    return {"crt": crt[0], "windows_sdk": win[0]}


def sysroot_fingerprint(root):
    # The Microsoft manifest may change; hash the resolved actual inputs.
    # Do not upload/cache these headers or import libraries.
    result = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            result.update(p.relative_to(root).as_posix().encode()+b"\0")
            result.update(bytes.fromhex(digest(p)))
        elif p.is_symlink():
            result.update(p.relative_to(root).as_posix().encode()+b"\0")
            result.update(os.readlink(p).encode())
    return result.hexdigest()


def case_alias(directory, name):
    """Windows SDK consumers may spell the same SDK file with another case."""
    dest=directory/name
    if dest.exists():
        return
    matches=[p for p in directory.iterdir() if p.name.casefold()==name.casefold()]
    require(len(matches)==1,f"Missing or ambiguous SDK entry: {dest}")
    dest.symlink_to(matches[0].name,target_is_directory=matches[0].is_dir())


def setup_sysroot():
    require(sys.platform.startswith("linux"), "xwin setup is Linux-only")
    require(os.environ.get("WINDOWS_SDK_ACCEPT_LICENSE")=="true",
            "Review Microsoft SDK terms; set WINDOWS_SDK_ACCEPT_LICENSE=true")
    if not SYSROOT.exists():
        BUILD.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ovdb-xwin-") as temp:
            temp=Path(temp)
            archive=temp/"xwin.tar.gz"
            with urllib.request.urlopen(XWIN_URL,timeout=120) as source, archive.open("wb") as target:
                shutil.copyfileobj(source,target)
            require(digest(archive)==XWIN_SHA256,"xwin download hash mismatch")
            with tarfile.open(archive,"r:gz") as stream:
                stream.extractall(temp,filter="data")
            binaries=[p for p in temp.rglob("xwin") if p.is_file()]
            require(len(binaries)==1,"xwin binary missing or ambiguous")
            run(binaries[0],"--accept-license","--arch","x86_64",
                "--manifest-version",TOOLCHAIN_PIN["xwin_manifest_version"],
                "--crt-version",TOOLCHAIN_PIN["crt"],"--sdk-version",TOOLCHAIN_PIN["windows_sdk"],
                "splat","--output",SYSROOT,"--use-winsysroot-style","--preserve-ms-arch-notation",
                cwd=temp)
    versions=sdk_versions(SYSROOT)
    validate_sdk_versions(versions)
    windows=SYSROOT/"Windows Kits/10"
    # The pinned vcpkg opengl port uses these case-sensitive SDK spellings.
    case_alias(windows/"Include"/versions["windows_sdk"]/"um","GL")
    for name in ("OpenGL32.Lib","GlU32.Lib"):
        case_alias(windows/"Lib"/versions["windows_sdk"]/"um/x64",name)
    fingerprint=sysroot_fingerprint(SYSROOT)
    require(fingerprint==TOOLCHAIN_PIN["sysroot_sha256"], "Pinned Microsoft sysroot bytes differ; review and explicitly update the pin")
    # Generate a derived compiler-only view after checking the unchanged SDK.
    # Do not put the view inside the fingerprinted sysroot or transfer it.
    HEADER_OVERLAY.write_bytes(header_overlay(SYSROOT, versions))
    LIBRARY_OVERLAY.write_bytes(library_overlay(SYSROOT, versions))
    values={"OVDB_XWIN_ROOT":str(SYSROOT), "OVDB_XWIN_FINGERPRINT":fingerprint,
            "OVDB_SDK_HEADER_OVERLAY":str(HEADER_OVERLAY),
            "OVDB_SDK_LIBRARY_OVERLAY":str(LIBRARY_OVERLAY),
            "WindowsSdkDir":str(windows)+"/", "WindowsSDKVersion":versions["windows_sdk"],
            "OVDB_LLVM_BIN":str(llvm_bin())}
    print(json.dumps({"xwin":XWIN_SHA256,"versions":versions,"sysroot_sha256":fingerprint}),flush=True)
    if os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"],"a",encoding="utf-8") as stream:
            for key,value in values.items():
                stream.write(f"{key}={value}\n")
    else:
        import shlex
        for key,value in values.items():
            print(f"export {key}={shlex.quote(value)}")


def validate_sdk_versions(versions):
    for name in ("crt", "windows_sdk"):
        require(versions.get(name)==TOOLCHAIN_PIN[name],
                f"Unexpected {name}: {versions.get(name)}; expected {TOOLCHAIN_PIN[name]}")


def llvm_bin():
    return LLVM_ROOT / TOOLCHAIN_PIN["llvm_archive"].removesuffix(".tar.xz") / "bin"


def selected_llvm_member(name):
    # The upstream distribution includes huge static libraries, docs and
    # unrelated development files. Keep its host executables, builtin headers
    # and shared libraries; do not extract or cache the entire archive.
    parts=Path(name).parts
    if len(parts)<2 or parts[0]!=llvm_bin().parent.name or ".." in parts:
        return False
    relative="/".join(parts[1:])
    return (relative=="bin" or relative.startswith("bin/") or
            relative=="lib/clang" or relative.startswith("lib/clang/") or
            relative=="libexec" or relative.startswith("libexec/") or
            (relative.startswith("lib/") and re.search(r"\.so(?:\.|$)",parts[-1]) is not None))


def llvm_tools(directory):
    result={}
    for name in LLVM_TOOLS:
        path=directory/name
        require(path.is_file(), f"Upstream LLVM distribution lacks {name}: {path}")
        require(path.resolve().is_relative_to(directory.parent),
                f"LLVM tool escapes pinned distribution: {path}")
        result[name]=digest(path.resolve())
    return result


def setup_llvm():
    require(sys.platform.startswith("linux"), "LLVM cross setup is Linux-only")
    directory=llvm_bin()
    marker=LLVM_ROOT/"verified.json"
    archive_hash=TOOLCHAIN_PIN["llvm_sha256"]
    if marker.is_file():
        record=json.loads(marker.read_text(encoding="utf-8"))
        require(record=={"archive_sha256":archive_hash,"tools":llvm_tools(directory)},
                "Existing LLVM distribution changed; remove build/llvm-cross and reinstall")
    else:
        BUILD.mkdir(exist_ok=True)
        require(not LLVM_ROOT.exists(),"Unverified LLVM directory; remove build/llvm-cross")
        with tempfile.TemporaryDirectory(prefix="ovdb-llvm-",dir=BUILD) as tmp:
            temp=Path(tmp)
            archive=temp/TOOLCHAIN_PIN["llvm_archive"]
            url=("https://github.com/llvm/llvm-project/releases/download/llvmorg-"+
                 TOOLCHAIN_PIN["llvm"]+"/"+archive.name)
            run("curl","--fail","--location","--retry","3","--connect-timeout","30",
                "--output",archive,url)
            require(digest(archive)==archive_hash,"Upstream LLVM archive SHA-256 mismatch")
            extracted=temp/"extract"
            extracted.mkdir()
            # Extract in archive order, preserving symlinks. Inspect
            # only the verified upstream archive; Python's data filter rejects
            # escaping links and special files.
            with tarfile.open(archive,"r:xz") as stream:
                for member in stream:
                    if selected_llvm_member(member.name):
                        stream.extract(member,extracted,filter="data")
            root=extracted/directory.parent.name
            require((root/"lib/clang").is_dir(),"LLVM resource headers missing")
            tools=llvm_tools(root/"bin")
            (extracted/"verified.json").write_text(
                json.dumps({"archive_sha256":archive_hash,"tools":tools},indent=2)+"\n",encoding="utf-8")
            extracted.rename(LLVM_ROOT)
    # Verify executable identities and the default-config-free Clang driver.
    for name in ("clang-cl","lld-link"):
        args=[str(directory/name)]
        if name=="clang-cl":
            args.append("--no-default-config")
        output=subprocess.check_output([*args,"--version"],text=True,stderr=subprocess.STDOUT)
        require(re.search(r"(?<![0-9.])"+re.escape(TOOLCHAIN_PIN["llvm"])+r"(?![0-9.])",output),
                f"Wrong LLVM version: {output.strip()}")
        print(output.strip(),flush=True)
    if os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"],"a",encoding="utf-8") as stream:
            stream.write(f"OVDB_LLVM_BIN={directory}\n")
        with open(os.environ["GITHUB_PATH"],"a",encoding="utf-8") as stream:
            stream.write(f"{directory}\n")
    else:
        import shlex
        print(f"export OVDB_LLVM_BIN={shlex.quote(str(directory))}")
        print(f"export PATH={shlex.quote(str(directory))}:$PATH")


def check_llvm_tool(name):
    directory=llvm_bin()
    require(Path(os.environ.get("OVDB_LLVM_BIN","")).resolve()==directory.resolve(),
            "OVDB_LLVM_BIN does not match pinned upstream LLVM; run llvm first")
    marker=LLVM_ROOT/"verified.json"
    require(marker.is_file(),"Missing verified upstream LLVM distribution")
    record=json.loads(marker.read_text(encoding="utf-8"))
    require(record.get("archive_sha256")==TOOLCHAIN_PIN["llvm_sha256"],
            "LLVM archive identity mismatch")
    path=directory/name
    require(path.is_file() and path.resolve().is_relative_to(directory.parent),
            f"Missing pinned LLVM tool: {path}")
    require(record.get("tools",{}).get(name)==digest(path.resolve()),
            f"LLVM tool changed: {path}")
    return path


@lru_cache(maxsize=1)
def compiler_identity():
    root=Path(os.environ["OVDB_XWIN_ROOT"]).resolve()
    fp=os.environ.get("OVDB_XWIN_FINGERPRINT","")
    require(fp==TOOLCHAIN_PIN["sysroot_sha256"],"Missing exact pinned xwin fingerprint; run sysroot first")
    versions=sdk_versions(root)
    validate_sdk_versions(versions)
    overlay=Path(os.environ["OVDB_SDK_HEADER_OVERLAY"])
    require(overlay.resolve()==HEADER_OVERLAY.resolve() and overlay.is_file(),
            "Missing generated Windows SDK header view; run sysroot first")
    require(overlay.read_bytes()==header_overlay(root, versions),
            "Windows SDK header view does not match verified sysroot")
    libs=Path(os.environ["OVDB_SDK_LIBRARY_OVERLAY"])
    require(libs.resolve()==LIBRARY_OVERLAY.resolve() and libs.is_file(),
            "Missing generated Windows SDK library view; run sysroot first")
    require(libs.read_bytes()==library_overlay(root, versions),
            "Windows SDK library view does not match verified sysroot")
    tools={}
    for name in LLVM_TOOLS:
        path=check_llvm_tool(name)
        tools[name]=digest(path.resolve())
    for name in ("cmake","ninja"):
        path=Path(sys.prefix)/"bin"/name
        require(path.is_file(), f"Missing Pixi host tool: {path}")
        tools[name]=digest(path.resolve())
    # Fingerprint only the resolved cross environment, not GUI dependencies.
    packages={}
    for path in sorted((Path(sys.prefix)/"conda-meta").glob("*.json")):
        data=json.loads(path.read_text(encoding="utf-8"))
        packages[data["name"]]={k:data.get(k) for k in ("version","build","url","sha256","md5")}
    require({"python","cmake","ninja","pefile"} <= packages.keys(), "Incomplete Pixi host environment")
    return {"host":"linux-x64","target":"windows-x64","tools":tools,
            "packages":packages,"cpu_baseline":TOOLCHAIN_PIN["cpu_baseline"],
            "llvm":TOOLCHAIN_PIN["llvm"],"llvm_archive_sha256":TOOLCHAIN_PIN["llvm_sha256"],
            "xwin":XWIN_SHA256,"sysroot_sha256":fp,
            "header_lookup":"sdk-only-case-insensitive-vfs-v1",
            "library_lookup":"sdk-only-case-insensitive-lld-vfs-v1",**versions}


def build_identity():
    return {"schema":2,"source":source_inputs(),"sdk":sdk.sdk_identity()}


def validate_payload(root=PAYLOAD, key=None):
    record=artifact.verify(root,source_inputs(),key)
    sdk_layout.verify(root/"sdk")
    from scripts.windows_dependencies import read_imports
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.casefold() in {".exe",".dll"}:
            read_imports(p)  # PE/x64; catches host ELF or wrong-architecture output
    return record


def gate(name, action):
    # Only metadata crosses the runner boundary; never development files.
    key=artifact.identity_key(build_identity())
    record=json.loads(GATES.read_text(encoding="utf-8")) if GATES.is_file() else {}
    if record.get("key")!=key:
        record={"key":key,"gates":{}}
    record["gates"][name]="running"
    GATES.parent.mkdir(exist_ok=True)
    GATES.write_text(json.dumps(record,indent=2)+"\n",encoding="utf-8")
    try:
        action()
    except BaseException:
        record["gates"][name]="failed"
        GATES.write_text(json.dumps(record,indent=2)+"\n",encoding="utf-8")
        raise
    record["gates"][name]="passed"
    GATES.write_text(json.dumps(record,indent=2)+"\n",encoding="utf-8")


def produce(jobs):
    require(sdk.cross_host(),"Cross producer requires Linux and an authorized xwin root")
    identity=build_identity()
    key=artifact.identity_key(identity)
    if (PAYLOAD/artifact.MARKER).is_file():
        validate_payload(PAYLOAD,key)
        if QUALIFIED.is_file():
            artifact.verify_qualification(PAYLOAD,json.loads(QUALIFIED.read_text(encoding="utf-8")))
        print("Reusing exact cross-compiled payload; Windows proof remains mandatory",flush=True)
        return
    # Preserve direct CLI build support; reuse already-passed SDK stages.
    sdk.prepare_toolchain(SDK)
    if not (SDK/"sdk-build.json").is_file():
        sdk.prepare(SDK,jobs)
    sdk.checked_sdk(SDK)
    sdk.build(SDK,jobs)
    launcher=SDK/"launcher-build"
    run("cmake","-S",ROOT/"packaging/launcher","-B",launcher,"-G","Ninja",
        "-DCMAKE_BUILD_TYPE=Release",f"-DCMAKE_TOOLCHAIN_FILE={ROOT/'sdk/toolchains/windows-clang.cmake'}",
        f"-DOVDB_SDK_HEADER_OVERLAY={os.environ['OVDB_SDK_HEADER_OVERLAY']}",
        f"-DOVDB_SDK_LIBRARY_OVERLAY={os.environ['OVDB_SDK_LIBRARY_OVERLAY']}")
    run("cmake","--build",launcher,"--parallel",jobs)
    if PAYLOAD.exists():
        shutil.rmtree(PAYLOAD)
    shutil.copytree(SDK/"runtime",PAYLOAD/"sdk")
    for folder,paths in (("tests",[SDK/"probe-build"/artifact.PROBES[0],
                                   SDK/"probe-build"/artifact.REGISTRY_DLL,
                                   SDK/"core-build"/artifact.PROBES[1],
                                   SDK/"toolchain-probe-build"/artifact.PROBES[2],
                                   SDK/"toolchain-probe-build"/artifact.TOOLCHAIN_DLL]),
                         ("launchers",[launcher/name for name in artifact.LAUNCHERS])):
        for path in paths:
            sdk_layout.copy_file(path,PAYLOAD/folder/path.name)
    notices=PAYLOAD/"notices"
    shutil.copytree(SDK/"install/ovdb-notices",notices/"sdk-licenses")
    for name in ("sdk-build.json","renderer-build.json"):
        sdk_layout.copy_file(SDK/name,notices/name)
    sdk_layout.copy_file(SDK/"deps/vcpkg/status",notices/"vcpkg-status.txt")
    sdk_layout.copy_file(ROOT/"pixi.lock",notices/"build-tools-pixi.lock")
    for name in ("LICENSE","LICENSE.txt","COPYING","NOTICE"):
        path=BUILD/"cycles-src"/name
        if path.is_file():
            sdk_layout.copy_file(path,notices/("Cycles-"+name))
    sha=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
    artifact.seal(PAYLOAD,identity,sha)
    validate_payload(PAYLOAD,key)


def qualify(archive_path, expected_digest, expected_key):
    require(sys.platform=="win32","Cross consumer must execute on Windows")
    require(artifact.HEX.fullmatch(expected_key),"Expected exact cross build key")
    artifact.extract(archive_path,PAYLOAD,expected_digest)
    record=validate_payload(PAYLOAD,expected_key)
    root=BUILD/"sdk"
    require(not root.exists(),"Refusing to overwrite an existing SDK runtime")
    runtime=root/"runtime"
    shutil.copytree(PAYLOAD/"sdk",runtime)
    # The Windows execution host downloads a redistributable runtime package,
    # not a compiler or development SDK. Require CRT version compatibility.
    from scripts.vc_runtime import normalize_vc_runtime,file_version
    vc=normalize_vc_runtime(runtime,Path(sys.prefix))
    minimum=tuple(map(int,record["identity"]["sdk"]["compiler"]["crt"].split(".")[:2]))
    for name in ("msvcp140.dll","vcruntime140.dll","vcruntime140_1.dll"):
        require(file_version(runtime/name)[:2]>=minimum,"VC runtime older than cross SDK")
    report=sdk_layout.seal(runtime,{"target":"windows-x64","cross_key":record["key"],
                                   "cross_archive_sha256":expected_digest,"vc_runtime":vc})
    from scripts.windows_dependencies import resolve_dependencies
    system=Path(os.environ["SYSTEMROOT"])/"System32"
    for name in artifact.WORKERS:
        resolve_dependencies(runtime/name,runtime,runtime,system)
    for name in (*artifact.PROBES, artifact.REGISTRY_DLL):
        resolve_dependencies(PAYLOAD/"tests"/name,PAYLOAD/"tests",runtime,system)
    for name in artifact.LAUNCHERS:
        launchers=PAYLOAD/"launchers"
        resolve_dependencies(launchers/name,launchers,launchers,system)
    env=sdk.runtime_env(runtime)
    for name in artifact.PROBES:
        result=run(PAYLOAD/"tests"/name,env=env,cwd=runtime,capture=True)
        print(result.stdout,result.stderr,flush=True)
        if name==artifact.PROBES[0]:
            require(all(marker in result.stdout for marker in ("OVDB_SDK_STAGE_OK", "OVDB_SDK_ARCH_INIT_OK", "OVDB_SDK_LATE_REGISTRY_OK")),
                    "USD stage/ordered constructor, destructor and late DLL registry probe failed")
    app_env=os.environ.copy()
    app_env.update(OPTIMIZEVDB_WORKER=str(runtime/artifact.WORKERS[0]),
                   OPTIMIZEVDB_RENDERER=str(runtime/artifact.WORKERS[1]),
                   OPTIMIZEVDB_TRACE_RENDER="1",OPTIMIZEVDB_CI_BACKTRACE="1",
                   QT_QPA_PLATFORM="offscreen")
    run(sys.executable,"-m","pytest","-q",env=app_env)
    run(sys.executable,"-m","scripts.benchmark",env=app_env)
    proof=ROOT/"sdk-render-smoke.json"
    run(sys.executable,"-m","scripts.render_smoke","--report",proof,env=app_env)
    result=json.loads(proof.read_text(encoding="utf-8"))
    require(artifact.real_proof(result),"Actual Windows render proof missing")
    sdk_layout.verify(runtime)
    result.update(toolchain_probe="passed",late_registry_probe="passed",sdk_runtime_sha256=digest(runtime/"sdk-runtime.json"),cross_key=record["key"],
                  cross_archive_sha256=expected_digest,
                  launcher_sha256={name:digest(PAYLOAD/"launchers"/name) for name in artifact.LAUNCHERS})
    proof.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    (ROOT/"sdk-runtime-report.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    shutil.copytree(PAYLOAD/"notices",root/"cross-notices")
    sdk_layout.copy_file(PAYLOAD/artifact.MARKER,root/"cross-notices"/artifact.MARKER)
    sdk_layout.copy_file(PAYLOAD/"notices/vcpkg-status.txt",root/"deps/vcpkg/status")
    shutil.copytree(PAYLOAD/"notices/sdk-licenses",root/"install/ovdb-notices")
    print("Windows execution, roundtrip, benchmark and live CPU render qualified",flush=True)


def record_installer():
    record=validate_payload()
    proof=json.loads((ROOT/"sdk-render-smoke.json").read_text(encoding="utf-8"))
    require(proof.get("cross_key")==record["key"],"Render proof belongs to a different cross build")
    installer=json.loads((ROOT/"dist/package-report.json").read_text(encoding="utf-8"))
    path=ROOT/"dist"/installer["installer"]
    require(digest(path)==installer["sha256"],"Installer hash mismatch")
    data={"status":"qualified","manifest_sha256":digest(PAYLOAD/artifact.MARKER),
          "key":record["key"],"render":proof,"installer":installer}
    artifact.verify_qualification(PAYLOAD,data)
    QUALIFIED.write_text(json.dumps(data,indent=2)+"\n",encoding="utf-8")


def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=("llvm","sysroot","key","toolchain","dependencies","sdk","build","archive","qualify","record-installer"))
    p.add_argument("--jobs",type=int,default=4)
    p.add_argument("--archive",type=Path,default=ARCHIVE)
    p.add_argument("--sha256")
    p.add_argument("--key")
    args=p.parse_args()
    require(1<=args.jobs<=8,"jobs must be 1..8")
    if args.action=="llvm":
        setup_llvm()
    elif args.action=="sysroot":
        setup_sysroot()
    elif args.action=="key":
        print(artifact.identity_key(build_identity()))
    elif args.action=="toolchain":
        gate("toolchain",lambda: sdk.prepare_toolchain(SDK))
    elif args.action=="dependencies":
        gate("dependencies",lambda: sdk.prepare_dependencies(SDK,args.jobs))
    elif args.action=="sdk":
        gate("openvdb-openusd",lambda: sdk.prepare(SDK,args.jobs))
    elif args.action=="build":
        gate("native-runtime",lambda: produce(args.jobs))
    elif args.action=="archive":
        validate_payload()
        print(artifact.archive(PAYLOAD,ARCHIVE))
    elif args.action=="qualify":
        qualify(args.archive.resolve(),args.sha256 or "",args.key or "")
    else:
        record_installer()


if __name__=="__main__":
    main()
