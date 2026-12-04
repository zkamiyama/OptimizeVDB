"""Build unsigned development installers and test a relocated application payload."""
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

def stage_usd_plugins(prefix,destination):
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
                copy_unique(library,destination/library.name)
                plugin["LibraryPath"]=Path(os.path.relpath(destination/library.name,installed_root)).as_posix()
                changed=True
            if changed:
                new.write_text(json.dumps(data,indent=2),encoding="utf-8")
    (dest/"plugInfo.json").write_text(json.dumps({"Includes":includes},indent=2),encoding="utf-8")
    return libraries

def stage_worker(executable,prefix,destination,resources=None):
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
        plugin_libraries.update(stage_usd_plugins(prefix,destination))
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
                copy_unique(libpath,destination/libpath.name)
    relocate(destination)

def stage(renderer_dir,renderer_prefix,sdk_runtime=None):
    DIST.mkdir(exist_ok=True)
    app=DIST/"OptimizeVDB"
    if app.exists():
        shutil.rmtree(app)
    run(sys.executable,"-m","PyInstaller","--noconfirm","--distpath",DIST,
        "--workpath",ROOT/"build/pyinstaller",ROOT/"packaging/OptimizeVDB.spec")
    if sdk_runtime is None:
        stage_worker(ROOT/"build/native"/("optimizevdb-worker"+SUFFIX),Path(sys.prefix),app/"native")
        stage_worker(renderer_dir/("optimizevdb-render-worker"+SUFFIX),renderer_prefix,
                     app/"renderer",resources=renderer_dir)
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
    if sdk_runtime is not None:
        shutil.copy2(app/"sdk/sdk-runtime.json",notices/"sdk-runtime.json")
        for source in (ROOT/"sdk/sources.json",ROOT/"sdk/vcpkg.json",ROOT/"build/sdk/deps/vcpkg/status"):
            shutil.copy2(source,notices/("vcpkg-status.txt" if source.name=="status" else source.name))
        shutil.copytree(ROOT/"build/sdk/install/ovdb-notices",notices/"sdk-licenses")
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
                records.append({k:d.get(k) for k in ("name","version","build","license","url")})
            (notices/f"{label}-dependencies.json").write_text(json.dumps(records,indent=2),encoding="utf-8")
    return app

def linux_package(app, *, resolve_build_deps=False, release_version=VERSION):
    arch={"x86_64":"amd64","aarch64":"arm64"}.get(platform.machine())
    if not arch:
        raise RuntimeError("Unsupported Linux architecture")
    output=DIST/f"OptimizeVDB-{release_version}-{arch}.deb"
    deb_version=release_version.replace("-rc.","~rc.")
    with tempfile.TemporaryDirectory(prefix="ovdb-deb-") as tmp:
        root=Path(tmp)/"debian/optimizevdb"
        payload=root/"opt/optimizevdb"
        payload.parent.mkdir(parents=True)
        shutil.copytree(app,payload,symlinks=True)
        desktop=root/"usr/share/applications"
        desktop.mkdir(parents=True)
        (desktop/"optimizevdb.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=OptimizeVDB\nExec=/opt/optimizevdb/OptimizeVDB\nCategories=Graphics;\nTerminal=false\n",encoding="utf-8")
        commands=root/"usr/bin"; commands.mkdir(parents=True)
        cli=commands/"optimizevdb"
        cli.write_text('#!/bin/sh\nexec /opt/optimizevdb/OptimizeVDB-cli "$@"\n',encoding="utf-8")
        cli.chmod(0o755)
        control=root/"DEBIAN"; control.mkdir()
        from scripts.deb_dependencies import dependency_list
        depends=dependency_list(root,resolve_build_deps=resolve_build_deps)
        print("Debian runtime Depends: "+depends,flush=True)
        (control/"control").write_text(
            f"Package: optimizevdb\nVersion: {deb_version}\nArchitecture: {arch}\n"
            "Maintainer: OptimizeVDB contributors\n"
            f"Depends: {depends}\n"
            "Section: graphics\nPriority: optional\n"
            "Description: Experimental OpenVDB optimizer and Cycles comparison tool\n",encoding="utf-8")
        run("dpkg-deb","--root-owner-group","--build",root,output)
    return output

