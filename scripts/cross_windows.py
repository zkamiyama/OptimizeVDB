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
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

from scripts import build_sdk as sdk, sdk_layout, cross_artifact as artifact

ROOT = sdk.ROOT
BUILD = ROOT / "build"
SDK = BUILD / "sdk-cross-win64"
SYSROOT = BUILD / "xwin"
PAYLOAD = BUILD / "cross-windows"
ARCHIVE = BUILD / "cross-windows.tar"
QUALIFIED = BUILD / "cross-qualified.json"
XWIN_URL = "https://github.com/Jake-Shadle/xwin/releases/download/0.10.0/xwin-0.10.0-x86_64-unknown-linux-musl.tar.gz"
XWIN_SHA256 = "d870eb4b2f390878af6da1ccd3cf321d22fcb72720984853b4be732ae597fc88"
require = artifact.require
digest = artifact.digest
run = sdk.run


def source_inputs():
    # Hash tracked native/build inputs, not application Python or installer
    # configuration. Normalize Git checkout line endings across the hosts.
    paths = subprocess.check_output(["git", "ls-files", "-z", "--",
        "CMakeLists.txt", "pixi.toml", "sdk", "native", "renderer",
        "scripts/build_sdk.py", "scripts/sdk_layout.py", "scripts/cross_windows.py",
        "scripts/cross_artifact.py", "packaging/launcher",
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
            run(binaries[0],"--accept-license","--arch","x86_64","--manifest-version","17",
                "splat","--output",SYSROOT,"--use-winsysroot-style","--preserve-ms-arch-notation",
                cwd=temp)
    versions=sdk_versions(SYSROOT)
    windows=SYSROOT/"Windows Kits/10"
    # The pinned vcpkg opengl port uses these case-sensitive SDK spellings.
    case_alias(windows/"Include"/versions["windows_sdk"]/"um","GL")
    for name in ("OpenGL32.Lib","GlU32.Lib"):
        case_alias(windows/"Lib"/versions["windows_sdk"]/"um/x64",name)
    fingerprint=sysroot_fingerprint(SYSROOT)
    values={"OVDB_XWIN_ROOT":str(SYSROOT), "OVDB_XWIN_FINGERPRINT":fingerprint,
            "WindowsSdkDir":str(windows)+"/", "WindowsSDKVersion":versions["windows_sdk"]}
    print(json.dumps({"xwin":XWIN_SHA256,"versions":versions,"sysroot_sha256":fingerprint}),flush=True)
    if os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"],"a",encoding="utf-8") as stream:
            for key,value in values.items():
                stream.write(f"{key}={value}\n")
    else:
        import shlex
        for key,value in values.items():
            print(f"export {key}={shlex.quote(value)}")


@lru_cache(maxsize=1)
def compiler_identity():
    root=Path(os.environ["OVDB_XWIN_ROOT"]).resolve()
    fp=os.environ.get("OVDB_XWIN_FINGERPRINT","")
    require(artifact.HEX.fullmatch(fp),"Missing exact xwin fingerprint; run sysroot first")
    tools={}
    for name in ("clang-cl","lld-link","llvm-lib","llvm-rc","llvm-mt","cmake","ninja"):
        path=shutil.which(name)
        require(path, f"Missing cross host tool: {name}")
        tools[name]=digest(Path(path).resolve())
    return {"host":"linux-x64","target":"windows-x64","tools":tools,
            "xwin":XWIN_SHA256,"sysroot_sha256":fp,**sdk_versions(root)}


def build_identity():
    return {"schema":1,"source":source_inputs(),"sdk":sdk.sdk_identity(),
            "tool_lock":digest(ROOT/"pixi.lock")}


def validate_payload(root=PAYLOAD, key=None):
    record=artifact.verify(root,source_inputs(),key)
    sdk_layout.verify(root/"sdk")
    from scripts.windows_dependencies import read_imports
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.casefold() in {".exe",".dll"}:
            read_imports(p)  # PE/x64; catches host ELF or wrong-architecture output
    return record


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
    sdk.prepare(SDK,jobs)
    sdk.build(SDK,jobs)
    launcher=SDK/"launcher-build"
    run("cmake","-S",ROOT/"packaging/launcher","-B",launcher,"-G","Ninja",
        "-DCMAKE_BUILD_TYPE=Release",f"-DCMAKE_TOOLCHAIN_FILE={ROOT/'sdk/toolchains/windows-clang.cmake'}")
    run("cmake","--build",launcher,"--parallel",jobs)
    if PAYLOAD.exists():
        shutil.rmtree(PAYLOAD)
    shutil.copytree(SDK/"runtime",PAYLOAD/"sdk")
    for folder,paths in (("tests",[SDK/"probe-build"/artifact.PROBES[0],
                                   SDK/"core-build"/artifact.PROBES[1]]),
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
    for name in artifact.PROBES:
        resolve_dependencies(PAYLOAD/"tests"/name,runtime,runtime,system)
    for name in artifact.LAUNCHERS:
        launchers=PAYLOAD/"launchers"
        resolve_dependencies(launchers/name,launchers,launchers,system)
    env=sdk.runtime_env(runtime)
    for name in artifact.PROBES:
        result=run(PAYLOAD/"tests"/name,env=env,cwd=runtime,capture=True)
        print(result.stdout,result.stderr,flush=True)
        if name==artifact.PROBES[0]:
            require("OVDB_SDK_STAGE_OK" in result.stdout,"USD stage probe failed")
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
    result.update(sdk_runtime_sha256=digest(runtime/"sdk-runtime.json"),cross_key=record["key"],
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
    p.add_argument("action",choices=("sysroot","key","build","archive","qualify","record-installer"))
    p.add_argument("--jobs",type=int,default=4)
    p.add_argument("--archive",type=Path,default=ARCHIVE)
    p.add_argument("--sha256")
    p.add_argument("--key")
    args=p.parse_args()
    require(1<=args.jobs<=8,"jobs must be 1..8")
    if args.action=="sysroot":
        setup_sysroot()
    elif args.action=="key":
        print(artifact.identity_key(build_identity()))
    elif args.action=="build":
        produce(args.jobs)
    elif args.action=="archive":
        validate_payload()
        print(artifact.archive(PAYLOAD,ARCHIVE))
    elif args.action=="qualify":
        qualify(args.archive.resolve(),args.sha256 or "",args.key or "")
    else:
        record_installer()


if __name__=="__main__":
    main()
