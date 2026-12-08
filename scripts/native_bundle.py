"""Create/consume a qualified native payload; never silently mix DLL providers."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import re

from scripts.native_stage import stage_native
from scripts import patches

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "build/qualified-native"
MARKER = "native-bundle.json"
RENDERER_PREFIX = ROOT / "renderer/.pixi/envs/default"
RENDERER_DIR = ROOT / "build/renderer-CPU"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root):
    files={}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise RuntimeError(f"Unexpected symlink in native bundle: {path}")
        if path.is_file() and path!=root/MARKER:
            files[path.relative_to(root).as_posix()]=digest(path)
    return files


def target():
    return {"os": sys.platform, "arch": platform.machine().casefold()}


def source_inputs():
    paths = [ROOT / "CMakeLists.txt", ROOT / "packaging/windows-utf8.manifest",
             ROOT / "sdk/toolchains/cpu-baseline.cmake"]
    paths += sorted((ROOT / "native").rglob("*"))
    paths += patches.input_files("cycles", "cycles_sdk")
    paths += [p for p in sorted((ROOT / "renderer").iterdir()) if p.is_file() and p.name!="pixi.lock"]
    paths += [ROOT / p for p in ("scripts/build_native.py", "scripts/build_config.py",
              "scripts/native_stage.py", "scripts/native_bundle.py",
              "scripts/windows_dependencies.py", "scripts/vc_runtime.py",
              "packaging/runtime_deps.cmake")]
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in paths if p.is_file()}


def identity():
    inputs=source_inputs()
    inputs.update({name:digest(ROOT/name) for name in ("pixi.lock","renderer/pixi.lock")})
    profile = os.environ.get("OPTIMIZEVDB_FAST_BUILD", "")
    tools = {}
    names = ["cmake", "ninja"]
    if sys.platform.startswith("linux"):
        names += [os.environ.get("CC","cc"), os.environ.get("CXX","c++"), "mold"]
    elif os.name == "nt":
        names += ["clang-cl","lld-link"] if profile == "1" else ["cl.exe","link.exe"]
    else:
        names += [os.environ.get("CC","clang"),os.environ.get("CXX","clang++")]
    for name in names:
        executable = shutil.which(name)
        if not executable:
            raise RuntimeError(f"Missing build tool: {name}")
        tools[Path(name).name] = digest(Path(executable).resolve())
    compiler_env = {name: os.environ.get(name,"") for name in
                    ("VCToolsVersion","WindowsSDKVersion","CFLAGS","CXXFLAGS","LDFLAGS",
                     "MACOSX_DEPLOYMENT_TARGET","OPTIMIZEVDB_RENDER_DEBUG_SYMBOLS")}
    record = {"schema": 1, "target": target(), "profile": profile,
              "tools": tools, "compiler_environment": compiler_env,
              "inputs": inputs}
    key = hashlib.sha256(json.dumps(record,sort_keys=True).encode()).hexdigest()
    return dict(record,key=key)


def real_proof(report):
    return (report.get("renderer")=="hdCycles" and report.get("device",{}).get("backend")=="CPU" and
            report.get("volume_signal",0)>.01 and report.get("lossless_max_abs",1)<.005 and
            report.get("world_spread",1)<.005 and bool(report.get("live_scene_index")))


def verify(root, expected_key=None):
    root = Path(root)
    record = json.loads((root / MARKER).read_text(encoding="utf-8"))
    if record.get("target") != target() or record.get("status") != "qualified":
        raise RuntimeError("Unqualified or wrong-target native bundle")
    if expected_key is not None and record.get("key") != expected_key:
        raise RuntimeError("Native bundle build identity mismatch")
    if record.get("files") != inventory(root):
        raise RuntimeError("Native bundle inventory mismatch")
    if not real_proof(json.loads((root / "qualified-render.json").read_text(encoding="utf-8"))):
        raise RuntimeError("Native bundle is missing the real CPU proof")
    for name,relative in (("native","optimizevdb-worker"),("renderer","optimizevdb-render-worker")):
        if not (root / name / (relative+(".exe" if os.name=="nt" else ""))).is_file():
            raise RuntimeError(f"Missing qualified {name} worker")
    return record


def verify_consumer(root, expected_key, manifest_sha256):
    if not re.fullmatch(r"[0-9a-f]{64}",expected_key) or not re.fullmatch(r"[0-9a-f]{64}",manifest_sha256):
        raise RuntimeError("Explicit native key and manifest SHA-256 required")
    if digest(root/MARKER)!=manifest_sha256:
        raise RuntimeError("Native manifest SHA-256 mismatch")
    record=verify(root,expected_key)
    fields=("schema","target","profile","tools","compiler_environment","inputs")
    identity_record={name:record[name] for name in fields}
    if hashlib.sha256(json.dumps(identity_record,sort_keys=True).encode()).hexdigest()!=expected_key:
        raise RuntimeError("Native bundle identity is inconsistent")
    inputs=dict(record["inputs"])
    for name,notice in (("pixi.lock","pixi.lock"),("renderer/pixi.lock","renderer-pixi.lock")):
        if inputs.pop(name,None)!=digest(root/"notices"/notice):
            raise RuntimeError("Native dependency lock mismatch")
    if inputs!=source_inputs():
        raise RuntimeError("Native source/staging inputs changed since qualification")
    return record


def archive_bundle(root, output):
    verify(root)
    with tarfile.open(output,"w") as archive:
        archive.add(root,arcname="qualified-native")


def extract_bundle(archive, root):
    if root.exists():
        raise RuntimeError("Refusing to replace existing native bundle")
    root.parent.mkdir(parents=True,exist_ok=True)
    with tarfile.open(archive,"r") as stream:
        members=stream.getmembers()
        for member in members:
            parts=Path(member.name).parts
            if not parts or parts[0]!="qualified-native" or ".." in parts or not (member.isfile() or member.isdir()):
                raise RuntimeError("Invalid native archive member")
        stream.extractall(root.parent,filter="data")
    if root.name!="qualified-native":
        raise RuntimeError("Native archive destination must be qualified-native")


def render_proof(root, report):
    env = os.environ.copy()
    suffix = ".exe" if os.name == "nt" else ""
    env.update(OPTIMIZEVDB_WORKER=str(root/"native"/("optimizevdb-worker"+suffix)),
               OPTIMIZEVDB_RENDERER=str(root/"renderer"/("optimizevdb-render-worker"+suffix)),
               OPTIMIZEVDB_TRACE_RENDER="1",OPTIMIZEVDB_CI_BACKTRACE="1")
    env.pop("OPTIMIZEVDB_RENDERER_PREFIX",None)
    subprocess.run([sys.executable,"-m","scripts.render_smoke","--report",str(report)],
                   cwd=ROOT,env=env,check=True)
    if not real_proof(json.loads(report.read_text(encoding="utf-8"))):
        raise RuntimeError("Unqualified native runtime")


def prepare(root):
    record = identity()
    if root.exists():
        shutil.rmtree(root)
    stage_native(root,RENDERER_DIR,RENDERER_PREFIX)
    # The marker activates the same isolated worker environment as the
    # installed product while the actual runtime is being qualified.
    (root/MARKER).write_text(json.dumps(dict(record,status="qualifying")),encoding="utf-8")
    render_proof(root,root/"qualified-render.json")
    record.update(status="qualified",files=inventory(root))
    (root/MARKER).write_text(json.dumps(record,indent=2)+"\n",encoding="utf-8")
    verify(root,record["key"])
    print("Qualified native bundle:",record["key"],flush=True)


def copy_verified(root, app):
    record = verify(root)
    for path in root.iterdir():
        dest=app/path.name
        if dest.exists():
            raise RuntimeError(f"Native/application payload collision: {dest}")
        if path.is_dir():
            shutil.copytree(path,dest,symlinks=True)
        else:
            shutil.copy2(path,dest)
    for relative,expected in record["files"].items():
        if digest(app/relative)!=expected:
            raise RuntimeError(f"Native bundle copy failed: {relative}")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("key","prepare","verify","prove","archive","extract"))
    parser.add_argument("--bundle",type=Path,default=DEFAULT)
    parser.add_argument("--archive",type=Path,default=ROOT/"build/qualified-native.tar")
    parser.add_argument("--consume-key")
    parser.add_argument("--manifest-sha256")
    args=parser.parse_args()
    root=args.bundle.resolve()
    if bool(args.consume_key)!=bool(args.manifest_sha256):
        parser.error("--consume-key and --manifest-sha256 are required together")
    if args.action=="key":
        print(identity()["key"])
    elif args.action=="prepare":
        prepare(root)
    elif args.action=="archive":
        archive_bundle(root,args.archive)
    elif args.action=="extract":
        extract_bundle(args.archive,root)
    else:
        if args.consume_key:
            verify_consumer(root,args.consume_key,args.manifest_sha256)
        else:
            verify(root,identity()["key"])
        if args.action=="prove":
            render_proof(root,ROOT/"render-smoke.json")
        print("Verified qualified native bundle",flush=True)


if __name__=="__main__":
    main()