def mac_package(app, *, release_version=VERSION):
    output=DIST/f"OptimizeVDB-{release_version}-{platform.machine()}.pkg"
    with tempfile.TemporaryDirectory(prefix="ovdb-pkg-") as tmp:
        root=Path(tmp)
        contents=root/"Applications/OptimizeVDB.app/Contents"
        payload=contents/"Resources/payload"
        payload.parent.mkdir(parents=True)
        shutil.copytree(app,payload,symlinks=True)
        macos=contents/"MacOS"; macos.mkdir()
        launcher=macos/"OptimizeVDB"
        launcher.write_text('#!/bin/sh\nexec "$(dirname "$0")/../Resources/payload/OptimizeVDB" "$@"\n',encoding="utf-8")
        launcher.chmod(0o755)
        with (contents/"Info.plist").open("wb") as f:
            plistlib.dump({"CFBundleExecutable":"OptimizeVDB","CFBundleIdentifier":"io.github.zkamiyama.optimizevdb",
                "CFBundleName":"OptimizeVDB","CFBundlePackageType":"APPL","CFBundleVersion":VERSION,
                "CFBundleShortVersionString":VERSION,"NSHighResolutionCapable":True},f)
        run("codesign","--force","--sign","-",contents.parent)
        run("pkgbuild","--root",root,"--identifier","io.github.zkamiyama.optimizevdb",
            "--version",VERSION,"--install-location","/",output)
    return output

def windows_package(app, *, release_version=VERSION):
    output=DIST/f"OptimizeVDB-{release_version}-win64-setup.exe"
    makensis=shutil.which("makensis")
    if not makensis:
        fallback=Path(sys.prefix)/"Library/bin/makensis.exe"
        makensis=str(fallback) if fallback.is_file() else None
    if not makensis:
        raise RuntimeError("NSIS makensis is not installed")
    env=os.environ.copy()
    env["OVDB_STAGE"],env["OVDB_INSTALLER"]=str(app),str(output)
    run(makensis,ROOT/"packaging/windows.nsi",env=env)
    return output

def direct_renderer_probe(app,source,env):
    import numpy as np
    from optimizevdb.render import RenderOptions, camera_from_bounds, trace_output
    from optimizevdb.worker_process import windows_worker_environment

    root=worker_root(app,"renderer")
    worker=root/("optimizevdb-render-worker"+SUFFIX)
    child=windows_worker_environment(env,library_dirs(root))
    child["PXR_PLUGINPATH_NAME"]=os.pathsep.join(str(path) for path in plugin_dirs(root) if path.is_dir())
    child["CYCLES_DEVICE"]="CPU"
    child["OPTIMIZEVDB_RENDER_THREADS"]="1"
    def request(*args):
        result=subprocess.run([str(worker),*map(str,args)],env=child,
                              capture_output=True,timeout=90,check=False)
        trace_output("DIRECT_RENDER_STDERR",result.stderr,24000)
        trace_output("DIRECT_RENDER_STDOUT",result.stdout,8000)
        if result.returncode:
            raise RuntimeError(f"Direct renderer {args[0]} exited 0x{result.returncode & 0xffffffff:08X}")
        lines=[line.removeprefix("OVDB_RESULT ") for line in result.stdout.decode("utf-8","replace").splitlines()
               if line.startswith("OVDB_RESULT ")]
        if len(lines)!=1:
            raise RuntimeError("Direct renderer response missing")
        return json.loads(lines[0])
    bounds=request("bounds",source,"density")
    opts=RenderOptions(width=96,height=96,samples=2)
    settings=dict(width=96,height=96,samples=2,density=1.0,blackbody=0.0,
                  density_grid="density",temperature_grid="temperature",
                  camera=camera_from_bounds([bounds],opts),seed=opts.seed,device="CPU",threads=1)
    with tempfile.TemporaryDirectory(prefix="ovdb-direct-render-") as tmp:
        config=Path(tmp)/"request.json"
        output=Path(tmp)/"result.rgba"
        config.write_text(json.dumps(settings,allow_nan=False),encoding="utf-8")
        report=request("render",source,output,config)
        pixels=np.fromfile(output,dtype="<f4")
        if (report.get("field_loads",0)<1 or pixels.size!=96*96*4 or
                not np.isfinite(pixels).all() or np.std(pixels.reshape(-1,4)[:,:3])<=1e-4):
            raise RuntimeError("Direct staged render did not produce a valid volume image")
    print("Direct staged renderer diagnostic passed; original frozen CLI failure remains a release blocker.",flush=True)


