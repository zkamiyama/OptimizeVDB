"""Persistent interactive Hydra workers. Scene changes are USD stage deltas.

The GUI publishes a latest-only view request. Each worker has one command slot
and one atomic output slot, so neither input nor output can build a backlog.
"""
from __future__ import annotations
from contextlib import ExitStack
from dataclasses import dataclass
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from threading import Lock
import time
import numpy as np

from .render import request, choose_device, camera_from_bounds, renderer_environment, failure_message, trace_output
from .service import Cancelled
from .worker_process import popen_worker

@dataclass(frozen=True)
class View:
    generation: int
    pair: tuple
    options: object

class LatestView:
    def __init__(self, initial):
        self._lock=Lock()
        self._view=initial

    def submit(self, view):
        with self._lock:
            if view.generation>self._view.generation:
                self._view=view

    def get(self):
        with self._lock:
            return self._view

def publish(path, value):
    next_path=Path(str(path)+".next")
    next_path.write_text(json.dumps(value,allow_nan=False),encoding="utf-8")
    os.replace(next_path,path)

def decode_frame(raw, generation, settings):
    if len(raw)<16:
        raise RuntimeError("Incomplete live AOV header")
    g,percent,loads,resets=struct.unpack_from("<4I",raw)
    if g!=generation:
        return None
    if percent>100:
        raise RuntimeError("Invalid live AOV progress")
    pixels=np.frombuffer(raw,dtype="<f4",offset=16)
    if pixels.size!=settings["width"]*settings["height"]*4 or not np.isfinite(pixels).all():
        raise RuntimeError("Invalid live AOV data")
    return percent,pixels.reshape(settings["height"],settings["width"],4),loads,resets

class LiveWorker:
    def __init__(self, worker, root, source, settings):
        self.target=root/"preview.rgba"
        self.command_slot=Path(str(self.target)+".request")
        self.frame_slot=Path(str(self.target)+".live")
        self.stop_slot=Path(str(self.target)+".stop")
        config=root/"initial.json"
        root.mkdir(parents=True,exist_ok=True)
        self.generation=settings["generation"]
        self.settings=settings
        publish(config,settings)
        env=renderer_environment(worker)
        env["CYCLES_DEVICE"]=settings["device"]
        env["OPTIMIZEVDB_RENDER_THREADS"]=str(settings["threads"])
        self.stdout=tempfile.TemporaryFile()
        self.stderr=tempfile.TemporaryFile()
        try:
            self.process=popen_worker([str(worker),"serve",str(source),str(self.target),str(config)],
                stdout=self.stdout,stderr=self.stderr,env=env,shell=False)
        except BaseException:
            self.stdout.close()
            self.stderr.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        try:
            if self.process.poll() is None:
                self.stop_slot.touch()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        finally:
            try:
                if os.environ.get("OPTIMIZEVDB_TRACE_RENDER")=="1":
                    self.stdout.seek(0); self.stderr.seek(0)
                    trace_output("OVDB_LIVE_STDOUT", self.stdout.read(), 8000)
                    trace_output("OVDB_LIVE_STDERR", self.stderr.read(), 24000)
            finally:
                self.stdout.close()
                self.stderr.close()

    def check(self):
        code=self.process.poll()
        if code is not None:
            self.stdout.seek(0)
            self.stderr.seek(0)
            raise RuntimeError(failure_message(code,self.stdout.read(),self.stderr.read()))

    def submit(self,source,settings):
        self.check()
        if settings["generation"]<=self.generation:
            return
        # The reader deletes its request after loading it. Don't overwrite a
        # file which it may currently have open (especially on Windows).
        if self.command_slot.exists():
            return
        publish(self.command_slot,dict(settings,source=str(source)))
        self.generation=settings["generation"]
        self.settings=settings

    def poll(self,generation,settings):
        self.check()
        if not self.frame_slot.is_file():
            return None
        raw=self.frame_slot.read_bytes()
        self.frame_slot.unlink()
        return decode_frame(raw,generation,settings)

def settings_for(view, bounds, device):
    o=view.options
    if not (1<=o.width<=2048 and 1<=o.height<=2048 and 1<=o.samples<=4096 and
            -89<=o.elevation<=89 and .05<=o.zoom<=10):
        raise ValueError("Invalid view settings")
    return dict(generation=view.generation,width=o.width,height=o.height,samples=o.samples,
                density=o.density,blackbody=o.blackbody,density_grid=o.density_grid,
                temperature_grid=o.temperature_grid,camera=camera_from_bounds(bounds,o),seed=o.seed,
                device=device["id"],threads=max(1,(os.cpu_count() or 2)//2))

def bounds_key(view):
    o=view.options
    return (view.pair,o.density_grid,o.temperature_grid if o.blackbody>0 else None)

def live_pair(worker, views, device_id, cancel, progress, selected=lambda d:None, catalog=None):
    if catalog is None:
        catalog=request(worker,"devices",cancel=cancel)
    device=choose_device(catalog,device_id)
    selected(device)
    last_key=None
    last_bounds=None
    def prepare(view):
        nonlocal last_key,last_bounds
        key=bounds_key(view)
        if key!=last_key:
            last_bounds=[request(worker,"bounds",p,view.options.density_grid,cancel=cancel) for p in view.pair]
            if view.options.blackbody>0:
                last_bounds.extend(request(worker,"bounds",p,view.options.temperature_grid,cancel=cancel) for p in view.pair)
            last_key=key
        return settings_for(view,last_bounds,device)
    view=views.get()
    settings=prepare(view)
    with tempfile.TemporaryDirectory(prefix="ovdb-live-") as tmp, ExitStack() as stack:
        workers=[stack.enter_context(LiveWorker(worker,Path(tmp)/str(i),p,settings))
                 for i,p in enumerate(view.pair)]
        frames=[None,None]
        while not cancel.is_set():
            next_view=views.get()
            if next_view.generation!=view.generation:
                settings=prepare(next_view)
                view=next_view
                frames=[None,None]
            changed=False
            for i,w in enumerate(workers):
                w.submit(view.pair[i],settings)
                frame=w.poll(view.generation,settings)
                if frame is not None:
                    frames[i]=frame
                    changed=True
            if changed and all(f is not None for f in frames):
                progress(view.generation,min(f[0] for f in frames),100,
                         frames[0][1],frames[1][1])
            cancel.wait(.025)
    raise Cancelled("Preview cancelled")

def wait_for_frame(worker, source, settings, timeout=120):
    """Real renderer integration test helper; returns converged tagged AOV."""
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        worker.submit(source,settings)
        frame=worker.poll(settings["generation"],settings)
        if frame is not None and frame[0]==100:
            return frame
        time.sleep(.025)
    raise RuntimeError("Timed out waiting for live Hydra AOV")
