"""Standalone renderer protocol and matched progressive sample accumulation."""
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
from threading import Event

import numpy as np
from .service import Cancelled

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
    elif getattr(sys, "frozen", False):
        path = Path(sys.executable).parent / "renderer" / name
    else:
        path = Path(__file__).resolve().parents[1] / "build" / "renderer-CPU" / name
    if not path.is_file():
        raise FileNotFoundError(f"Renderer unavailable: {path}. Build renderer/pixi.toml or set OPTIMIZEVDB_RENDERER.")
    return path.resolve()

def renderer_environment(worker):
    env=os.environ.copy()
    # Each renderer can have a separate dependency prefix (CUDA/HIP/oneAPI builds).
    # Installed packages carry their own runtime files.
    prefix=os.environ.get("OPTIMIZEVDB_RENDERER_PREFIX")
    if not prefix and not getattr(sys,"frozen",False):
        candidate=Path(__file__).resolve().parents[1]/"renderer"/".pixi"/"envs"/"default"
        if candidate.is_dir():
            prefix=str(candidate)
    paths=[str(Path(worker).parent)]
    if prefix:
        paths.append(str(Path(prefix)/("Library/bin" if os.name=="nt" else "lib")))
    frozen=getattr(sys,"frozen",False)
    if os.name=="nt":
        env["PATH"]=os.pathsep.join(paths+[env.get("PATH","")])
    elif sys.platform=="darwin":
        # Conda install names should be relocatable; this aids developer builds.
        env["DYLD_FALLBACK_LIBRARY_PATH"]=os.pathsep.join(paths+([] if frozen else [env.get("DYLD_FALLBACK_LIBRARY_PATH","")]))
    else:
        env["LD_LIBRARY_PATH"]=os.pathsep.join(paths+([] if frozen else [env.get("LD_LIBRARY_PATH","")]))
    return env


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
            and len(command) == 5 and command[1] == "render"):
        return ""
    debugger = shutil.which("gdb")
    if not debugger:
        return "\nGDB unavailable"
    with tempfile.TemporaryDirectory(prefix="ovdb-gdb-") as directory:
        replay = list(command)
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
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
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
            message = failure_message(p.returncode, stdout, stderr)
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

def sample_ranges(samples):
    """Disjoint deterministic chunks; 1, 2, 4, 8, ... cumulative checkpoints."""
    if not 1<=samples<=4096:
        raise ValueError("Sample count outside 1..4096")
    done=0
    while done<samples:
        n=min(max(1,done),samples-done)
        yield done,n
        done+=n

def render_chunk(worker,source,target,config,settings,cancel):
    config.write_text(json.dumps(settings,allow_nan=False),encoding="utf-8")
    result=request(worker,"render",source,target,config,cancel=cancel)
    if result["samples"]!=settings["length"] or result["offset"]!=settings["offset"] or result["device"]!=settings["device"]:
        raise RuntimeError("Renderer sample range/device mismatch")
    raw=np.fromfile(target,dtype="<f4")
    if raw.size!=settings["width"]*settings["height"]*4 or not np.isfinite(raw).all():
        raise RuntimeError("Invalid linear RGBA buffer")
    return raw.reshape(settings["height"],settings["width"],4)

def render_pair(worker,source,optimized,options,device_id,cancel,progress,device_selected=lambda d:None):
    if not (1<=options.width<=2048 and 1<=options.height<=2048 and
            -89<=options.elevation<=89 and 0.05<=options.zoom<=10):
        raise ValueError("Invalid view settings")
    catalog=request(worker,"devices",cancel=cancel)
    device=choose_device(catalog,device_id)
    device_selected(device)
    # One shared camera for A and B, from their union, not separately auto-framed.
    bounds=[request(worker,"bounds",p,options.density_grid,cancel=cancel) for p in (source,optimized)]
    if options.blackbody>0:
        bounds.extend(request(worker,"bounds",p,options.temperature_grid,cancel=cancel) for p in (source,optimized))
    matrix=camera_from_bounds(bounds,options)
    sums=[None,None]
    threads=max(1,(os.cpu_count() or 2)//(2 if options.parallel else 1))
    settings=dict(width=options.width,height=options.height,samples=options.samples,
                  density=options.density,blackbody=options.blackbody,density_grid=options.density_grid,
                  temperature_grid=options.temperature_grid,camera=matrix,seed=options.seed,
                  device=device["id"],threads=threads)
    with tempfile.TemporaryDirectory(prefix="ovdb-preview-") as tmp:
        root=Path(tmp)
        with ThreadPoolExecutor(max_workers=2 if options.parallel else 1) as pool:
            for offset,length in sample_ranges(options.samples):
                if cancel.is_set():
                    raise Cancelled("Preview cancelled")
                chunk=dict(settings,offset=offset,length=length)
                futures=[]
                for i,p in enumerate((source,optimized)):
                    target=root/f"{i}-{offset}.rgba"
                    config=root/f"{i}-{offset}.json"
                    futures.append(pool.submit(render_chunk,worker,p,target,config,chunk,cancel))
                try:
                    frames=[f.result() for f in futures]
                except BaseException:
                    cancel.set()
                    raise
                for i,frame in enumerate(frames):
                    weighted=frame.astype(np.float64)*length
                    sums[i]=weighted if sums[i] is None else sums[i]+weighted
                count=offset+length
                progress(count,options.samples,*(np.asarray(x/count,dtype=np.float32) for x in sums))
                for i in range(2):
                    (root/f"{i}-{offset}.rgba").unlink()
                    (root/f"{i}-{offset}.json").unlink()

def display_rgb(frame, exposure=0.0):
    rgb=np.clip(frame[...,:3]*2.0**exposure,0,1)
    rgb=np.where(rgb<=.0031308,rgb*12.92,1.055*rgb**(1/2.4)-.055)
    return np.ascontiguousarray(np.round(rgb*255).astype(np.uint8))

def difference(a,b,gain=10.0):
    # Difference of linear radiance, before exposure or transfer function.
    return np.abs(a[...,:3]-b[...,:3])*gain
