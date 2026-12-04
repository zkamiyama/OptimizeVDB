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
