import pytest
np=pytest.importorskip("numpy")
from optimizevdb.render import RenderOptions, camera_from_bounds, choose_device, difference, display_rgb

def test_shared_camera():
    matrix=np.array(camera_from_bounds([{"min":[0,0,0],"max":[1,2,3]}],RenderOptions())).reshape(3,4)
    assert np.allclose(matrix[:,:3].T@matrix[:,:3],np.eye(3))
    assert np.isfinite(matrix).all()

def test_device_no_silent_fallback():
    catalog={"devices":[{"id":"cpu","backend":"CPU","driver_ok":True,"display_device":False},
                        {"id":"gpu","backend":"CUDA","driver_ok":False,"display_device":False}]}
    assert choose_device(catalog)["id"]=="cpu"
    with pytest.raises(RuntimeError): choose_device(catalog,"gpu")

def test_linear_difference():
    a=np.array([[[.5,.1,2.,1.]]],np.float32)
    b=np.array([[[.25,.2,1.5,1.]]],np.float32)
    assert np.allclose(difference(a,b,2),[[[.5,.2,1.]]])
    assert display_rgb(a).dtype==np.uint8


def test_failure_reports_exit_status_and_both_streams():
    from optimizevdb.render import failure_message
    message = failure_message(-11, b"native trace", b"[OpenColorIO Info]: Color management disabled.")
    assert "-11" in message
    assert "native trace" in message
    assert "Color management disabled" in message


def test_independent_progressive_pair(monkeypatch,tmp_path):
    from optimizevdb import render
    from threading import Event
    calls=[]
    catalog={"devices":[{"id":"CPU","backend":"CPU","driver_ok":True,"display_device":False}]}
    def request(worker,command,*args,**kwargs):
        return catalog if command=="devices" else {"min":[0,0,0],"max":[1,1,1]}
    def single(worker,source,target,config,settings,cancel,update):
        calls.append(source)
        frame=np.full((2,2,4),1 if source=="A" else 2,dtype=np.float32)
        update(25,frame)
        update(100,frame)
        return frame
    monkeypatch.setattr(render,"request",request)
    monkeypatch.setattr(render,"render_single",single)
    updates=[]
    render.render_pair(None,"A","B",RenderOptions(width=2,height=2,samples=128),
                       "auto",Event(),lambda n,t,a,b:updates.append((n,t,a,b)))
    assert sorted(calls)==["A","B"]  # Exactly one session per side, not per sample.
    n,total,a,b=updates[-1]
    assert (n,total)==(100,100)
    assert np.all(a==1) and np.all(b==2)

def test_frame_mailbox(tmp_path):
    from optimizevdb.render import _frame
    path=tmp_path/"frame.progress"
    path.write_bytes((37).to_bytes(4,"little")+np.ones((2,2,4),dtype="<f4").tobytes())
    n,frame=_frame(path,{"width":2,"height":2},True)
    assert n==37 and frame.shape==(2,2,4)
    path.write_bytes(b"broken")
    with pytest.raises((RuntimeError,ValueError)):
        _frame(path,{"width":2,"height":2},True)


@pytest.mark.parametrize("encoding,expected", [
    ("cp1252", r"\u7159.vdb"),
    ("utf-8", "煙.vdb"),
])
def test_trace_output_preserves_unicode_diagnostics(monkeypatch, encoding, expected):
    import io
    import sys
    from optimizevdb.render import trace_output

    raw=io.BytesIO()
    stream=io.TextIOWrapper(raw,encoding=encoding,errors="strict")
    with monkeypatch.context() as patch:
        patch.setattr(sys,"stdout",stream)
        trace_output("OVDB_RENDER_STDERR", "native diagnostic: 煙.vdb".encode("utf-8"), 24000)
    assert "native diagnostic: "+expected in raw.getvalue().decode(encoding)


def test_pair_preserves_worker_failure_at_completion(monkeypatch):
    from optimizevdb import render
    from threading import Event

    catalog={"devices":[{"id":"CPU","backend":"CPU","driver_ok":True,"display_device":False}]}
    def request(worker,command,*args,**kwargs):
        return catalog if command=="devices" else {"min":[0,0,0],"max":[1,1,1]}

    class Future:
        def __init__(self, fails):
            self.checks=0
            self.fails=fails

        def done(self):
            self.checks+=1
            return self.checks>1

        def result(self):
            if self.fails:
                raise RuntimeError("native render failure")

    class Executor:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self,*args):
            pass

        def submit(self, fn, worker, source, *args):
            return Future(source=="A")

    monkeypatch.setattr(render,"request",request)
    monkeypatch.setattr(render,"ThreadPoolExecutor",Executor)
    with pytest.raises(RuntimeError, match="native render failure"):
        render.render_pair(None,"A","B",RenderOptions(width=2,height=2),
                           "auto",Event(),lambda *args:None)
