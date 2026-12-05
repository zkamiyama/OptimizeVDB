"""Matched A/B comparison with synchronized camera and display-only wipe."""
from pathlib import Path
from threading import Event
import math
import numpy as np

from PySide6.QtCore import Qt, QObject, QThread, Signal, Slot, QTimer, QRectF, QPointF, QSettings
from PySide6.QtGui import QPainter, QColor, QImage, QPen
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QComboBox, QLabel, QPushButton,
    QFileDialog, QLineEdit, QCheckBox, QSpinBox, QDoubleSpinBox, QSlider, QProgressBar,
    QGroupBox, QSizePolicy
)
from .render import renderer_path, request, render_pair, RenderOptions, display_rgb, difference
from .service import Cancelled
from .live import LatestView, View, live_pair


def qimage(rgb):
    rgb=np.ascontiguousarray(rgb,dtype=np.uint8)
    return QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],
                  QImage.Format.Format_RGB888).copy()


class Canvas(QWidget):
    orbit = Signal(float,float)
    zoom_by = Signal(float)
    wipe_changed = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(260)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
        self.a=self.b=self.diff=None
        self.mode="Split"
        self.wipe=50
        self.drag=None
        self.wiping=False

    def set_frames(self,a,b,delta):
        self.a,self.b,self.diff=a,b,delta
        self.update()

    @staticmethod
    def fitted(rect,image):
        w,h=image.width(),image.height()
        s=min(rect.width()/w,rect.height()/h)
        return QRectF(rect.center().x()-w*s/2,rect.center().y()-h*s/2,w*s,h*s)

    def paintEvent(self,event):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor("#171a1f"))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        box=QRectF(self.rect()).adjusted(10,25,-10,-10)
        if self.a is None or self.b is None:
            p.setPen(QColor("#aeb6c1"))
            p.drawText(box,Qt.AlignmentFlag.AlignCenter,"Select a source and optimized VDB to preview")
            return
        if self.mode=="Split":
            half=box.width()/2-4
            left=QRectF(box.left(),box.top(),half,box.height())
            right=QRectF(box.left()+half+8,box.top(),half,box.height())
            p.drawImage(self.fitted(left,self.a),self.a)
            p.drawImage(self.fitted(right,self.b),self.b)
            p.setPen(QColor("#e4e9ee"))
            p.drawText(QPointF(left.left(),18),"A · Original")
            p.drawText(QPointF(right.left(),18),"B · Optimized")
        elif self.mode=="Wipe":
            dest=self.fitted(box,self.a)
            p.drawImage(dest,self.a)
            edge=dest.left()+dest.width()*self.wipe/100
            p.save()
            p.setClipRect(QRectF(edge,dest.top(),dest.right()-edge,dest.height()))
            p.drawImage(dest,self.b)
            p.restore()
            p.setPen(QPen(QColor("#ffffff"),2))
            p.drawLine(QPointF(edge,dest.top()),QPointF(edge,dest.bottom()))
            p.drawText(QPointF(box.left(),18),"A · Original    |    B · Optimized")
        else:
            image={"Difference":self.diff,"Original":self.a,"Optimized":self.b}[self.mode]
            if image is not None:
                p.drawImage(self.fitted(box,image),image)
            p.setPen(QColor("#e4e9ee"))
            p.drawText(QPointF(box.left(),18),self.mode)

    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:
            self.drag=event.position()
            self.wiping=self.mode=="Wipe" and not bool(event.modifiers()&Qt.KeyboardModifier.AltModifier)

    def mouseMoveEvent(self,event):
        if self.drag is None:
            return
        pos=event.position()
        if self.wiping and self.a is not None:
            dest=self.fitted(QRectF(self.rect()).adjusted(10,25,-10,-10),self.a)
            self.wipe_changed.emit(max(0,min(100,round(100*(pos.x()-dest.left())/max(1,dest.width())))))
        else:
            self.orbit.emit((pos.x()-self.drag.x())*.5,(pos.y()-self.drag.y())*.5)
        self.drag=pos

    def mouseReleaseEvent(self,event):
        self.drag=None
        self.wiping=False

    def wheelEvent(self,event):
        self.zoom_by.emit(math.exp(event.angleDelta().y()/1200))
        event.accept()


