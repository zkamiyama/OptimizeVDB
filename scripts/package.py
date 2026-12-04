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

def clean_runtime_env(directory=None):
    env=os.environ.copy()
    for key in ("LD_LIBRARY_PATH","LD_LIBRARY_PATH_ORIG","DYLD_LIBRARY_PATH",
                "DYLD_FALLBACK_LIBRARY_PATH","PYTHONPATH","PYTHONHOME",
                "OPTIMIZEVDB_WORKER","OPTIMIZEVDB_RENDERER","OPTIMIZEVDB_RENDERER_PREFIX",
                "QT_PLUGIN_PATH","QML2_IMPORT_PATH","PXR_PLUGINPATH_NAME","CYCLES_DEVICE",
                "OPTIMIZEVDB_RENDER_THREADS"):
        env.pop(key,None)
    env["PATH"]=os.pathsep.join(p for p in env.get("PATH","").split(os.pathsep)
                                if ".pixi" not in p.lower() and "conda" not in p.lower())
    if os.name=="nt":
        # Test installed workers without fallback to Git, CUDA, other DCCs,
        # Visual Studio, or third-party DLLs on the runner's PATH.
        system=Path(env["SystemRoot"])
        env["PATH"]=os.pathsep.join(map(str,(system/"System32",system)))
    if directory is not None:
        env["PATH"]=str(directory)+os.pathsep+env["PATH"]
    env["QT_QPA_PLATFORM"]="offscreen"
    return env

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
        for relative in ("lib/usd","plugin/usd"):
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
        system32=Path(os.environ["SystemRoot"])/"System32"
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

def stage(renderer_dir,renderer_prefix):
    DIST.mkdir(exist_ok=True)
    app=DIST/"OptimizeVDB"
    if app.exists():
        shutil.rmtree(app)
    run(sys.executable,"-m","PyInstaller","--noconfirm","--distpath",DIST,
        "--workpath",ROOT/"build/pyinstaller",ROOT/"packaging/OptimizeVDB.spec")
    stage_worker(ROOT/"build/native"/("optimizevdb-worker"+SUFFIX),Path(sys.prefix),app/"native")
    stage_worker(renderer_dir/("optimizevdb-render-worker"+SUFFIX),renderer_prefix,
                 app/"renderer",resources=renderer_dir)
    notices=app/"notices"
    notices.mkdir()
    for filename in ("build-vc-runtime-report.json","package-vc-runtime-report.json"):
        report=app/"renderer"/filename
        if report.is_file():
            shutil.copy2(report,notices/filename)
    for filename in ("LICENSE","LICENSE.txt","COPYING","NOTICE"):
        f=ROOT/"build/cycles-src"/filename
        if f.is_file():
            shutil.copy2(f,notices/("Cycles-"+filename))
    (notices/"cycles-pin.txt").write_text((ROOT/"renderer/cycles-pin.txt").read_text(),encoding="utf-8")
    for p in (ROOT/"pixi.lock",ROOT/"renderer/pixi.lock"):
        if p.is_file():
            shutil.copy2(p,notices/(("renderer-" if p.parent.name=="renderer" else "")+p.name))
    for label,prefix in (("app",Path(sys.prefix)),("renderer",renderer_prefix)):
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

def smoke(app):
    env=clean_runtime_env(app)
    cli=app/("OptimizeVDB-cli"+SUFFIX)
    gui=app/("OptimizeVDB"+SUFFIX)
    native=app/"native"/("optimizevdb-worker"+SUFFIX)
    run(cli,"--help",env=env)
    with tempfile.TemporaryDirectory(prefix="ovdb-package-smoke-") as tmp:
        source=Path(tmp)/"煙.0001.vdb"
        run(native,"fixture",source,env=env)
        original=digest(source)
        run(cli,"optimize",source,env=env)
        optimized=source.parent/"Optimized"/source.name
        run(cli,"compare",source,optimized,env=env)
        run(cli,"devices",env=env)
        run(cli,"render-compare",source,optimized,"--resolution","96","--samples","2",env=env)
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
    a=p.parse_args()
    release_version=VERSION
    if a.rc_tag:
        from scripts.rc_release import validate_tag
        release_version=validate_tag(a.rc_tag, VERSION)
    if a.resolve_linux_build_deps and not sys.platform.startswith("linux"):
        p.error("--resolve-linux-build-deps requires Linux")
    app=stage(a.renderer_dir.resolve(),a.renderer_prefix.resolve())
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
            "signed":False,"published":False,"release_tag":a.rc_tag or None}
    if sys.platform.startswith("linux"):
        report["deb_depends"]=run("dpkg-deb","-f",installer,"Depends",capture=True).stdout.strip()
        report["installer_smoke_environment"]="ubuntu:24.04 (APT, clean container)" if a.installer_smoke else None
    (DIST/"package-report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report))

if __name__=="__main__":
    main()
