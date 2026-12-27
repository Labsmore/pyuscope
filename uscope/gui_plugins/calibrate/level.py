"""Live alignment display. Positive X is right and positive Y is down."""
import numpy as np
from PyQt5.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout,
                             QLabel, QPushButton, QVBoxLayout, QWidget)


class LevelPlot(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(320, 186)
        self.data = None

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor("#102538"))
        p.setPen(QColor("#d9e9ed"))
        if not self.data:
            p.drawText(self.rect(), Qt.AlignCenter, "Waiting for a grid or a bright dot")
            return
        d = self.data
        w, h = self.width(), self.height()
        side = min(w/2-12, h-38)
        grid = d["kind"] == "grid"
        image = d["gray"]
        low, high = np.percentile(image[::4, ::4], [2, 99])
        g = np.clip((image-low)*(154/max(1, high-low)), 0, 154).astype(np.uint8)
        img = QImage(g.data, g.shape[1], g.shape[0], g.strides[0], QImage.Format_Grayscale8)
        box = QRectF(w/4-side/2, (h-24-side)/2, side, side)
        p.drawImage(box, img)
        p.save()
        p.setClipRect(box)
        p.translate(box.topLeft())
        p.scale(side / img.width(), side / img.height())
        natural = QColor("#75e8fd")
        amplified = QColor("#ffc154")
        if grid:
            for pts, color in [(d["ideal"], natural),
                               (d["ideal"] + 30*(d["points"]-d["ideal"]), amplified)]:
                p.setPen(QPen(color, 1.6*img.width()/side))
                for lines in (pts, pts.transpose(1, 0, 2)):
                    for line in lines:
                        p.drawPolyline(QPolygonF([QPointF(*v) for v in line]))
        else:
            for center, color in [(d["center"], natural),
                                  (d["center"] + 30*d["vector"], amplified)]:
                p.setPen(QPen(color, 1.6*img.width()/side))
                p.drawEllipse(QPointF(*center), d["radius"], d["radius"])
        p.restore()
        p.setPen(amplified)
        p.drawText(QRectF(0, h-26, w/2, 24), Qt.AlignCenter,
                   "Grid error ×30" if grid else "Halo offset ×30")

        center = QPointF(w*.75, (h-24)/2)
        r = side*.42
        p.setPen(QPen(QColor("#597d8f"), 1))
        for frac in (.25, .5, .75, 1.):
            p.drawEllipse(center, r*frac, r*frac)
        for direction in (QPointF(r, 0), QPointF(0, r)):
            p.drawLine(center-direction, center+direction)
        span = .2 if grid else 1.
        dx, dy = d["delta"]
        norm = np.hypot(dx, dy)
        pt = center + QPointF(dx, dy)*(r/max(span, norm))
        color = amplified if norm > span else natural
        p.setPen(QPen(color, 2))
        p.drawLine(center, pt)
        p.setBrush(color)
        p.drawEllipse(pt, 5., 5.)
        p.setPen(QColor("#d9e9ed"))
        p.drawText(QRectF(w/2, h-26, w/2, 24), Qt.AlignCenter,
                   ("Δ " if d["zeroed"] else "") +
                   ("Rim 0.20%" if grid else "Rim 1 px") +
                   (" · beyond" if norm > span else ""))


