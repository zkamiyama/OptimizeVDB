"""Real Cycles render gate. No renderer mocking."""
import argparse
import json
from pathlib import Path
from threading import Event
import tempfile
import numpy as np
from optimizevdb.service import worker_path, invoke, optimize, plan
from optimizevdb.render import renderer_path, request, render_pair, RenderOptions

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--backend",default="CPU")
    p.add_argument("--report",type=Path,default=Path("render-smoke.json"))
    args=p.parse_args()
    worker=worker_path()
    renderer=renderer_path()
    catalog=request(renderer,"devices")
    devices=[d for d in catalog["devices"] if d["backend"]==args.backend and d["driver_ok"]]
    if not devices:
        raise RuntimeError(f"No detected {args.backend} device: {catalog}")
    frames=[]
    with tempfile.TemporaryDirectory() as tmp:
        source=Path(tmp)/"煙.vdb"
        invoke(worker,"fixture",source)
        job=plan([source])[0]
        optimize(job,worker,"preserve")
        render_pair(renderer,source,job.target,RenderOptions(width=96,height=96,samples=4),
                    devices[0]["id"],Event(),lambda n,t,a,b:frames.append((n,a,b)))
        n,a,b=frames[-1]
        assert n==4 and len(frames)==3
        assert np.isfinite(a).all() and np.isfinite(b).all()
        assert np.std(a[...,:3])>1e-4, "Blank/nonvarying VDB render"
        max_error=float(np.max(np.abs(a-b)))
        # Same seed, same lossless data. Some GPU implementations have tiny variation.
        assert max_error<0.005, f"Lossless A/B rendering differs: {max_error}"
        args.report.write_text(json.dumps({"device":devices[0],"samples":n,
            "checkpoints":[x[0] for x in frames],"lossless_max_abs":max_error,
            "compiled":catalog["compiled"]},indent=2),encoding="utf-8")

if __name__=="__main__":
    main()
