import argparse
import json
from pathlib import Path
import sys

from .service import invoke, optimize, plan, run_jobs, worker_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="OptimizeVDB")
    parser.add_argument("--worker", type=Path, help="override native worker path")
    sub = parser.add_subparsers(dest="command", required=True)
    inspect = sub.add_parser("inspect", help="read grid statistics")
    inspect.add_argument("input", type=Path)
    compare = sub.add_parser("compare", help="measure per-grid numerical differences")
    compare.add_argument("source", type=Path)
    compare.add_argument("optimized", type=Path)
    opt = sub.add_parser("optimize", help="optimize a VDB file or directory (nonrecursive)")
    opt.add_argument("inputs", type=Path, nargs="+")
    opt.add_argument("--output-dir", type=Path)
    opt.add_argument("--precision", choices=["preserve", "half"], default="preserve")
    opt.add_argument("--half-grid", action="append", default=[], help="limit half conversion to named grids; repeat as needed")
    opt.add_argument("--jobs", type=int, default=1, help="parallel frame workers (1–32; increases RAM use)")
    opt.add_argument("--compression", choices=["auto", "blosc", "zip", "none"], default="auto")
    sub.add_parser("devices", help="list detected hdCycles backends")
    preview = sub.add_parser("render-compare", help="progressive Hydra A/B render")
    preview.add_argument("source", type=Path)
    preview.add_argument("optimized", type=Path)
    preview.add_argument("--device", default="auto", help="backend from devices (or auto)")
    preview.add_argument("--resolution", type=int, default=384)
    preview.add_argument("--samples", type=int, default=32)
    preview.add_argument("--serial", action="store_true")
    preview.add_argument("--density-grid", default="density")
    preview.add_argument("--temperature-grid", default="temperature")
    preview.add_argument("--blackbody", type=float, default=0.)
    preview.add_argument("--output", type=Path, help="optional new NPZ with linear RGBA A/B")
    args = parser.parse_args(argv)
    try:
        if args.command in ("devices", "render-compare"):
            try:
                from .render import renderer_path, request, render_pair, RenderOptions
                import numpy as np
            except ImportError as error:
                raise RuntimeError("Renderer CLI requires the desktop environment") from error
            from threading import Event
            renderer = renderer_path()
            if args.command == "devices":
                print(json.dumps(request(renderer, "devices"), ensure_ascii=True))
                return 0
            last = []
            def report(count, total, a, b):
                last[:] = [a,b]
                print(json.dumps({"progress_percent":count,"converged":count==total,
                    "samples":args.samples if count==total else None,
                    "linear_rgba_max_abs":float(np.max(np.abs(a-b))),
                    "linear_rgba_mae":float(np.mean(np.abs(a-b)))}), flush=True)
            opts = RenderOptions(width=args.resolution,height=args.resolution,
                                 samples=args.samples,parallel=not args.serial,
                                 density_grid=args.density_grid,temperature_grid=args.temperature_grid,
                                 blackbody=args.blackbody)
            cancel = Event()
            if args.output and args.output.exists():
                raise FileExistsError(args.output)
            render_pair(renderer,args.source,args.optimized,opts,args.device,cancel,report)
            if args.output:
                with args.output.open("xb") as f:
                    np.savez(f,source=last[0],optimized=last[1])
            return 0
        worker = worker_path(args.worker)
        if args.command == "inspect":
            print(json.dumps(invoke(worker, "inspect", args.input), ensure_ascii=True))
        elif args.command == "compare":
            print(json.dumps(invoke(worker, "compare", args.source, args.optimized), ensure_ascii=True))
        else:
            run_jobs(plan(args.inputs, args.output_dir), worker, args.precision, args.compression,
                     progress=lambda n,t,r:print(json.dumps(r,ensure_ascii=True),flush=True),
                     half_grids=tuple(args.half_grid),parallelism=args.jobs)
        return 0
    except (OSError, ValueError, RuntimeError) as e:
        print(f"OptimizeVDB: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
