"""Headless Hydra protocol: two persistent render generations, independent AOVs."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import subprocess
import shutil
import signal
import sys
import tempfile
from queue import Queue, Empty
from threading import Event

import numpy as np
from .service import Cancelled
from .worker_process import popen_worker, windows_worker_environment
from .sdk_runtime import is_sdk, library_dirs, plugin_dirs, worker_root
from .app_runtime import installed_root, isolated_worker

@dataclass(frozen=True)
class RenderOptions:
    width: int = 384
    height: int = 384
    samples: int = 32
    density: float = 1.0
    blackbody: float = 0.0
    density_grid: str = "density"
    temperature_grid: str = "temperature"
    azimuth: float = 35.0
    elevation: float = 20.0
    zoom: float = 1.0
    parallel: bool = True
    seed: int = 12345

def renderer_path():
    name = "optimizevdb-render-worker" + (".exe" if os.name == "nt" else "")
    if os.environ.get("OPTIMIZEVDB_RENDERER"):
        path = Path(os.environ["OPTIMIZEVDB_RENDERER"])
    elif installed_root() is not None:
        path = worker_root(installed_root(), "renderer") / name
    else:
        path = Path(__file__).resolve().parents[1] / "build" / "renderer-CPU" / name
    if not path.is_file():
        raise FileNotFoundError(f"Renderer unavailable: {path}. Build renderer/pixi.toml or set OPTIMIZEVDB_RENDERER.")
    return path.resolve()

def renderer_environment(worker):
    env=os.environ.copy()
    # Each renderer can have a separate dependency prefix (CUDA/HIP/oneAPI builds).
    # Installed packages carry their own runtime files.
    root=Path(worker).parent
    sdk=is_sdk(root)
    isolated=isolated_worker(worker)
    prefix=None if isolated else os.environ.get("OPTIMIZEVDB_RENDERER_PREFIX")
    if not isolated and not prefix:
        candidate=Path(__file__).resolve().parents[1]/"renderer"/".pixi"/"envs"/"default"
        if candidate.is_dir():
            prefix=str(candidate)
    paths=list(map(str,library_dirs(root)))
    plugins=plugin_dirs(root)
    # Do not load a user DCC\x27s incompatible USD plugins.
    env.pop("PXR_PLUGINPATH_NAME",None)
    env["CYCLES_DEVICE"]="CPU"
    if env.get("OPTIMIZEVDB_TRACE_RENDER")=="1":
        env["CYCLES_LOGGING"]="1"
        env["CYCLES_LOGGING_LEVEL"]="info"
    env["USDIMAGINGGL_ENGINE_ENABLE_SCENE_INDEX"]="1"
    env["USDIMAGINGGL_ENGINE_ENABLE_SCENE_INDEX_OBSERVER_RENDERER"]="1"
    if prefix:
        paths.append(str(Path(prefix)/("Library/bin" if os.name=="nt" else "lib")))
        if os.name=="nt": paths.append(str(Path(prefix)))
        for base in (Path(prefix),Path(prefix)/"Library"):
            plugins.extend((base/"lib/usd",base/"bin/usd",base/"plugin/usd"))
    env["PXR_PLUGINPATH_NAME"]=os.pathsep.join(str(p) for p in plugins if p.is_dir())
    frozen=isolated
    if os.name=="nt":
        if isolated:
            env=windows_worker_environment(env, paths)
        else:
            env["PATH"]=os.pathsep.join(paths+[env.get("PATH","")])
    elif sys.platform=="darwin":
        # Conda install names should be relocatable; this aids developer builds.
        env["DYLD_FALLBACK_LIBRARY_PATH"]=os.pathsep.join(paths+([] if frozen else [env.get("DYLD_FALLBACK_LIBRARY_PATH","")]))
    else:
        env["LD_LIBRARY_PATH"]=os.pathsep.join(paths+([] if frozen else [env.get("LD_LIBRARY_PATH","")]))
    return env


def trace_output(label, data, limit):
    """Keep native diagnostics readable on consoles without full Unicode support."""
    if sys.stdout is None:
        return
    message = label + ":\n" + data.decode("utf-8", "replace")[-limit:]
    encoding = getattr(sys.stdout, "encoding", None)
    if encoding:
        message = message.encode(encoding, "backslashreplace").decode(encoding)
    print(message, flush=True)


def failure_message(returncode, stdout, stderr):
    detail = f"Renderer exited {returncode}"
    if os.name != "nt" and returncode < 0:
        try:
            detail += f" ({signal.Signals(-returncode).name})"
        except ValueError:
            pass
    elif os.name == "nt":
        detail += f" (0x{returncode & 0xffffffff:08X})"
    # OCIO informational messages must not hide the exit status or stdout.
    return (detail + "\nSTDERR:\n" + stderr.decode("utf-8","replace")[-12000:]
            + "\nSTDOUT:\n" + stdout.decode("utf-8","replace")[-12000:])


def crash_backtrace(command, env):
    """Optional CI-only replay of a failed synthetic render under gdb."""
    if not (sys.platform.startswith("linux") and env.get("OPTIMIZEVDB_CI_BACKTRACE") == "1"
            and ((len(command) == 5 and command[1] == "render") or
                 (len(command) >= 2 and command[1] in {"devices","bounds"}))):
        return ""
    debugger = shutil.which("gdb")
    if not debugger:
        return "\nGDB unavailable"
    with tempfile.TemporaryDirectory(prefix="ovdb-gdb-") as directory:
        replay = list(command)
        if replay[1] == "render":
            replay[3] = str(Path(directory) / "diagnostic.rgba")
        try:
            result = subprocess.run([debugger, "--batch", "-nx", "-ex", "set pagination off",
                                     "-ex", "set debuginfod enabled off",
                                     "-ex", "set print thread-events off",
                                     "-ex", "run", "-ex", "bt 40", "-ex", "info registers",
                                     "-ex", "x/8i $pc", "--args", *replay],
                                    capture_output=True, env=env, timeout=90, check=False)
            return "\nGDB replay:\n" + (result.stdout + result.stderr).decode("utf-8","replace")[-18000:]
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"\nGDB replay failed: {error}"


def request(worker, *args, cancel: Event | None = None):
    if cancel is not None and cancel.is_set():
        raise Cancelled("Preview cancelled")
    command = [str(worker), *(str(a) for a in args)]
    env = renderer_environment(worker)
    with popen_worker(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          shell=False, env=env) as p:
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise Cancelled("Preview cancelled")
                try:
                    stdout, stderr = p.communicate(timeout=.15)
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            p.kill()
            p.communicate()
            raise
        if p.returncode:
            message = f"Worker command: {command[1]}\n" + failure_message(p.returncode, stdout, stderr)
            if p.returncode < 0 and (cancel is None or not cancel.is_set()):
                message += crash_backtrace(command, env)
            raise RuntimeError(message)
    lines = [line.removeprefix("OVDB_RESULT ") for line in stdout.decode("utf-8","replace").splitlines()
             if line.startswith("OVDB_RESULT ")]
    if len(lines)!=1:
        raise RuntimeError("Missing renderer response")
    data=json.loads(lines[0])
    if data.get("schema")!=1:
        raise RuntimeError("Renderer protocol mismatch")
    return data

def choose_device(catalog, requested="auto"):
    candidates = [d for d in catalog["devices"] if d["driver_ok"]]
    if requested != "auto":
        for d in candidates:
            if d["id"] == requested:
                return d
        raise RuntimeError(f"Requested device unavailable: {requested}")
    ranks = {"OPTIX":0,"CUDA":1,"HIP":2,"METAL":3,"ONEAPI":4,"CPU":5}
    candidates = [d for d in candidates if d["backend"] in ranks]
    if not candidates:
        raise RuntimeError("No detected supported device")
    return min(candidates,key=lambda d:(ranks[d["backend"]],d["display_device"],d["id"]))

def camera_from_bounds(bounds, options):
    lo=np.min([x["min"] for x in bounds],axis=0)
    hi=np.max([x["max"] for x in bounds],axis=0)
    center=(lo+hi)*.5
    radius=max(float(np.linalg.norm(hi-lo))*.5,1e-5)
    a,e=np.radians([options.azimuth,options.elevation])
    direction=np.array([np.cos(a)*np.cos(e),np.sin(a)*np.cos(e),np.sin(e)])
    fov=math.pi/4
    distance=radius/math.sin(fov/2)*1.15/max(options.zoom,.05)
    eye=center+direction*distance
    forward=-direction
    right=np.cross(np.array([0.,0.,1.]),forward)
    right/=np.linalg.norm(right)
    up=np.cross(forward,right)
    return np.column_stack((right,up,forward,eye)).reshape(-1).tolist()

def _frame(path, settings, mailbox=False):
    raw=path.read_bytes()
    offset=4 if mailbox else 0
    count=int.from_bytes(raw[:4],"little") if mailbox else 100
    if mailbox and not 0<=count<100:
        raise RuntimeError("Invalid Hydra progress")
    pixels=np.frombuffer(raw,dtype="<f4",offset=offset)
    if pixels.size!=settings["width"]*settings["height"]*4 or not np.isfinite(pixels).all():
        raise RuntimeError("Invalid linear RGBA buffer")
    return count,pixels.reshape(settings["height"],settings["width"],4)

def render_single(worker,source,target,config,settings,cancel,update=lambda n,f:None):
    """One subprocess and one hdCycles session for the full progressive render."""
    if cancel.is_set():
        raise Cancelled("Preview cancelled")
    config.write_text(json.dumps(settings,allow_nan=False),encoding="utf-8")
    command=[str(worker),"render",str(source),str(target),str(config)]
    env=renderer_environment(worker)
    env["CYCLES_DEVICE"]=settings["device"]
    env["OPTIMIZEVDB_RENDER_THREADS"]=str(settings["threads"])
    mailbox=Path(str(target)+".progress")
    # Files, not undrained pipes: verbose native output cannot deadlock IPR.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        with popen_worker(command,stdout=stdout,stderr=stderr,env=env,shell=False) as proc:
            try:
                while proc.poll() is None:
                    if cancel.is_set():
                        raise Cancelled("Preview cancelled")
                    if mailbox.is_file():
                        n,frame=_frame(mailbox,settings,True)
                        mailbox.unlink()
                        update(n,frame)
                    cancel.wait(.035)
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            stdout.seek(0); stderr.seek(0)
            out,err=stdout.read(),stderr.read()
            if proc.returncode:
                message="Worker command: render\n"+failure_message(proc.returncode,out,err)
                if proc.returncode<0 and not cancel.is_set():
                    message+=crash_backtrace(command,env)
                raise RuntimeError(message)
    if env.get("OPTIMIZEVDB_TRACE_RENDER")=="1":
        # USD translation warnings can occur even when the process exits 0.
        trace_output("OVDB_RENDER_STDERR", err, 24000)
        trace_output("OVDB_RENDER_STDOUT", out, 8000)
    lines=[line.removeprefix("OVDB_RESULT ") for line in out.decode("utf-8","replace").splitlines()
           if line.startswith("OVDB_RESULT ")]
    if len(lines)!=1:
        raise RuntimeError("Missing Hydra renderer response")
    result=json.loads(lines[0])
    if (result.get("schema")!=1 or result.get("renderer")!="hdCycles" or
        result.get("samples")!=settings["samples"] or result.get("device")!=settings["device"]):
        raise RuntimeError("Hydra renderer result/backend mismatch")
    if result.get("field_loads",0)<1:
        raise RuntimeError("No actual OpenVDB field load reported")
    n,frame=_frame(target,settings)
    update(n,frame)
    return frame

def render_pair(worker,source,optimized,options,device_id,cancel,progress,device_selected=lambda d:None):
    if not (1<=options.width<=2048 and 1<=options.height<=2048 and
            1<=options.samples<=4096 and -89<=options.elevation<=89 and 0.05<=options.zoom<=10):
        raise ValueError("Invalid view settings")
    catalog=request(worker,"devices",cancel=cancel)
    device=choose_device(catalog,device_id)
    device_selected(device)
    bounds=[request(worker,"bounds",p,options.density_grid,cancel=cancel) for p in (source,optimized)]
    if options.blackbody>0:
        bounds.extend(request(worker,"bounds",p,options.temperature_grid,cancel=cancel) for p in (source,optimized))
    matrix=camera_from_bounds(bounds,options)
    threads=max(1,(os.cpu_count() or 2)//(2 if options.parallel else 1))
    settings=dict(width=options.width,height=options.height,samples=options.samples,
                  density=options.density,blackbody=options.blackbody,density_grid=options.density_grid,
                  temperature_grid=options.temperature_grid,camera=matrix,seed=options.seed,
                  device=device["id"],threads=threads)
    frames=[None,None]
    percents=[0,0]
    updates=Queue()
    with tempfile.TemporaryDirectory(prefix="ovdb-preview-") as tmp:
        root=Path(tmp)
        with ThreadPoolExecutor(max_workers=2 if options.parallel else 1) as pool:
            futures=[pool.submit(render_single,worker,p,root/f"{i}.rgba",root/f"{i}.json",
                                 settings,cancel,lambda n,f,i=i:updates.put((i,n,f)))
                     for i,p in enumerate((source,optimized))]
            try:
                while True:
                    for f in futures:
                        if f.done(): f.result()
                    if cancel.is_set():
                        raise Cancelled("Preview cancelled")
                    try:
                        i,n,frame=updates.get(timeout=.05)
                        # Collapse queued snapshots to latest independent AOVs.
                        frames[i]=frame; percents[i]=n
                        while True:
                            try:
                                i,n,frame=updates.get_nowait()
                                frames[i]=frame; percents[i]=n
                            except Empty:
                                break
                        if all(x is not None for x in frames):
                            progress(min(percents),100,*frames)
                    except Empty:
                        pass
                    if all(f.done() for f in futures) and updates.empty():
                        # A worker may have failed after the checks at the top
                        # of this iteration. Preserve its actual exception.
                        for f in futures:
                            f.result()
                        if any(x!=100 for x in percents):
                            raise RuntimeError("Incomplete Hydra render pair")
                        break
            except BaseException:
                cancel.set()
                raise

def display_rgb(frame, exposure=0.0):
    rgb=np.clip(frame[...,:3]*2.0**exposure,0,1)
    rgb=np.where(rgb<=.0031308,rgb*12.92,1.055*rgb**(1/2.4)-.055)
    return np.ascontiguousarray(np.round(rgb*255).astype(np.uint8))

def difference(a,b,gain=10.0):
    # Difference of linear radiance, before exposure or transfer function.
    return np.abs(a[...,:3]-b[...,:3])*gain