def smoke(app):
    env=clean_runtime_env(app)
    cli=app/("OptimizeVDB-cli"+SUFFIX)
    gui=app/("OptimizeVDB"+SUFFIX)
    native=worker_root(app,"native")/("optimizevdb-worker"+SUFFIX)
    native_env=env
    if os.name=="nt":
        from optimizevdb.worker_process import windows_worker_environment
        native_env=windows_worker_environment(env,library_dirs(native.parent))
    # Include phase and raw Windows exception diagnostics in the actual
    # relocated/installed smoke, not only the developer proof.
    if os.environ.get("OPTIMIZEVDB_CI_BACKTRACE")=="1":
        env["OPTIMIZEVDB_TRACE_RENDER"]="1"
        env["OPTIMIZEVDB_CI_BACKTRACE"]="1"
    run(cli,"--help",env=env)
    with tempfile.TemporaryDirectory(prefix="ovdb-package-smoke-") as tmp:
        source=Path(tmp)/"煙.0001.vdb"
        run(native,"fixture",source,env=native_env)
        original=digest(source)
        run(cli,"optimize",source,env=env)
        optimized=source.parent/"Optimized"/source.name
        run(cli,"compare",source,optimized,env=env)
        run(cli,"devices",env=env)
        try:
            run(cli,"render-compare",source,optimized,"--resolution","96","--samples","2",env=env)
        except subprocess.CalledProcessError:
            if os.name=="nt" and env.get("OPTIMIZEVDB_CI_BACKTRACE")=="1":
                # An independent native replay distinguishes a broken staged
                # renderer from contamination by the frozen parent. It never
                # substitutes for the failed packaged CLI assertion.
                try:
                    direct_renderer_probe(app,source,env)
                except Exception as error:
                    print("Direct staged renderer diagnostic failed: "+ascii(str(error)),flush=True)
            raise
        if original!=digest(source):
            raise RuntimeError("Packaged CLI modified source")
    run(gui,"--smoke-test",env=env)