class LiveLevel(QWidget):
    reading_changed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.current = self.reference = self.roi = None
        self.recent = []
        layout = QVBoxLayout(self)
        modes = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(["Auto", "Grid", "Fiducial"])
        self.mode.setCurrentText("Fiducial")
        self.mode.setToolTip("Auto recognizes the current target. Select a target to lock detection.")
        self.track = QCheckBox("Track XYZ")
        self.track.setChecked(True)
        self.track.setToolTip("Move Z repeatedly, follow best focus and center the dot in XY. "
                              "Only available in Fiducial mode.")
        self.amplitude = QDoubleSpinBox()
        self.amplitude.setRange(4., 10.)
        self.amplitude.setDecimals(1)
        self.amplitude.setSingleStep(.5)
        self.amplitude.setValue(6.)
        self.amplitude.setPrefix("Z ±")
        self.amplitude.setSuffix(" µm")
        self.amplitude.setToolTip("Z sweep either side of best focus while locked.")
        self.travel = QDoubleSpinBox()
        self.travel.setRange(.02, 5.)
        self.travel.setDecimals(3)
        self.travel.setSingleStep(.1)
        self.travel.setValue(.100)
        self.travel.setPrefix("Limit ±")
        self.travel.setSuffix(" mm")
        self.travel.setToolTip("Maximum Z travel from the starting position, including "
                               "the sweep. Check clearance before starting.")
        modes.addWidget(QLabel("Target"))
        modes.addWidget(self.mode)
        modes.addWidget(self.track)
        modes.addWidget(self.amplitude)
        modes.addWidget(self.travel)
        modes.addStretch()
        layout.addLayout(modes)
        self.phase = QLabel()
        self.phase.setWordWrap(True)
        self.phase.hide()
        layout.addWidget(self.phase)
        self.mode.currentTextChanged.connect(self.configure_tracking)
        self.track.toggled.connect(self.configure_tracking)
        self.configure_tracking()
        row = QHBoxLayout()
        self.zero = QPushButton("Set zero")
        self.zero.setToolTip("Zero the bullseye at the current median. "
                             "The left overlay always shows the raw error.")
        self.zero.clicked.connect(self.set_zero)
        self.clear = QPushButton("Clear zero")
        self.clear.clicked.connect(self.clear_zero)
        row.addWidget(self.zero)
        row.addWidget(self.clear)
        row.addWidget(QLabel("Camera   +X →   +Y ↓"), 1)
        layout.addLayout(row)
        self.plot = LevelPlot()
        self.plot.setToolTip("Cyan shows the fitted square grid or dot. Amber exaggerates "
                             "the measured deviation 30×. The bullseye uses camera axes.")
        layout.addWidget(self.plot, 1)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.PlainText)
        layout.addWidget(self.detail)
        self.invalidate("Focus a grid or bright dot, then start capture. No motion required.")

    def configure_tracking(self, *_):
        available = self.mode.isEnabled() and self.mode.currentText() == "Fiducial"
        self.track.setEnabled(available)
        self.amplitude.setEnabled(available and self.track.isChecked())
        self.travel.setEnabled(available and self.track.isChecked())

    def set_tracking(self, active):
        self.phase.clear()
        self.phase.setVisible(active)
        self.mode.setEnabled(not active)
        self.configure_tracking()

    def invalidate(self, message):
        self.roi = self.current = self.plot.data = None
        self.recent.clear()
        self.zero.setEnabled(False)
        self.clear.setEnabled(self.reference is not None)
        self.plot.update()
        self.detail.setText(message)

    def set_zero(self):
        if self.current:
            self.reference = (self.current["kind"], self.current["vector"].copy())
            self.reading_changed.emit(self.refresh())

    def clear_zero(self):
        self.reference = None
        self.clear.setEnabled(False)
        if self.current:
            self.reading_changed.emit(self.refresh())

    def display(self, data):
        if self.current and (self.current["kind"] != data["kind"] or
                             self.roi != data.get("roi") or
                             self.current.get("clipped") != data.get("clipped")):
            self.recent.clear()
        self.roi = data.get("roi")
        # Tracking emits interpolated peaks. Loss of focus
        # invalidates this history before the next measurement.
        count = 3 if "z_um" in data else 5
        self.recent = (self.recent + [data["vector"]])[-count:]
        self.current = dict(data, vector=np.median(self.recent, axis=0))
        return self.refresh()

    def refresh(self):
        d = self.current
        grid = d["kind"] == "grid"
        zeroed = self.reference is not None and self.reference[0] == d["kind"]
        dx, dy = delta = d["vector"] - (self.reference[1] if zeroed else 0)
        self.plot.data = dict(d, delta=delta, zeroed=zeroed)
        self.plot.update()
        self.zero.setEnabled(not d.get("clipped"))
        self.clear.setEnabled(self.reference is not None)
        if grid:
            title, unit = "Taper", "%"
            detail = (f"Grid error RMS {d['rms']:.2f} px · Max {d['peak']:.2f} px · "
                      f"Rotation {d['rotation']:+.2f}°\n"
                      "+X means taller on the right. +Y means wider at the bottom.")
        else:
            title, unit = "Halo", " px"
            detail = (f"Halo width {d['width']:.2f} px · Vector points toward the wider halo."
                      if not d["clipped"] else
                      "Clipped dot. Reduce exposure in Imager before judging halo shift.")
        if "z_um" in d:
            dx_px, dy_px = d["offset"]
            detail += (f"\nFocus {d['focus_mm']:.5f} mm · Sharpness {d['sharpness']:.4f} · Dot offset "
                       f"X {dx_px:+.1f}  Y {dy_px:+.1f} px")
        else:
            detail += "\nRelative alignment cue only. Keep focus and exposure fixed."
        self.detail.setText(detail)
        phase = ""
        if "z_um" in d:
            phase = "Peak ↑ · " if d["direction"] > 0 else "Peak ↓ · "
        return (phase + ("Clipped · " if d.get("clipped") else "") + ("Δ " if zeroed else "") +
                f"{title}  X {dx:+.3f}{unit}   Y {dy:+.3f}{unit}")
