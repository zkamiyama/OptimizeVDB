"""Desktop optimizer. Shared worker service; no processing on the UI thread."""
from pathlib import Path
from threading import Event
import sys

from PySide6.QtCore import QObject, QThread, Signal, Slot, Qt
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFileDialog, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QComboBox, QLineEdit, QTableWidget, QTableWidgetItem,
    QProgressBar, QHeaderView, QMessageBox, QPlainTextEdit, QTabWidget,
    QSpinBox, QDialog, QListWidget, QListWidgetItem, QDialogButtonBox,
)

from .service import plan, run_jobs, worker_path, Cancelled, invoke
from .compare_gui import ComparePage


class JobRunner(QObject):
    progress = Signal(int, int, object)
    finished = Signal(str)

    def __init__(self, jobs, worker, precision, compression, cancel, half_grids, parallelism):
        super().__init__()
        self.jobs, self.worker = jobs, worker
        self.precision, self.compression, self.cancel = precision, compression, cancel
        self.half_grids,self.parallelism=half_grids,parallelism

    @Slot()
    def run(self):
        try:
            run_jobs(self.jobs, self.worker, self.precision, self.compression,
                     self.cancel, self.progress.emit,self.half_grids,self.parallelism)
            self.finished.emit("Completed")
        except Cancelled:
            self.finished.emit("Cancelled — completed files retained")
        except Exception as error:
            self.finished.emit(f"Failed: {error}")


