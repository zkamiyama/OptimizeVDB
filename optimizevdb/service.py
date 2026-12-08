"""Shared CLI/GUI file planning, worker execution and safe output publication."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections.abc import Callable
import time

from .worker_process import popen_worker, windows_worker_environment
from .sdk_runtime import is_sdk, library_dirs, worker_root
from .app_runtime import installed_root, isolated_worker

try:
    import psutil
except ImportError:
    psutil = None


@dataclass(frozen=True)
class Job:
    source: Path
    target: Path


def plan(inputs: list[Path], output_dir: Path | None = None) -> list[Job]:
    sources: set[Path] = set()
    for entry in inputs:
        entry = Path(entry)
        if entry.is_dir():
            sources.update(p.resolve(strict=True) for p in entry.iterdir()
                           if p.is_file() and p.suffix.lower() == ".vdb")
        elif entry.is_file() and entry.suffix.lower() == ".vdb":
            sources.add(entry.resolve(strict=True))
        else:
            raise ValueError(f"Not a VDB file or directory: {entry}")
    if not sources:
        raise ValueError("No VDB files found")
    jobs = []
    destinations: set[str] = set()
    for source in sorted(sources):
        parent = Path(output_dir).resolve() if output_dir is not None else source.parent / "Optimized"
        target = parent / source.name
        # Reject symlink directories resolving back to the input and collisions.
        key = os.path.normcase(str(target.resolve()))
        if key in destinations or target.resolve() == source:
            raise ValueError(f"Destination collision: {target}")
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"Destination already exists: {target}")
        destinations.add(key)
        jobs.append(Job(source, target))
    return jobs


def worker_path(explicit: Path | None = None) -> Path:
    suffix = ".exe" if os.name == "nt" else ""
    name = "optimizevdb-worker" + suffix
    if explicit is not None:
        path = Path(explicit)
    elif os.environ.get("OPTIMIZEVDB_WORKER"):
        path = Path(os.environ["OPTIMIZEVDB_WORKER"])
    elif installed_root() is not None:
        path = worker_root(installed_root(), "native") / name
    else:
        path = Path(__file__).resolve().parents[1] / "build/native" / name
    if not path.is_file():
        raise FileNotFoundError(f"Native worker not found: {path}; run pixi run -e native build")
    return path.resolve()


class Cancelled(RuntimeError):
    pass


def worker_environment(worker: Path) -> dict:
    env = os.environ.copy()
    if isolated_worker(worker):
        parent = str(worker.parent)
        if os.name == "nt":
            env = windows_worker_environment(env, library_dirs(worker.parent))
        elif sys.platform == "darwin":
            env["DYLD_FALLBACK_LIBRARY_PATH"] = parent
        else:
            env["LD_LIBRARY_PATH"] = parent
    return env


def invoke(worker: Path, *args: object, cancel: Event | None = None) -> dict:
    command = [str(worker), *(str(a) for a in args)]
    if cancel is not None and cancel.is_set():
        raise Cancelled("Cancelled")
    peak = None
    with popen_worker(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          shell=False, env=worker_environment(worker)) as process:
        monitor = None
        if psutil is not None:
            try:
                monitor = psutil.Process(process.pid)
            except psutil.Error:
                pass
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise Cancelled("Cancelled")
                if monitor is not None:
                    try:
                        rss = monitor.memory_info().rss
                        peak = max(peak or 0, rss)
                    except psutil.Error:
                        pass
                try:
                    stdout, stderr = process.communicate(timeout=0.05)
                    code = process.returncode
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            process.kill()
            process.communicate()
            raise
    if code:
        raise RuntimeError(stderr.decode("utf-8", "replace").strip()
                           or f"Native worker exited {code}")
    data = json.loads(stdout.decode("utf-8"))
    if data.get("schema") != 1:
        raise RuntimeError("Unsupported worker protocol")
    data["worker_peak_rss_sampled_bytes"] = peak
    return data


def optimize(job: Job, worker: Path, precision: str = "preserve",
             compression: str = "auto", cancel: Event | None = None,
             half_grids: tuple[str, ...] = ()) -> dict:
    if job.target.resolve() == job.source.resolve() or job.target.exists() or job.target.is_symlink():
        raise FileExistsError(f"Destination collision: {job.target}")
    job.target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".optimizevdb-", dir=job.target.parent) as temp:
        staged = Path(temp) / "output.vdb"
        started = time.perf_counter()
        kwargs = {} if cancel is None else {"cancel": cancel}
        result = invoke(worker, "rewrite", job.source, staged, precision, compression, *half_grids, **kwargs)
        if cancel is not None and cancel.is_set():
            raise Cancelled("Cancelled")
        result["elapsed_seconds"] = time.perf_counter() - started
        if not staged.is_file() or staged.stat().st_size != result.get("output_bytes"):
            raise RuntimeError("Worker did not produce a complete output")
        # Publish without replacing an existing path, even if another job races us.
        if os.name == "nt":
            os.rename(staged, job.target)
        else:
            os.link(staged, job.target)
        result.update(source=str(job.source), target=str(job.target))
        return result


def run_jobs(jobs: list[Job], worker: Path, precision: str, compression: str,
             cancel: Event | None = None,
             progress: Callable[[int, int, dict], None] | None = None,
             half_grids: tuple[str, ...] = (), parallelism: int = 1) -> list[dict]:
    if not 1 <= parallelism <= 32:
        raise ValueError("Parallelism must be in 1..32")
    if half_grids and precision != "half":
        raise ValueError("Selected grids require half precision")
    token = cancel if cancel is not None else Event()
    results: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=parallelism) as pool:
        futures = {pool.submit(optimize, job, worker, precision, compression, token, half_grids): index
                   for index, job in enumerate(jobs)}
        try:
            for future in as_completed(futures):
                result = future.result()
                results[futures[future]] = result
                if progress is not None:
                    progress(len(results), len(jobs), result)
        except BaseException:
            token.set()
            for f in futures:
                f.cancel()
            raise
    return [results[i] for i in range(len(jobs))]
