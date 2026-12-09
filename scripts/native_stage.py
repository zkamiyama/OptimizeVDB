"""Stage a native runtime independently of the Python application."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile

from scripts.package_environment import clean_runtime_env
from optimizevdb.sdk_runtime import library_dirs, plugin_dirs, worker_root

ROOT=Path(__file__).resolve().parents[1]
DIST=ROOT/"dist"
SUFFIX=".exe" if os.name=="nt" else ""
VERSION="0.1.0"
MAC=sys.platform=="darwin"

def run(*args,env=None,cwd=ROOT,capture=False):
    return subprocess.run([str(x) for x in args],check=True,cwd=cwd,env=env,
                          text=True,capture_output=capture)

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

def copy_unique(src,dst):
    if dst.exists():
        if digest(src)!=digest(dst):
            raise RuntimeError(f"Runtime filename collision: {dst.name}")
    else:
        shutil.copy2(src,dst)

def is_binary(path):
    if not path.is_file():
        return False
    with path.open("rb") as f:
        magic=f.read(4)
    return magic==b"\x7fELF" or magic in (b"\xcf\xfa\xed\xfe",b"\xfe\xed\xfa\xcf",
                                         b"\xca\xfe\xba\xbe",b"\xbe\xba\xfe\xca")

def relocate(folder):
    if os.name=="nt":
        return
    for f in sorted(folder.rglob("*")):
        if not is_binary(f):
            continue
        if MAC:
            deps=run("otool","-L",f,capture=True).stdout.splitlines()[1:]
            for line in deps:
                old=line.strip().split(" (compatibility",1)[0]
                if not old or old.startswith(("/System/Library/","/usr/lib/")):
                    continue
                basename=Path(old).name
                if basename==f.name and f.suffix==".dylib":
                    continue
                if not (folder/basename).is_file():
                    raise RuntimeError(f"Cannot relocate {f.name}: {old}")
                rel=(Path(os.path.relpath(folder,f.parent))/basename).as_posix()
                run("install_name_tool","-change",old,"@loader_path/"+rel,f)
            if f.suffix==".dylib":
                run("install_name_tool","-id","@loader_path/"+f.name,f)
            run("codesign","--force","--sign","-",f)
        else:
            rel=Path(os.path.relpath(folder,f.parent)).as_posix()
            run("patchelf","--set-rpath","$ORIGIN" if rel=="." else "$ORIGIN/"+rel,f)

def origin_path(prefix, path, origins):
    if origins is None:
        return
    prefix = prefix.resolve()
    # Preserve the *normalized* target path. macOS otool dependency paths
    # frequently contain bin/../lib and sometimes nested ../ segments.
    # Those are aliases, not missing package ownership.
    source = path.resolve()
    if source.is_relative_to(prefix) and source.is_file():
        origins.add(source.relative_to(prefix).as_posix())


def stage_usd_plugins(prefix,destination,origins=None):
    """Keep plugin resources and copy dynamically loaded USD libraries.

    Runtime dependency scanning of the executable alone cannot discover
    libraries loaded by PlugRegistry at runtime.
    """
    roots=[]
    for base in (prefix,prefix/"Library"):
        for relative in ("lib/usd","bin/usd","plugin/usd"):
            directory=(base/relative).resolve()
            if directory.is_dir() and directory not in roots:
                roots.append(directory)
    if not roots:
        raise RuntimeError("No OpenUSD plugin resources in renderer Pixi environment")
    dest=destination/"usd-resources"
    dest.mkdir()
    includes=[]
    libraries=set()
    for index,root in enumerate(roots):
        copied=dest/str(index)
        # Schema code-generation templates are not registered runtime plugins.
        shutil.copytree(root,copied,symlinks=False,
                        ignore=shutil.ignore_patterns("codegenTemplates"))
        for staged in copied.rglob("*"):
            if staged.is_file():
                origin_path(prefix, root / staged.relative_to(copied), origins)
        if (copied/"plugInfo.json").is_file():
            includes.append(f"{index}/plugInfo.json")
        else:
            includes.append(f"{index}/*/resources/")
        for new in copied.rglob("plugInfo.json"):
            old=root/new.relative_to(copied)
            # OpenUSD-generated plugInfo.json permits leading # comment lines.
            raw=old.read_text(encoding="utf-8-sig")
            data=json.loads("\n".join(line for line in raw.splitlines()
                                      if not line.lstrip().startswith("#")))
            changed=False
            for plugin in data.get("Plugins",[]):
                if plugin.get("Type")!="library" or not plugin.get("LibraryPath"):
                    continue
                original_root=(old.parent/plugin.get("Root",".")).resolve()
                installed_root=(new.parent/plugin.get("Root",".")).resolve()
                library=(original_root/plugin["LibraryPath"]).resolve()
                if not library.is_file():
                    name=Path(plugin["LibraryPath"]).name
                    candidates=[prefix/"lib"/name,prefix/"Library/bin"/name,
                                prefix/"Library/lib"/name,prefix/"bin"/name]
                    library=next((x for x in candidates if x.is_file()),None)
                    if library is None:
                        raise RuntimeError(f"USD plugin library missing: {old}: {name}")
                libraries.add(library)
                origin_path(prefix, library, origins)
                copy_unique(library,destination/library.name)
                plugin["LibraryPath"]=Path(os.path.relpath(destination/library.name,installed_root)).as_posix()
                changed=True
            if changed:
                new.write_text(json.dumps(data,indent=2),encoding="utf-8")
    (dest/"plugInfo.json").write_text(json.dumps({"Includes":includes},indent=2),encoding="utf-8")
    return libraries

def stage_worker(executable,prefix,destination,resources=None,origins=None):
    if not executable.is_file():
        raise FileNotFoundError(executable)
    destination.mkdir(parents=True,exist_ok=True)
    if resources is not None:
        for src in resources.iterdir():
            if src.name in {"cycles","cycles.exe","cycles_precompute","cycles_precompute.exe"}:
                continue
            dst=destination/src.name
            if src.is_dir():
                shutil.copytree(src,dst,dirs_exist_ok=True,symlinks=False)
            elif src.is_file():
                copy_unique(src,dst)
    copy_unique(executable,destination/executable.name)
    plugin_libraries=set()
    if resources is not None:
        plugin_libraries.update(stage_usd_plugins(prefix,destination,origins))
        for library in (resources/"hydra").rglob("*"):
            if library.is_file() and library.suffix.lower() in {".so",".dll",".dylib"}:
                plugin_libraries.add(library)
        if not any("hdCycles" in lib.name for lib in plugin_libraries):
            raise RuntimeError("hdCycles plugin binary missing from staging input")
    if os.name=="nt":
        from scripts.windows_dependencies import resolve_dependencies
        if resources is not None:
            from scripts.vc_runtime import normalize_vc_runtime
            report=normalize_vc_runtime(destination,prefix)
            (destination/"package-vc-runtime-report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
            print("Packaged renderer VC runtime: "+json.dumps(report),flush=True)
        system32=Path(os.environ["SYSTEMROOT"])/"System32"
        private,system=resolve_dependencies(destination/executable.name,destination,prefix,system32)
        for name,libpath in sorted(private.items()):
            copy_unique(libpath,destination/libpath.name)
            print(f"Private DLL {name}: {libpath}",flush=True)
        print("Windows system imports: "+", ".join(sorted(system)),flush=True)
        return
    with tempfile.TemporaryDirectory(prefix="ovdb-deps-") as tmp:
        out=Path(tmp)/"deps.txt"
        env=os.environ.copy()
        lib=prefix/"lib"
        if MAC:
            env["DYLD_FALLBACK_LIBRARY_PATH"]=str(lib)
        else:
            env["LD_LIBRARY_PATH"]=str(lib)
        run("cmake",f"-DWORKER={executable.as_posix()}",f"-DPREFIX={prefix.as_posix()}",
            "-DLIBRARIES="+";".join(x.as_posix() for x in sorted(plugin_libraries)),
            f"-DOUTPUT={out.as_posix()}","-P",ROOT/"packaging/runtime_deps.cmake",env=env)
        for line in out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                libpath=Path(line)
                origin_path(prefix, libpath, origins)
                copy_unique(libpath,destination/libpath.name)
    relocate(destination)

def stage_native(app,renderer_dir,renderer_prefix,sdk_runtime=None):
    app.mkdir(parents=True,exist_ok=True)
    origins = {"app": set(), "renderer": set()}
    if sdk_runtime is None:
        stage_worker(ROOT/"build/native"/("optimizevdb-worker"+SUFFIX),Path(sys.prefix),app/"native",
                     origins=origins["app"])
        stage_worker(renderer_dir/("optimizevdb-render-worker"+SUFFIX),renderer_prefix,
                     app/"renderer",resources=renderer_dir,origins=origins["renderer"])
    else:
        from scripts.sdk_layout import verify
        verify(sdk_runtime)
        for name in ("optimizevdb-worker.exe","optimizevdb-render-worker.exe"):
            if not (sdk_runtime/name).is_file():
                raise RuntimeError(f"Missing SDK worker: {name}")
        shutil.copytree(sdk_runtime,app/"sdk")
        verify(app/"sdk")
    notices=app/"notices"
    notices.mkdir()
    if sdk_runtime is None:
        (notices/"native-conda-origins.json").write_text(
            json.dumps({key: sorted(value) for key,value in origins.items()}, indent=2)+"\n", encoding="utf-8")
    if sdk_runtime is not None:
        shutil.copy2(app/"sdk/sdk-runtime.json",notices/"sdk-runtime.json")
        for source in (ROOT/"sdk/sources.json",ROOT/"sdk/vcpkg.json",ROOT/"build/sdk/deps/vcpkg/status"):
            shutil.copy2(source,notices/("vcpkg-status.txt" if source.name=="status" else source.name))
        shutil.copytree(ROOT/"build/sdk/install/ovdb-notices",notices/"sdk-licenses")
        cross=ROOT/"build/sdk/cross-notices"
        if cross.is_dir():
            shutil.copytree(cross,notices/"cross-build")
    for filename in ("build-vc-runtime-report.json","package-vc-runtime-report.json"):
        report=app/"renderer"/filename
        if report.is_file():
            shutil.copy2(report,notices/filename)
    for filename in ("LICENSE","LICENSE.txt","COPYING","NOTICE"):
        f=ROOT/"build/cycles-src"/filename
        if f.is_file():
            shutil.copy2(f,notices/("Cycles-"+filename))
    (notices/"cycles-pin.txt").write_text((ROOT/"renderer/cycles-pin.txt").read_text(),encoding="utf-8")
    locks=(ROOT/"pixi.lock",ROOT/"renderer/pixi.lock") if sdk_runtime is None else (ROOT/"pixi.lock",)
    for p in locks:
        if p.is_file():
            shutil.copy2(p,notices/(("renderer-" if p.parent.name=="renderer" else "")+p.name))
    prefixes=(("app",Path(sys.prefix)),("renderer",renderer_prefix)) if sdk_runtime is None else (("app",Path(sys.prefix)),)
    for label,prefix in prefixes:
        meta=prefix/"conda-meta"
        if meta.is_dir():
            records=[]
            for p in sorted(meta.glob("*.json")):
                d=json.loads(p.read_text(encoding="utf-8"))
                records.append({k:d.get(k) for k in ("name","version","build","license","url","sha256","md5")})
            (notices/f"{label}-dependencies.json").write_text(json.dumps(records,indent=2),encoding="utf-8")
    return app
