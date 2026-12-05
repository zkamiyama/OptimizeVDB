import struct
import pytest
np=pytest.importorskip("numpy")
from optimizevdb.live import View, LatestView, decode_frame, bounds_key
from optimizevdb.render import RenderOptions
from dataclasses import replace

def test_latest_view_and_camera_does_not_invalidate_bounds():
    first=View(1,("a","b"),RenderOptions())
    second=View(2,first.pair,replace(first.options,azimuth=90))
    latest=LatestView(first)
    latest.submit(second)
    latest.submit(first)
    assert latest.get()==second
    assert bounds_key(first)==bounds_key(second)
    assert bounds_key(first)!=bounds_key(View(3,("a","c"),first.options))
    assert bounds_key(first)==bounds_key(View(3,first.pair,replace(first.options,density=2)))

def test_live_aov_generation_and_shape():
    frame=np.ones((2,3,4),dtype="<f4")
    data=struct.pack("<4I",2,100,1,3)+frame.tobytes()
    settings={"width":3,"height":2}
    assert decode_frame(data,3,settings) is None
    n,a,loads,resets=decode_frame(data,2,settings)
    assert n==100 and loads==1 and resets==3
    assert np.array_equal(a,frame)
    with pytest.raises(RuntimeError):
        decode_frame(data[:-4],2,settings)
