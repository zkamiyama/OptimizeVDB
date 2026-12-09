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
import tomllib

from scripts.package_environment import clean_runtime_env
from optimizevdb.sdk_runtime import library_dirs, plugin_dirs, worker_root

ROOT=Path(__file__).resolve().parents[1]
DIST=ROOT/"dist"
SUFFIX=".exe" if os.name=="nt" else ""
VERSION=tomllib.loads((ROOT/"pixi.toml").read_text(encoding="utf-8"))["workspace"]["version"]
MAC=sys.platform=="darwin"

def run(*args,env=None,cwd=ROOT,capture=False):
    return subprocess.run([str(x) for x in args],check=True,cwd=cwd,env=env,
                          text=True,capture_output=capture)

# Keep the previous public staging helpers available to the regression tests.
from scripts.native_stage import digest, stage_usd_plugins, stage_worker, stage_native


def stage(renderer_dir,renderer_prefix,sdk_runtime=None,*,portable=False,native_bundle=None,launchers=None):
    DIST.mkdir(exist_ok=True)
    app=DIST/"OptimizeVDB"
    if app.exists():
        shutil.rmtree(app)
    if portable:
        from scripts.python_runtime import stage as stage_python
        app.mkdir()
        stage_python(app,launchers)
    else:
        run(sys.executable,"-m","PyInstaller","--noconfirm","--distpath",DIST,
            "--workpath",ROOT/"build/pyinstaller",ROOT/"packaging/OptimizeVDB.spec")
    if native_bundle is not None:
        from scripts.native_bundle import copy_verified
        copy_verified(native_bundle,app)
    else:
        stage_native(app,renderer_dir,renderer_prefix,sdk_runtime)
    if native_bundle is not None and (ROOT/"pixi.lock").is_file():
        shutil.copy2(ROOT/"pixi.lock",app/"notices/packager-pixi.lock")
    if portable:
        from scripts.python_runtime import LOCK
        shutil.copy2(LOCK,app/"notices/python-runtime-win64.json")
        shutil.copy2(app/"python/runtime-manifest.json",app/"notices/python-runtime-manifest.json")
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

def inno_compiler():
    from scripts.release_compliance import find_inno_compiler
    compiler = find_inno_compiler()
    print(f"Using Inno Setup compiler: {compiler}", flush=True)
    return compiler


def windows_package(app, *, release_version=VERSION, portable=True, iscc=None):
    output=DIST/f"OptimizeVDB-{release_version}-win64-setup.exe"
    if portable:
        run(iscc or inno_compiler(),f"/DStageDir={app.resolve()}",f"/DProductVersion={release_version}",
            f"/O{output.parent.resolve()}",f"/F{output.stem}",ROOT/"packaging/windows.iss")
        if not output.is_file():
            raise RuntimeError("Inno Setup did not produce the installer")
        return output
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

