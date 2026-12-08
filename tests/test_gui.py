import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication
from optimizevdb.gui import Window


def test_gui_construct_and_add(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = Window()
    source = tmp_path / "smoke.vdb"
    source.write_bytes(b"synthetic")
    window.add_inputs([source, source])
    assert window.table.rowCount() == 1
    assert window.precision.currentText() == "preserve"
    window.clear_inputs()
    assert window.table.rowCount() == 0
    window.close()
    app.processEvents()
