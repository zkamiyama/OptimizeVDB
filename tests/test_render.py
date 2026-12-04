import pytest
np=pytest.importorskip("numpy")
from optimizevdb.render import RenderOptions, camera_from_bounds, sample_ranges, choose_device, difference, display_rgb

def test_disjoint_checkpoints():
    for n in (1,3,32,33,4096):
        chunks=list(sample_ranges(n))
        assert [s for start,length in chunks for s in range(start,start+length)]==list(range(n))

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