class PreviewRunner(QObject):
    frames=Signal(int,int,object,object)
    live_frames=Signal(int,int,int,object,object)
    devices=Signal(object)
    selected=Signal(object)
    finished=Signal(str)

    def __init__(self,operation,pair,options,device,cancel,generation=1):
        super().__init__()
        self.operation,self.pair,self.options,self.device,self.cancel=operation,pair,options,device,cancel
        self.generation=generation
        self.views=LatestView(View(generation,pair,options)) if operation=="render" and options.parallel else None

    @Slot()
    def run(self):
        try:
            worker=renderer_path()
            catalog=request(worker,"devices",cancel=self.cancel)
            self.devices.emit(catalog)
            if self.views is not None:
                live_pair(worker,self.views,self.device,self.cancel,self.live_frames.emit,self.selected.emit,catalog)
            elif self.operation=="render":
                render_pair(worker,*self.pair,self.options,self.device,self.cancel,
                            self.frames.emit,self.selected.emit)
                self.finished.emit("Preview complete")
            else:
                self.finished.emit("Device enumeration complete")
        except Cancelled:
            self.finished.emit("Preview cancelled")
        except Exception as error:
            self.finished.emit(f"Preview failed: {error}")


class ComparePage(QWidget):
    def __init__(self):
        super().__init__()
        self.thread=None
        self.view_generation=0
        self.pending=False
        self.cancel=Event()
        self.pairs=[]
        self.frames=None
        self.settings=QSettings("OptimizeVDB","OptimizeVDB")
        self.preferred=str(self.settings.value("renderer/backend","auto"))
        root=QVBoxLayout(self)
        paths=QGridLayout()
        self.sequence=QComboBox()
        self.sequence.addItem("Manual pair")
        self.sequence.currentIndexChanged.connect(self.select_pair)
        paths.addWidget(QLabel("Completed frame"),0,0)
        paths.addWidget(self.sequence,0,1,1,2)
        self.a=QLineEdit()
        self.b=QLineEdit()
        for row,(label,field) in enumerate((("A · Original",self.a),("B · Optimized",self.b)),1):
            paths.addWidget(QLabel(label),row,0)
            paths.addWidget(field,row,1)
            button=QPushButton("Browse…")
            button.clicked.connect(lambda checked=False,f=field:self.browse(f))
            paths.addWidget(button,row,2)
            field.editingFinished.connect(self.invalidate)
        root.addLayout(paths)
        settings=QGroupBox("Render settings")
        controls=QGridLayout(settings)
        self.device=QComboBox()
        self.device.addItem("Auto (prefer GPU)","auto")
        self.detect=QPushButton("Detect backends")
        self.detect.clicked.connect(lambda:self.launch("devices"))
        self.device.currentIndexChanged.connect(self.device_changed)
        self.resolution=QComboBox()
        self.resolution.addItems(["192","384","512","768","1024"])
        self.resolution.setCurrentText("384")
        self.samples=QSpinBox()
        self.samples.setRange(1,4096); self.samples.setValue(32)
        self.density=QDoubleSpinBox(); self.density.setRange(0.001,1000); self.density.setDecimals(3); self.density.setValue(1)
        self.blackbody=QDoubleSpinBox(); self.blackbody.setRange(0,100); self.blackbody.setValue(0)
        self.density_grid=QLineEdit("density"); self.temperature_grid=QLineEdit("temperature")
        self.azimuth=QDoubleSpinBox(); self.azimuth.setRange(-360,360); self.azimuth.setValue(35)
        self.elevation=QDoubleSpinBox(); self.elevation.setRange(-89,89); self.elevation.setValue(20)
        self.zoom=QDoubleSpinBox(); self.zoom.setRange(.05,10); self.zoom.setValue(1); self.zoom.setSingleStep(.1)
        self.parallel=QCheckBox("Render A/B concurrently"); self.parallel.setChecked(True)
        self.auto=QCheckBox("Auto-render on changes"); self.auto.setChecked(True)
        controls.addWidget(QLabel("Backend"),0,0); controls.addWidget(self.device,0,1,1,3); controls.addWidget(self.detect,0,4)
        self.device_status=QLabel("No renderer queried"); self.device_status.setWordWrap(True)
        controls.addWidget(self.device_status,1,0,1,5)
        for i,(name,widget) in enumerate((("Resolution",self.resolution),("Samples",self.samples),
                ("Density scale",self.density),("Blackbody intensity",self.blackbody),
                ("Density grid",self.density_grid),("Temperature grid",self.temperature_grid),
                ("Azimuth",self.azimuth),("Elevation",self.elevation),("Zoom",self.zoom))):
            r=2+i//3; c=(i%3)*2
            controls.addWidget(QLabel(name),r,c)
            controls.addWidget(widget,r,c+1)
        controls.addWidget(self.parallel,5,0,1,3); controls.addWidget(self.auto,5,3,1,3)
        root.addWidget(settings)
        for control in (self.samples,self.density,self.blackbody,self.azimuth,self.elevation,self.zoom):
            control.valueChanged.connect(self.invalidate)
        for control in (self.density_grid,self.temperature_grid):
            control.editingFinished.connect(self.invalidate)
        self.resolution.currentIndexChanged.connect(self.invalidate)
        self.parallel.toggled.connect(self.invalidate)
        self.timer=QTimer(self); self.timer.setSingleShot(True); self.timer.setInterval(60)
        self.timer.timeout.connect(self.restart)
        display=QHBoxLayout()
        self.mode=QComboBox()
        self.mode.addItems(["Split","Wipe","Difference","Original","Optimized"])
        self.wipe=QSlider(Qt.Orientation.Horizontal); self.wipe.setRange(0,100); self.wipe.setValue(50)
        self.exposure=QDoubleSpinBox(); self.exposure.setRange(-10,10); self.exposure.setSingleStep(.5)
        self.gain=QDoubleSpinBox(); self.gain.setRange(.1,10000); self.gain.setValue(10)
        for name,w in (("Display",self.mode),("Wipe",self.wipe),("Exposure",self.exposure),("Difference gain",self.gain)):
            display.addWidget(QLabel(name)); display.addWidget(w)
        root.addLayout(display)
        self.canvas=Canvas()
        root.addWidget(self.canvas,1)
        self.canvas.orbit.connect(self.orbit)
        self.canvas.zoom_by.connect(lambda factor:self.zoom.setValue(self.zoom.value()*factor))
        self.canvas.wipe_changed.connect(self.wipe.setValue)
        self.mode.currentTextChanged.connect(self.display)
        self.wipe.valueChanged.connect(self.display)
        self.exposure.valueChanged.connect(self.display)
        self.gain.valueChanged.connect(self.display)
        row=QHBoxLayout()
        self.render=QPushButton("Render / restart")
        self.stop=QPushButton("Stop / release memory")
        self.stop.setEnabled(False)
        self.progress=QProgressBar()
        self.status=QLabel("Ready")
        self.status.setWordWrap(True)
        self.render.clicked.connect(self.restart); self.stop.clicked.connect(self.stop_render)
        row.addWidget(self.progress,1); row.addWidget(self.render); row.addWidget(self.stop)
        root.addLayout(row); root.addWidget(self.status)
        root.addWidget(QLabel("Drag to orbit · Wheel to zoom · Alt+drag to orbit in Wipe mode. Difference is linear RGB."))
        self.display()

    def add_pair(self,source,target):
        pair=(Path(source),Path(target))
        if pair in self.pairs:
            return
        self.pairs.append(pair)
        self.sequence.addItem(pair[0].name)
        # Do not trigger a render for each optimized frame while a batch runs.
        if len(self.pairs)==1 and not self.a.text() and not self.b.text():
            self.sequence.blockSignals(True)
            self.sequence.setCurrentIndex(1)
            self.sequence.blockSignals(False)
            self.a.setText(str(pair[0])); self.b.setText(str(pair[1]))

    @Slot(int)
    def select_pair(self,index):
        if index>0:
            a,b=self.pairs[index-1]; self.a.setText(str(a)); self.b.setText(str(b))
            self.invalidate()

    def browse(self,field):
        f,_=QFileDialog.getOpenFileName(self,"Choose VDB","","OpenVDB (*.vdb *.VDB)")
        if f:
            field.setText(f)
            self.sequence.blockSignals(True); self.sequence.setCurrentIndex(0); self.sequence.blockSignals(False)
            self.invalidate()

    def orbit(self,dx,dy):
        self.azimuth.setValue(((self.azimuth.value()+dx+180)%360)-180)
        self.elevation.setValue(self.elevation.value()+dy)

    def pair(self):
        if not self.a.text() or not self.b.text():
            return None
        a,b=Path(self.a.text()),Path(self.b.text())
        if a.is_file() and b.is_file():
            return a.resolve(),b.resolve()
        return None

    def options(self):
        res=int(self.resolution.currentText())
        return RenderOptions(width=res,height=res,samples=self.samples.value(),density=self.density.value(),
            blackbody=self.blackbody.value(),density_grid=self.density_grid.text(),
            temperature_grid=self.temperature_grid.text(),azimuth=self.azimuth.value(),
            elevation=self.elevation.value(),zoom=self.zoom.value(),parallel=self.parallel.isChecked())

    def device_changed(self):
        self.preferred=self.device.currentData()
        self.settings.setValue("renderer/backend",self.preferred)
        self.invalidate()

    def invalidate(self,*args):
        self.view_generation+=1
        self.status.setText("View/settings changed (previous image is stale)")
        self.progress.setValue(0)
        if self.auto.isChecked() and self.pair() and not self.timer.isActive():
            # Throttle rather than debounce: updates continue during orbit drag.
            self.timer.start()

    @Slot()
    def restart(self):
        self.timer.stop()
        pair=self.pair()
        if pair is None:
            self.status.setText("Select two readable VDB files")
            return
        self.view_generation+=1
        if self.thread is not None:
            runner=self.runner
            if (runner.views is not None and not self.cancel.is_set() and
                    self.parallel.isChecked() and runner.device==self.preferred):
                runner.views.submit(View(self.view_generation,pair,self.options()))
                self.progress.setValue(0)
                self.status.setText("Updating existing Hydra scene…")
                return
            # Backend changes or explicit serial mode are lifecycle changes.
            self.pending=True
            self.cancel.set()
            return
        self.launch("render")

    def launch(self,operation):
        if self.thread is not None:
            return
        pair=self.pair()
        if operation=="render" and pair is None:
            self.status.setText("Select two readable VDB files"); return
        # New generation: stale queued signals are rejected using the token.
        self.cancel=Event()
        token=self.cancel
        if operation=="render":
            self.frames=None; self.canvas.set_frames(None,None,None)
            self.progress.setRange(0,100); self.progress.setValue(0)
        self.thread=QThread(self)
        self.runner=PreviewRunner(operation,pair,self.options(),self.preferred,token,self.view_generation)
        self.runner.moveToThread(self.thread)
        self.thread.started.connect(self.runner.run)
        # Bound QObject slots execute in the GUI thread; avoid cross-thread lambdas.
        self.runner.frames.connect(self.on_frames)
        self.runner.live_frames.connect(self.on_live_frames)
        self.runner.devices.connect(self.on_devices)
        self.runner.selected.connect(self.on_selected)
        self.runner.finished.connect(self.on_finished)
        self.runner.finished.connect(self.thread.quit)
        self.thread.finished.connect(self.runner.deleteLater)
        self.thread.finished.connect(self.cleanup)
        self.detect.setEnabled(False)
        self.stop.setEnabled(True)
        self.status.setText("Detecting devices…" if operation=="devices" else "Starting progressive preview…")
        self.thread.start()

    @Slot(object)
    def on_devices(self,catalog):
        current=self.preferred
        self.device.blockSignals(True); self.device.clear()
        self.device.addItem("Auto (prefer GPU)","auto")
        for d in catalog["devices"]:
            text=d["backend"]
            if not d["driver_ok"]: text+=" (driver outdated)"
            self.device.addItem(text,d["id"])
            if not d["driver_ok"]:
                item=self.device.model().item(self.device.count()-1)
                if item is not None: item.setEnabled(False)
        if current!="auto" and self.device.findData(current)<0:
            self.device.addItem(f"Unavailable saved device: {current}",current)
        idx=self.device.findData(current)
        self.device.setCurrentIndex(max(idx,0)); self.device.blockSignals(False)
        self.device_status.setText("Compiled: "+", ".join(catalog["compiled"])+
            f" · Detected: {len(catalog['devices'])} · Actual usability checked by rendering")

    @Slot(object)
    def on_selected(self,device):
        if not self.cancel.is_set():
            self.status.setText(f'Rendering with hdCycles · {device["backend"]}')

    @Slot(int,int,int,object,object)
    def on_live_frames(self,generation,count,total,a,b):
        if generation==self.view_generation:
            self.on_frames(count,total,a,b)

    @Slot(int,int,object,object)
    def on_frames(self,count,total,a,b):
        if self.cancel.is_set():
            return
        if self.runner is not None and self.runner.views is None and self.runner.operation=="render" and self.runner.generation!=self.view_generation:
            return
        self.frames=(a,b)
        self.progress.setValue(count)
        err=float(np.max(np.abs(a[...,:3]-b[...,:3])))
        self.status.setText(f"{count}% complete · linear RGB max error {err:.6g}" + (" (progressive noise included)" if count<total else ""))
        self.display()

    def display(self,*args):
        self.canvas.mode=self.mode.currentText()
        self.canvas.wipe=self.wipe.value()
        if self.frames is not None:
            a,b=self.frames
            # Difference gain and display exposure never invoke the renderer.
            delta=difference(a,b,self.gain.value())
            self.canvas.set_frames(qimage(display_rgb(a,self.exposure.value())),
                                   qimage(display_rgb(b,self.exposure.value())),
                                   qimage(display_rgb(delta,0)))
        self.canvas.update()

    @Slot(str)
    def on_finished(self,status):
        if not self.pending and not self.timer.isActive():
            self.status.setText(status if self.frames is None else self.status.text()+" · "+status)

    @Slot()
    def cleanup(self):
        self.thread.deleteLater(); self.thread=None; self.runner=None
        self.stop.setEnabled(False); self.detect.setEnabled(True)
        if self.pending:
            self.pending=False; self.restart()

    def stop_render(self):
        self.pending=False; self.timer.stop(); self.cancel.set()

    def can_close(self):
        self.stop_render()
        if self.thread is not None:
            self.status.setText("Stopping render; close again after cancellation")
            return False
        return True