def smoke_installer(installer,*,portable=False):
    if os.name=="nt":
        if portable:
            # A non-ASCII path also catches relocatability and launcher quoting.
            import winreg
            if (Path(os.environ["LOCALAPPDATA"])/"Programs/OptimizeVDB").exists():
                raise RuntimeError("Refusing installer smoke over an existing installation")
            for hive in (winreg.HKEY_CURRENT_USER,winreg.HKEY_LOCAL_MACHINE):
                for view in (winreg.KEY_WOW64_32KEY,winreg.KEY_WOW64_64KEY):
                    for name in ("OptimizeVDB","OptimizeVDB_is1"):
                        try:
                            with winreg.OpenKey(hive,r"Software\Microsoft\Windows\CurrentVersion\Uninstall"+"\\"+name,0,winreg.KEY_READ|view):
                                raise RuntimeError("Refusing installer smoke over a registered installation")
                        except FileNotFoundError:
                            pass
            with tempfile.TemporaryDirectory(prefix="ovdb-inno-") as tmp:
                directory=Path(tmp)/"インストール smoke test"
                silent=("/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART")
                try:
                    run(installer,*silent,"/SP-",f"/DIR={directory}",f"/LOG={Path(tmp)/'setup.log'}")
                    smoke(directory/"payload")
                finally:
                    candidates=list(directory.glob("unins*.exe"))
                    if len(candidates)==1:
                        run(candidates[0],*silent)
                    elif directory.exists():
                        raise RuntimeError("Inno uninstaller missing or ambiguous")
                if (directory/"payload").exists():
                    raise RuntimeError("Inno uninstall left application payload")
            return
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
    p.add_argument("--native-bundle",type=Path,help="Use a qualified, separately built native runtime")
    p.add_argument("--legacy-windows",action="store_true",help="Explicit local migration fallback: PyInstaller plus NSIS")
    p.add_argument("--launchers",type=Path,help="Already cross-built Windows GUI and CLI launchers")
    a=p.parse_args()
    if a.sdk_runtime and a.native_bundle:
        p.error("Choose exactly one native runtime provider")
    if a.legacy_windows and (os.name!="nt" or a.rc_tag):
        p.error("Legacy Windows packaging is a development comparison only")
    portable=os.name=="nt" and not a.legacy_windows
    if portable and not a.launchers:
        p.error("Windows packaging consumes prebuilt launchers; --launchers is required")
    if a.rc_tag and (not a.installer_smoke or (os.name=="nt" and not a.sdk_runtime)):
        p.error("RC requires actual installer smoke and the qualified Windows cross SDK")
    if a.sdk_runtime:
        if os.name!="nt":
            p.error("SDK runtime is Windows-only")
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
        if portable:
            expected_launchers={name:digest(a.launchers/name) for name in ("OptimizeVDB.exe","OptimizeVDB-cli.exe")}
            if proof.get("launcher_sha256")!=expected_launchers:
                p.error("Windows launchers must be the exact qualified cross artifacts")
    release_version=VERSION
    if a.rc_tag:
        from scripts.rc_release import validate_tag
        from scripts.release_compliance import load_policy
        load_policy()
        release_version=validate_tag(a.rc_tag, VERSION)
    if a.resolve_linux_build_deps and not sys.platform.startswith("linux"):
        p.error("--resolve-linux-build-deps requires Linux")
    app=stage(a.renderer_dir.resolve(),a.renderer_prefix.resolve(),
              a.sdk_runtime.resolve() if a.sdk_runtime else None,portable=portable,
              native_bundle=a.native_bundle.resolve() if a.native_bundle else None,
              launchers=a.launchers.resolve() if a.launchers else None)
    prerequisite=None
    if portable:
        from scripts.system_vc import prepare_package
        prerequisite=prepare_package(app)
    # Collect actual staged bytes and third-party notices before creating an
    # installer. Legacy Windows remains development-only and is not reviewed.
    from scripts import release_compliance as compliance
    runner="windows-2022" if os.name=="nt" else ("macos-15" if MAC else "ubuntu-24.04")
    iscc=inno_compiler() if portable else None
    prefixes=[("app",Path(sys.prefix))]
    if os.name!="nt":
        prefixes.append(("renderer",a.renderer_prefix.resolve()))
    if not sys.platform.startswith("linux"):
        smoke(app)
    inventory=None
    if not a.legacy_windows:
        inventory=compliance.prepare(app,runner,prefixes,inno=iscc,release=bool(a.rc_tag))
    if sys.platform.startswith("linux"):
        installer=linux_package(app,resolve_build_deps=a.resolve_linux_build_deps,release_version=release_version)
        smoke(app)
    else:
        installer=windows_package(app,release_version=release_version,portable=portable,iscc=iscc) if os.name=="nt" else mac_package(app,release_version=release_version)
    if a.installer_smoke:
        smoke_installer(installer,portable=portable)
    report={"installer":installer.name,"bytes":installer.stat().st_size,
            "sha256":digest(installer),"platform":platform.platform(),
            "staged_smoke":"passed","installer_smoke":"passed" if a.installer_smoke else "not run",
            "signed":False,"published":False,"release_tag":a.rc_tag or None,
            "runtime_provider":"source-sdk" if a.sdk_runtime else ("qualified-bundle" if a.native_bundle else "legacy-pixi"),
            "installer_provider":"inno" if portable else ("nsis" if os.name=="nt" else ("pkgbuild" if MAC else "deb")),
            "python_runtime":"standalone" if portable else "pyinstaller"}
    if prerequisite is not None:
        report["vc_runtime_provider"]=prerequisite["provider"]
    if inventory is not None:
        report["inventory_sha256"]=inventory["inventory_sha256"]
        report["inventory_file_sha256"]=digest(DIST/"release-inventory.json")
        report["audit_provenance_sha256"]=digest(DIST/"audit-provenance.json")
        report["audit_recipes_sha256"]=digest(DIST/"audit-recipes.zip")
    if sys.platform.startswith("linux"):
        report["deb_depends"]=run("dpkg-deb","-f",installer,"Depends",capture=True).stdout.strip()
        report["installer_smoke_environment"]="ubuntu:24.04 (APT, clean container)" if a.installer_smoke else None
    (DIST/"package-report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report))

if __name__=="__main__":
    main()
