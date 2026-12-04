"""Shared CLI/GUI file planning, worker execution and safe output publication."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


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
    elif getattr(sys, "frozen", False):
        path = Path(sys.executable).parent / "native" / name
    else:
        path = Path(__file__).resolve().parents[1] / "build/native" / name
    if not path.is_file():
        raise FileNotFoundError(f"Native worker not found: {path}; run pixi run -e native build")
    return path.resolve()


def invoke(worker: Path, *args: object) -> dict:
    process = subprocess.run([str(worker), *(str(a) for a in args)],
                             capture_output=True, check=False, shell=False)
    if process.returncode:
        raise RuntimeError(process.stderr.decode("utf-8", "replace").strip()
                           or f"Native worker exited {process.returncode}")
    data = json.loads(process.stdout.decode("utf-8"))
    if data.get("schema") != 1:
        raise RuntimeError("Unsupported worker protocol")
    return data


def optimize(job: Job, worker: Path, precision: str = "preserve",
             compression: str = "auto") -> dict:
    if job.target.resolve() == job.source.resolve() or job.target.exists() or job.target.is_symlink():
        raise FileExistsError(f"Destination collision: {job.target}")
    job.target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".optimizevdb-", dir=job.target.parent) as temp:
        staged = Path(temp) / "output.vdb"
        result = invoke(worker, "rewrite", job.source, staged, precision, compression)
        if not staged.is_file() or staged.stat().st_size != result.get("output_bytes"):
            raise RuntimeError("Worker did not produce a complete output")
        # Publish without replacing an existing path, even if another job races us.
        if os.name == "nt":
            os.rename(staged, job.target)
        else:
            os.link(staged, job.target)
        result.update(source=str(job.source), target=str(job.target))
        return result