class Inspector(QThread):
    result=Signal(object)
    failure=Signal(str)
    def __init__(self,source,worker,parent):
        super().__init__(parent)
        self.source,self.worker=source,worker
        self.cancel=Event()
    def run(self):
        try:
            self.result.emit(invoke(self.worker,"inspect",self.source,cancel=self.cancel))
        except Exception as error:
            self.failure.emit(str(error))


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("OptimizeVDB")
        self.resize(1060, 740)
        self.inputs = []
        self.thread = None
        self.cancel = Event()
        self.inspector = None
        self.half_grids = ()
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        page = QWidget()
        self.tabs.addTab(page, "Optimize")
        layout = QVBoxLayout(page)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.add_files = QPushButton("Add VDB files…")
        self.add_folder = QPushButton("Add folder…")
        self.clear = QPushButton("Clear")
        for b in (self.add_files, self.add_folder, self.clear):
            bar.addWidget(b)
        bar.addStretch()
        self.add_files.clicked.connect(self.choose_files)
        self.add_folder.clicked.connect(self.choose_folder)
        self.clear.clicked.connect(self.clear_inputs)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Source", "Input MiB", "Output MiB", "Reduction", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table)
        opts = QHBoxLayout()
        self.precision = QComboBox()
        self.precision.addItems(["preserve", "half"])
        self.precision.setToolTip("Half is lossy; tiny values may underflow.")
        self.compression = QComboBox()
        self.compression.addItems(["auto", "blosc", "zip", "none"])
        opts.addWidget(QLabel("Precision"))
        opts.addWidget(self.precision)
        opts.addWidget(QLabel("Compression"))
        opts.addWidget(self.compression)
        self.parallelism=QSpinBox()
        self.parallelism.setRange(1,32)
        self.parallelism.setValue(1)
        self.parallelism.setToolTip("Parallel frames use more RAM. Start with one worker.")
        opts.addWidget(QLabel("Frame workers"))
        opts.addWidget(self.parallelism)
        opts.addStretch()
        layout.addLayout(opts)
        gridbar=QHBoxLayout()
        self.select_grids=QPushButton("Inspect / select half grids…")
        self.select_grids.clicked.connect(self.inspect_grids)
        self.reset_grids=QPushButton("All eligible")
        self.reset_grids.clicked.connect(self.reset_half_grids)
        self.grid_label=QLabel("Half conversion: all eligible float grids")
        self.grid_label.setWordWrap(True)
        gridbar.addWidget(self.select_grids)
        gridbar.addWidget(self.reset_grids)
        gridbar.addWidget(self.grid_label,1)
        layout.addLayout(gridbar)
        out = QHBoxLayout()
        self.output = QLineEdit()
        self.output.setPlaceholderText("Default: Optimized/ alongside each source")
        self.browse = QPushButton("Browse…")
        self.browse.clicked.connect(self.choose_output)
        out.addWidget(QLabel("Output"))
        out.addWidget(self.output, 1)
        out.addWidget(self.browse)
        layout.addLayout(out)
        actions = QHBoxLayout()
        self.start = QPushButton("Optimize")
        self.stop = QPushButton("Cancel")
        self.stop.setEnabled(False)
        self.start.clicked.connect(self.start_jobs)
        self.stop.clicked.connect(self.request_cancel)
        self.progress = QProgressBar()
        actions.addWidget(self.progress, 1)
        actions.addWidget(self.start)
        actions.addWidget(self.stop)
        layout.addLayout(actions)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setMaximumHeight(140)
        layout.addWidget(self.log)
        self.compare = ComparePage()
        self.tabs.addTab(self.compare, "Compare / Render")
        self.controls = [self.add_files, self.add_folder, self.clear, self.precision,
                         self.compression, self.output, self.browse, self.start, self.parallelism,
                         self.select_grids,self.reset_grids]

    def reset_half_grids(self):
        self.half_grids=()
        self.grid_label.setText("Half conversion: all eligible float grids")

    def inspect_grids(self):
        if self.inspector is not None or not self.inputs:
            return
        row=self.table.currentRow()
        source=self.inputs[row if row>=0 else 0]
        try:
            worker=worker_path()
        except Exception as error:
            QMessageBox.warning(self,"Cannot inspect",str(error))
            return
        self.inspector=Inspector(source,worker,self)
        self.inspector.result.connect(self.show_grid_selector)
        self.inspector.failure.connect(lambda message:self.log.appendPlainText("Inspect: "+message))
        self.inspector.finished.connect(self.inspection_finished)
        self.start.setEnabled(False)
        self.select_grids.setEnabled(False)
        self.inspector.start()

    @Slot(object)
    def show_grid_selector(self,data):
        dlg=QDialog(self)
        dlg.setWindowTitle("Grid inspection and half selection")
        layout=QVBoxLayout(dlg)
        layout.addWidget(QLabel("Checked eligible grids will use half storage when Half mode is selected."))
        gridlist=QListWidget()
        for g in data["grids"]:
            text=f'{g["name"]} · {g["type"]} · {g["active_voxels"]:,} active voxels'
            item=QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole,g["name"])
            if g.get("half_eligible"):
                item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable)
                checked=not self.half_grids or g["name"] in self.half_grids
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            else:
                item.setFlags(item.flags()&~Qt.ItemFlag.ItemIsUserCheckable)
            gridlist.addItem(item)
        layout.addWidget(gridlist)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        dlg.resize(620,350)
        if dlg.exec()==QDialog.DialogCode.Accepted:
            selected=tuple(gridlist.item(i).data(Qt.ItemDataRole.UserRole)
                           for i in range(gridlist.count())
                           if gridlist.item(i).checkState()==Qt.CheckState.Checked)
            if selected:
                self.half_grids=selected
                self.grid_label.setText("Half conversion: "+", ".join(selected))
                self.precision.setCurrentText("half")
            else:
                self.reset_half_grids()
                self.precision.setCurrentText("preserve")

    @Slot()
    def inspection_finished(self):
        self.inspector.deleteLater()
        self.inspector=None
        if self.thread is None:
            self.start.setEnabled(True)
            self.select_grids.setEnabled(True)

    def choose_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Select VDB files", "", "OpenVDB (*.vdb *.VDB)")
        self.add_inputs([Path(f) for f in files])

    def choose_folder(self):
        name = QFileDialog.getExistingDirectory(self, "Select sequence folder")
        if name:
            self.add_inputs([p for p in Path(name).iterdir()
                             if p.is_file() and p.suffix.lower() == ".vdb"])

    def choose_output(self):
        name = QFileDialog.getExistingDirectory(self, "Output folder")
        if name:
            self.output.setText(name)

    def add_inputs(self, paths):
        self.inputs = sorted(set(self.inputs).union(p.resolve() for p in paths))
        self.refresh()

    def clear_inputs(self):
        self.inputs.clear()
        self.refresh()

    def refresh(self):
        self.table.setRowCount(len(self.inputs))
        for row, p in enumerate(self.inputs):
            try:
                size = f"{p.stat().st_size / 1048576:.2f}"
            except OSError:
                size = "—"
            for col, value in enumerate((str(p), size, "—", "—", "Pending")):
                self.table.setItem(row, col, QTableWidgetItem(value))
        self.progress.setRange(0, max(1, len(self.inputs)))
        self.progress.setValue(0)

    def start_jobs(self):
        try:
            jobs = plan(self.inputs, Path(self.output.text()) if self.output.text() else None)
            worker = worker_path()
        except Exception as error:
            QMessageBox.warning(self, "Cannot start", str(error))
            return
        if self.precision.currentText() == "half":
            if QMessageBox.question(self, "Lossy precision", "Convert eligible float grids to half storage? Small values may be lost.") != QMessageBox.StandardButton.Yes:
                return
        self.refresh()
        self.cancel.clear()
        self.thread = QThread(self)
        self.runner = JobRunner(jobs, worker, self.precision.currentText(),
                                self.compression.currentText(), self.cancel,
                                self.half_grids if self.precision.currentText()=="half" else (),
                                self.parallelism.value())
        self.runner.moveToThread(self.thread)
        self.thread.started.connect(self.runner.run)
        self.runner.progress.connect(self.on_progress)
        self.runner.finished.connect(self.on_finished)
        self.runner.finished.connect(self.thread.quit)
        self.thread.finished.connect(self.runner.deleteLater)
        self.thread.finished.connect(self.cleanup_thread)
        for c in self.controls:
            c.setEnabled(False)
        self.stop.setEnabled(True)
        self.thread.start()

    @Slot()
    def request_cancel(self):
        self.cancel.set()
        self.stop.setEnabled(False)

    @Slot(int, int, object)
    def on_progress(self, completed, total, result):
        row = self.inputs.index(Path(result["source"]))
        before, after = result["input_bytes"], result["output_bytes"]
        reduction = 100 * (1 - after / before) if before else 0
        for col, value in ((2, f"{after / 1048576:.2f}"), (3, f"{reduction:+.1f}%"), (4, "Done")):
            self.table.setItem(row, col, QTableWidgetItem(value))
        self.progress.setValue(completed)
        self.log.appendPlainText(f'{result["target"]} — {result["elapsed_seconds"]:.2f} s')
        if hasattr(self, "compare"):
            self.compare.add_pair(result["source"], result["target"])

    @Slot(str)
    def on_finished(self, status):
        self.log.appendPlainText(status)

    @Slot()
    def cleanup_thread(self):
        self.thread.deleteLater()
        self.thread = None
        self.runner = None
        for c in self.controls:
            c.setEnabled(True)
        self.stop.setEnabled(False)

    def closeEvent(self, event):
        if self.inspector is not None:
            self.inspector.cancel.set()
            event.ignore()
            return
        if self.thread is not None:
            self.request_cancel()
            event.ignore()
            self.log.appendPlainText("Cancel requested. Close again once the job stops.")
        else:
            if hasattr(self, "compare") and not self.compare.can_close():
                event.ignore()
            else:
                event.accept()


def main():
    smoke = "--smoke-test" in sys.argv
    app = QApplication([a for a in sys.argv if a != "--smoke-test"])
    app.setApplicationName("OptimizeVDB")
    window = Window()
    window.show()
    if smoke:
        app.processEvents()
        window.close()
        return 0
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
