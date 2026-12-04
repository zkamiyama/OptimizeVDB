"""Real Cycles render gate. No renderer mocking."""
import argparse
import json
from pathlib import Path
from threading import Event
import tempfile
from dataclasses import replace
from optimizevdb.live import LiveWorker, wait_for_frame
import numpy as np
from optimizevdb.service import worker_path, invoke, optimize, plan
from optimizevdb.render import renderer_path, request, render_pair, RenderOptions, camera_from_bounds, render_single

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
        assert n==100 and len(frames)>=1
        assert np.isfinite(a).all() and np.isfinite(b).all()
        # Keep every quality threshold; collect the uniform-world control before
        # failing so a blank render can be distinguished from a missing dome.
        rgb_std=float(np.std(a[...,:3]))
        max_error=float(np.max(np.abs(a-b)))
        # Same seed, same lossless data. Some GPU implementations have tiny variation.

        # Render a real zero-density control with the identical camera and
        # environment. A uniform background alone must be uniform; the
        # actual density grid must measurably change radiance.
        opts=RenderOptions(width=96,height=96,samples=4)
        box=request(renderer,"bounds",source,opts.density_grid)
        box_b=request(renderer,"bounds",job.target,opts.density_grid)
        camera=camera_from_bounds([box,box_b],opts)
        settings=dict(width=96,height=96,samples=4,
                      density=0.0,blackbody=0.0,density_grid=opts.density_grid,
                      temperature_grid=opts.temperature_grid,camera=camera,
                      seed=opts.seed,device=devices[0]["id"],threads=1)
        empty=render_single(renderer,source,Path(tmp)/"world.rgba",
                           Path(tmp)/"world.json",settings,Event())
        world_spread=float(np.max(np.ptp(empty[...,:3],axis=(0,1))))
        volume_signal=float(np.max(np.abs(a[...,:3]-empty[...,:3])))
        print(json.dumps({"rgb_std":rgb_std,"rgb_range":[float(a[...,:3].min()),float(a[...,:3].max())],
             "alpha_range":[float(a[...,3].min()),float(a[...,3].max())],
             "world_range":[float(empty[...,:3].min()),float(empty[...,:3].max())],
             "world_spread":world_spread,"volume_signal":volume_signal,"lossless_max_abs":max_error}),flush=True)
        assert rgb_std>1e-4, "Blank/nonvarying VDB render"
        assert max_error<0.005, f"Lossless A/B rendering differs: {max_error}"
        assert world_spread<0.005, f"Uniform world is not uniform: {world_spread}"
        assert volume_signal>0.01, f"VDB does not affect radiance: {volume_signal}"
        # Same process, Stage, delegate, device and volume across camera edits.
        live_settings=dict(settings,density=1.0,generation=1)
        with LiveWorker(renderer,Path(tmp)/"live",source,live_settings) as live:
            first=wait_for_frame(live,source,live_settings)
            assert first[2]>0, "No actual VDB field load recorded"
            orbit=dict(live_settings,generation=2,
                       camera=camera_from_bounds([box,box_b],replace(opts,azimuth=105)))
            second=wait_for_frame(live,source,orbit)
            assert second[2]==first[2], f"Camera change reloaded VDB: {first[2]} -> {second[2]}"
            assert second[3]>first[3], "Camera change did not reset accumulation"
            assert np.max(np.abs(first[1]-second[1]))>1e-4, "Camera edit did not affect pixels"
            material=dict(orbit,generation=3,density=0.0)
            third=wait_for_frame(live,source,material)
            assert third[2]==first[2], "Material-only edit reloaded VDB"
            assert np.max(np.abs(second[1]-third[1]))>0.01, "Material edit did not affect pixels"
            restored=dict(orbit,generation=4)
            fourth=wait_for_frame(live,job.target,restored)
            assert fourth[2]>third[2], "New VDB asset did not load"
            assert np.max(np.abs(second[1]-fourth[1]))<0.005, "Lossless asset rebind differs"
            live_report={"initial_field_loads":first[2],"camera_field_loads":second[2],
                         "material_field_loads":third[2],"asset_field_loads":fourth[2],
                         "reset_counts":[x[3] for x in (first,second,third,fourth)]}
        args.report.write_text(json.dumps({"device":devices[0],"samples":4,"renderer":"hdCycles",
            "live_scene_index":live_report,"world_spread":world_spread,"volume_signal":volume_signal,
            "progress_percent":[x[0] for x in frames],"lossless_max_abs":max_error,
            "compiled":catalog["compiled"]},indent=2),encoding="utf-8")

if __name__=="__main__":
    main()