def smoke_installer(installer):
    if os.name=="nt":
        app=Path(os.environ["LOCALAPPDATA"])/"Programs/OptimizeVDB"
        if app.exists():
            raise RuntimeError("Refusing installer smoke over an existing installation")
        run(installer,"/S")
        try:
            smoke(app/"payload")
        finally:
            uninstaller=app/"Uninstall.exe"
            if uninstaller.is_file():
                run(uninstaller,"/S")
    elif MAC:
        with tempfile.TemporaryDirectory(prefix="ovdb-pkg-expand-") as tmp:
            dest=Path(tmp)/"expanded"
            run("pkgutil","--expand-full",installer,dest)
            candidates=list(dest.rglob("OptimizeVDB.app/Contents/Resources/payload"))
            if len(candidates)!=1:
                raise RuntimeError("Cannot locate expanded macOS payload")
            smoke(candidates[0])
    else:
        # No Pixi prefix, host driver libraries, or source tree in the container.
        # APT must resolve Depends before the real installed payload is tested.
        run("docker","run","--rm",
            "--mount",f"type=bind,source={installer.resolve()},target=/tmp/optimizevdb.deb,readonly",
            "--mount",f"type=bind,source={ROOT/'packaging/linux_smoke.sh'},target=/tmp/ovdb-smoke.sh,readonly",
            "ubuntu:24.04","bash","-ec",
            "apt-get update -qq; apt-get install -y --no-install-recommends /tmp/optimizevdb.deb; "
            "apt-get check; runuser -u nobody -- env -i PATH=/usr/bin:/bin HOME=/tmp "
            "LANG=C.UTF-8 bash /tmp/ovdb-smoke.sh",
            env=clean_runtime_env())

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--renderer-dir",type=Path,default=ROOT/"build/renderer-CPU")
    p.add_argument("--renderer-prefix",type=Path,default=ROOT/"renderer/.pixi/envs/default")
    p.add_argument("--installer-smoke",action="store_true")
    p.add_argument("--resolve-linux-build-deps",action="store_true",
                   help="Opt in to APT installation of scanner prerequisites on a disposable Linux builder")
    p.add_argument("--rc-tag", default="", help="Versioned RC installer filenames and Debian prerelease version")
    p.add_argument("--sdk-runtime",type=Path,help="Use the verified Windows source-built SDK runtime")
    a=p.parse_args()
    if a.sdk_runtime:
        if os.name!="nt" or a.rc_tag:
            p.error("SDK proof is Windows development-only until the release dependency review is updated")
        expected=(ROOT/"build/sdk/runtime").resolve()
        if a.sdk_runtime.resolve()!=expected:
            p.error("SDK runtime must be the verified build/sdk/runtime tree")
        proof_path=ROOT/"sdk-render-smoke.json"
        if not proof_path.is_file():
            p.error("Run the actual SDK CPU proof before packaging")
        proof=json.loads(proof_path.read_text(encoding="utf-8"))
        if (proof.get("sdk_runtime_sha256")!=digest(expected/"sdk-runtime.json") or
                proof.get("renderer")!="hdCycles" or proof.get("device",{}).get("backend")!="CPU" or
                proof.get("volume_signal",0)<=.01 or proof.get("lossless_max_abs",1)>=.005 or
                not proof.get("live_scene_index")):
            p.error("SDK CPU proof is missing, failed, or belongs to a different runtime")
    release_version=VERSION
    if a.rc_tag:
        from scripts.rc_release import validate_tag
        release_version=validate_tag(a.rc_tag, VERSION)
    if a.resolve_linux_build_deps and not sys.platform.startswith("linux"):
        p.error("--resolve-linux-build-deps requires Linux")
    app=stage(a.renderer_dir.resolve(),a.renderer_prefix.resolve(),
              a.sdk_runtime.resolve() if a.sdk_runtime else None)
    if sys.platform.startswith("linux"):
        installer=linux_package(app,resolve_build_deps=a.resolve_linux_build_deps,release_version=release_version)
        smoke(app)
    else:
        smoke(app)
        installer=windows_package(app,release_version=release_version) if os.name=="nt" else mac_package(app,release_version=release_version)
    if a.installer_smoke:
        smoke_installer(installer)
    report={"installer":installer.name,"bytes":installer.stat().st_size,
            "sha256":digest(installer),"platform":platform.platform(),
            "staged_smoke":"passed","installer_smoke":"passed" if a.installer_smoke else "not run",
            "signed":False,"published":False,"release_tag":a.rc_tag or None,
            "runtime_provider":"source-sdk" if a.sdk_runtime else "legacy-pixi"}
    if sys.platform.startswith("linux"):
        report["deb_depends"]=run("dpkg-deb","-f",installer,"Depends",capture=True).stdout.strip()
        report["installer_smoke_environment"]="ubuntu:24.04 (APT, clean container)" if a.installer_smoke else None
    (DIST/"package-report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report))

if __name__=="__main__":
    main()
