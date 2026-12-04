"""Benchmark real or generated VDBs. No source modification or fixed thresholds."""
import argparse
import json
from pathlib import Path
import tempfile
from optimizevdb.service import worker_path, invoke, plan, optimize


def run(args):
    worker = worker_path()
    rows = []
    with tempfile.TemporaryDirectory(prefix="ovdb-bench-") as folder:
        root = Path(folder)
        inputs = args.inputs
        if not inputs:
            fixture = root / "synthetic.vdb"
            invoke(worker, "fixture", fixture)
            inputs = [fixture]
        for precision in ("preserve", "half"):
            for compression in ("auto", "zip", "none"):
                output = root / f"{precision}-{compression}"
                for job in plan(inputs, output):
                    row = optimize(job, worker, precision, compression)
                    row["quality"] = invoke(worker, "compare", job.source, job.target)
                    row["reduction_percent"] = 100 * (1 - row["output_bytes"] / row["input_bytes"])
                    if precision == "preserve":
                        for grid in row["quality"]["grids"]:
                            for key in ("active", "inactive", "background"):
                                if key in grid and grid[key]["max_abs"] != 0:
                                    raise RuntimeError(f"Lossless regression: {grid}")
                    rows.append(row)
        args.report.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"Wrote {len(rows)} measurements to {args.report}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("inputs", nargs="*", type=Path)
    parser.add_argument("--report", type=Path, default=Path("benchmark.json"))
    run(parser.parse_args())
