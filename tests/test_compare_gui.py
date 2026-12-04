import os
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
import pytest
np=pytest.importorskip("numpy")
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication
from optimizevdb.compare_gui import ComparePage

def test_display_changes_do_not_launch_render(tmp_path):
    app=QApplication.instance() or QApplication([])
    page=ComparePage()
    a,b=tmp_path/"a.vdb",tmp_path/"b.vdb"
    a.write_bytes(b"a"); b.write_bytes(b"b")
    page.add_pair(a,b)
    assert page.pair()==(a.resolve(),b.resolve())
    page.frames=(np.zeros((8,8,4),np.float32),np.ones((8,8,4),np.float32))
    page.mode.setCurrentText("Difference")
    page.wipe.setValue(25)
    page.gain.setValue(3)
    page.exposure.setValue(2)
    assert page.thread is None
    assert page.canvas.diff is not None
    assert page.can_close()
    page.close(); app.processEvents()


def test_orbit_submits_to_running_hydra_worker_without_cancellation(tmp_path):
    from types import SimpleNamespace
    from optimizevdb.live import LatestView, View
    app=QApplication.instance() or QApplication([])
    page=ComparePage()
    a,b=tmp_path/"a.vdb",tmp_path/"b.vdb"
    a.write_bytes(b"a"); b.write_bytes(b"b")
    page.add_pair(a,b)
    views=LatestView(View(page.view_generation,page.pair(),page.options()))
    page.thread=object()
    page.runner=SimpleNamespace(views=views,device=page.preferred)
    try:
        initial=views.get()
        page.orbit(10,5)
        page.restart()
        updated=views.get()
        assert updated.generation>initial.generation
        assert updated.options.azimuth!=initial.options.azimuth
        assert updated.pair==initial.pair
        assert not page.cancel.is_set()
        # Old queued AOVs must not replace the latest generation.
        page.on_live_frames(initial.generation,100,100,np.zeros((2,2,4)),np.zeros((2,2,4)))
        assert page.frames is None
    finally:
        page.thread=None; page.runner=None
        page.close(); app.processEvents()
