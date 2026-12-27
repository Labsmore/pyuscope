"""Fiducial preparation and live measurements in Argus."""
from statistics import median

import numpy as np
from PyQt5.QtCore import QPointF, QRectF, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import (QAbstractItemView, QBoxLayout, QCheckBox,
                             QHBoxLayout, QHeaderView,
                             QLabel, QPushButton, QScrollArea, QTableWidget,
                             QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from uscope.gui.scripting import QtScriptHost
from uscope.gui.widgets import ArgusTab
from uscope.gui_plugins.calibrate.level import LiveLevel
from uscope.gui_plugins.calibrate.reflections import ReflectionPage
from uscope.gui_plugins.calibrate.tab import CalPrepareWidget, CalRunWidget
from uscope.objective_eval import level, live
from uscope.objective_eval.tracking import FiducialTracker
from uscope.operations import IMAGER, OperationBusy
from uscope.threads import ShutdownPhase


def note(text=''):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    return label


def table(headers, rows=0):
    widget = QTableWidget(rows, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    widget.setEditTriggers(QAbstractItemView.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SingleSelection)
    widget.setMinimumHeight(158)
    return widget


def buttons(layout, actions):
    row = QHBoxLayout()
    for title, fn in actions:
        button = QPushButton(title)
        row.addWidget(button)
        button.clicked.connect(fn)
    layout.addLayout(row)


def scroll(widget):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(widget)
    return area


def measurement_page(content):
    """Leave the capture controls above the scrolling measurement content."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(6, 6, 6, 0)
    layout.addWidget(scroll(content), 1)
    return page


COLORS = {'Combined': '#15374d', 'Red': '#b33a2a',
          'Green': '#007655', 'Blue': '#2a60b5'}


class MtfGraph(QWidget):
    def __init__(self):
        super().__init__()
        self.data = None
        self.setMinimumSize(270, 192)

    def plot(self, data):
        self.data = data
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor('#f6f9fa'))
        p.setPen(QColor('#23435a'))
        if not self.data:
            p.drawText(self.rect(), Qt.AlignCenter, "Waiting for measurements")
            return
        w, h = self.width(), self.height()
        box = QRectF(43, 12, w-64, h-61)
        for value in (0, .25, .5, .75, 1):
            y = box.bottom() - value * box.height()
            p.setPen(QColor('#264354'))
            p.drawText(QPointF(5, y+4), '%g' % value)
            x = box.left() + value * box.width()
            p.drawText(QPointF(x-10, box.bottom()+18), '%g' % (value/2))
            p.setPen(QPen(QColor('#8297a4' if value == .5 else '#dbe4e7'), 1))
            p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
        p.setPen(QColor('#264354'))
        p.drawText(QRectF(0, h-24, w, 22), Qt.AlignCenter, "Cycles / pixel")
        p.setClipRect(box)
        for name, fit in reversed(list(self.data.items())):
            if not fit:
                continue
            p.setPen(QPen(QColor(COLORS[name]), 2.5 if name == 'Combined' else 1.5))
            p.drawPolyline(QPolygonF([
                QPointF(box.left() + i / 128 * box.width(),
                        box.bottom() - v * box.height())
                for i, v in enumerate(fit['response'])]))


class MtfPage(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.addWidget(note(
            "Focus a bright MR400 dot. Auto setup locks exposure once. Continuous mode "
            "follows brightness changes. MTF50 is in cy/px before software corrections."))
        self.setup = QPushButton("Auto setup")
        self.setup.setToolTip("Start capture and set exposure once until capture stops.")
        self.continuous = QCheckBox("Continuous auto exposure")
        self.continuous.setToolTip("Adjust exposure using the brightest channel of the dot.")
        self.exposure = QLabel()
        row = QHBoxLayout()
        row.addWidget(self.setup)
        row.addWidget(self.continuous)
        row.addWidget(self.exposure, 1)
        layout.addLayout(row)
        self.status = note()
        row = QHBoxLayout()
        row.addWidget(self.status, 1)
        self.reset_range = QPushButton("Reset min/max")
        self.reset_range.setToolTip("Restart the range at the next valid frame. Keep the reference.")
        row.addWidget(self.reset_range)
        layout.addLayout(row)
        self.scores = table(["Channel", "MTF50", "Min", "Max", "Ref", "Change"], 4)
        self.scores.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.scores.verticalHeader().hide()
        self.scores.setMaximumHeight(185)
        for row, (name, color) in enumerate(COLORS.items()):
            item = QTableWidgetItem(name)
            item.setForeground(QColor(color))
            self.scores.setItem(row, 0, item)
        self.scores.setMinimumWidth(472)
        self.graph = MtfGraph()
        self.metrics = QBoxLayout(QBoxLayout.TopToBottom)
        self.metrics.addWidget(self.scores)
        self.metrics.addWidget(self.graph, 1)
        layout.addLayout(self.metrics, 1)
        buttons(layout, [("Set reference", self.set_reference),
                         ("Clear reference", self.clear_reference)])
        layout.addWidget(note("Reference uses the median of up to five recent valid "
                              "frames. The graph shows normalized contrast at the current focus."))
        self.reference = {}
        self.ranges = {}
        self.history = []
        self.current = {}
        self.invalidate("Waiting for a dot")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.metrics.setDirection(QBoxLayout.LeftToRight if self.width() >= 790
                                  else QBoxLayout.TopToBottom)

    def reset(self):
        self.reference = {}
        self.ranges.clear()
        self.invalidate("Waiting for a new frame")

    def clear_range(self):
        self.ranges.clear()
        self.refresh()

    def invalidate(self, message):
        self.status.setText(message)
        self.history.clear()
        self.current = {}
        self.graph.plot(None)
        self.refresh()

    def display(self, data):
        self.current = data['fits']
        for name, fit in self.current.items():
            if fit:
                value = fit['mtf50']
                low, high = self.ranges.get(name, (value, value))
                self.ranges[name] = min(low, value), max(high, value)
        self.history = (self.history + [self.current])[-5:]
        self.status.setText("%d × %d px   •   Dot %.1f px   •   %d valid edge sectors" %
                            (*data['size'], data['dot']['diameter_px'],
                             self.current['Combined']['sectors']))
        self.graph.plot(self.current)
        self.refresh()

    def set_reference(self):
        if not self.history:
            return
        self.reference = {}
        for name in COLORS:
            values = [d[name]['mtf50'] for d in self.history if d.get(name)]
            if values:
                self.reference[name] = median(values)
        self.refresh()

    def clear_reference(self):
        self.reference = {}
        self.refresh()

    def refresh(self):
        for i, name in enumerate(COLORS):
            value = (self.current.get(name) or {}).get('mtf50')
            low, high = self.ranges.get(name, (None, None))
            ref = self.reference.get(name)
            for j, text in enumerate((
                    f"{value:.4f}" if value else "—",
                    f"{low:.4f}" if low is not None else "—",
                    f"{high:.4f}" if high is not None else "—",
                    f"{ref:.4f}" if ref else "—",
                    f"{value/ref-1:+.1%}" if value and ref else "—"), 1):
                self.scores.setItem(i, j, QTableWidgetItem(text))


class FrameWorker(QThread):
    """One passive request on the shared stream, with no recovery or retries."""
    def __init__(self, tab, page):
        super().__init__(tab)
        self.imager = tab.ac.imager
        self.page = page
        self.generation = tab.generation
        self.level = page is tab.alignment
        self.roi = page.roi if self.level else None
        self.mode = page.mode.currentText() if self.level else None
        self.meter = tab.metering
        self.settling = tab.settle > 0
        self.upp = None
        self.error = self.data = None

    def read_frame(self):
        return self.imager.get(recover_errors=False, timeout=2.)

    def run(self):
        try:
            frame = self.read_frame()
            if self.settling:
                return
            if getattr(frame, 'bayer_pattern', None):
                raise ValueError("Select RGB capture to measure a demosaiced image.")
            image = np.asarray(frame.data if frame.data is not None else frame.image)
            if self.level:
                self.data = level.measure(image, self.upp, self.roi, self.mode)
            else:
                self.data = live.mtf_frame(image, meter=self.meter)
        except Exception as e:
            self.error = str(e) or type(e).__name__


class TrackingHost(QtScriptHost):
    sample = pyqtSignal(object, object)


class FiducialTab(ArgusTab):
    storeChanged = pyqtSignal()

    def _initUI(self):
        self.worker = None
        self.exposure_op = None
        self.restore = {}
        self.metering = False
        self.settle = 0
        self.adjustments = 0
        self.generation = 0
        self.stopping = False
        self.tabs = QTabWidget()
        layout = QVBoxLayout(self)
        self.capture_bar = QWidget(self)
        bar = QHBoxLayout(self.capture_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        self.start_button = QPushButton("Start capture")
        self.stop_button = QPushButton("Stop capture")
        self.start_button.clicked.connect(self.start_capture)
        self.stop_button.clicked.connect(self.stop_requested)
        self.stream_status = note()
        bar.addWidget(self.start_button)
        bar.addWidget(self.stop_button)
        bar.addWidget(self.stream_status, 1)
        layout.addWidget(self.tabs)
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.capture_frame)
        self.frames = 0
        self.cal = self.ac.tabs.get("Calibrate")
        # Share track mode, prepare settings and the running job with Calibrate.
        self.running_page = None
        self.check = CalRunWidget(self.ac, "fiducial", self.cal or self,
                                  standalone=True)
        if self.cal:
            self.cal.pages["fiducial"] = self.check
        self.tracker = None
        self.tracking_host = TrackingHost(self)
        self.tracking_host.sample.connect(self.tracking_frame)
        self.tracking_host.progress_sig.connect(self.tracking_progress)
        self.tracking_host.done_sig.connect(self.tracking_done)
        self.tracking_host.log_sig.connect(self.ac.log)
        self.alignment = LiveLevel()
        self.alignment.mode.currentTextChanged.connect(self.mode_changed)
        self.alignment.track.toggled.connect(self.track_changed)
        self.alignment.reading_changed.connect(self.level_reading)
        self.mtf = MtfPage()
        self.mtf.setup.clicked.connect(self.auto_setup)
        self.mtf.continuous.toggled.connect(self.toggle_continuous)
        self.mtf.reset_range.clicked.connect(self.reset_mtf_range)
        self.tabs.addTab(scroll(self.check), "Fiducial check")
        self.tabs.addTab(measurement_page(self.alignment), "Alignment")
        self.tabs.addTab(measurement_page(self.mtf), "MTF")
        self.reflections = ReflectionPage(self.ac)
        self.tabs.addTab(self.reflections, "Reflections")
        self.tabs.currentChanged.connect(self.changed)
        self.changed()

    # For custom layouts which load only Fiducial.
    def xy_sleep(self):
        return CalPrepareWidget.XY_SLEEP_DEFAULT

    def set_running(self, page):
        self.running_page = page
        self.check.update_buttons()

    def set_track_mode(self, mode):
        self.check.set_track_mode(mode)

    def _post_ui_init(self):
        model = self.ac.imager_properties
        prop = model.disp2prop.get(model.get_exposure_disp_property())
        for widget in (self.mtf.setup, self.mtf.continuous):
            widget.setVisible(bool(prop and not prop.get("ro") and prop["type"] == "int"))
        self.storeChanged.connect(self.refresh)
        self.ac.microscope.cal_store.subscribe(
            lambda _store, _keys: self.storeChanged.emit())
        self.ac.objectiveChanged.connect(self.reset)
        self.ac.imageGeometryChanged.connect(self.reset)
        self.refresh()

    def toggle_continuous(self, enabled):
        self.mtf.setup.setEnabled(not enabled)
        if not self.timer.isActive() or self.tabs.currentIndex() != 2:
            return
        if enabled:
            self.auto_setup()
        else:
            self.release_exposure()
            self.settle = 2
            self.mtf.invalidate("Restoring exposure…")

    def auto_setup(self):
        if not self.timer.isActive():
            self.start_capture(setup=True)
            return
        self.begin_metering()

    def begin_metering(self):
        self.generation += 1
        model = self.ac.imager_properties
        try:
            if not self.exposure_op:
                self.exposure_op = self.ac.operations.reserve(
                    "mtf_exposure", "Live MTF controls exposure", resources={IMAGER})
                name = model.get_exposure_disp_property()
                current = model.get_exposure()
                auto = model.auto_exposure_state()
                self.restore = {name: current, **auto}
                model.set_disp_properties({**dict.fromkeys(auto, False), name: current})
            self.metering = True
            self.adjustments = 0
            self.settle = 2
            self.mtf.invalidate("Measuring dot brightness…")
            self.stream_status.setText("Auto setup…")
        except Exception as exc:
            self.stop_capture()
            self.mtf.invalidate(f"Auto setup failed: {exc}")

    def release_exposure(self):
        self.generation += 1
        self.metering = False
        self.settle = 0
        if self.exposure_op:
            try:
                if self.restore:
                    self.ac.imager_properties.set_disp_properties(self.restore)
            except Exception as exc:
                self.ac.log(f"Failed to restore camera exposure: {exc}")
            finally:
                self.restore = {}
                self.exposure_op.release()
                self.exposure_op = None

    def adjust_exposure(self, factor):
        model = self.ac.imager_properties
        try:
            prop = model.disp2prop[model.get_exposure_disp_property()]
            old = model.get_exposure()
            new = min(prop["max"], max(prop["min"], round(old * factor)))
            if new == old or self.adjustments >= 10:
                raise ValueError("Exposure limit or unstable light. Check gain and illumination.")
            model.set_exposure(new)
            self.adjustments += 1
            self.settle = 2
            self.stream_status.setText("Adjusting exposure…")
            self.mtf.invalidate("Waiting for exposure to settle…")
        except Exception as exc:
            self.stop_capture()
            self.mtf.invalidate(f"Auto setup failed: {exc}")

    def refresh(self):
        self.check.update_buttons()
        self.check.refresh_targets()
        self.check.refresh_panel()

    def reset(self, *_args):
        self.alignment.clear_zero()
        self.mtf.reset()
        self.changed()
        self.refresh()

    def changed(self, *_args):
        self.stop_capture()
        page = self.tabs.currentWidget()
        if self.tabs.currentIndex() not in (1, 2):
            self.capture_bar.hide()
        else:
            if self.capture_bar.parentWidget() is not page:
                page.layout().insertWidget(0, self.capture_bar)
            self.capture_bar.show()
        self.update_start()
        self.alignment.invalidate("Track XYZ moves the stage when started. Check clearance."
                                  if self.tracking_selected() else "Start capture for a stationary view.")
        self.mtf.invalidate("Start capture to measure MTF.")
        if self.isVisible() and self.tabs.currentIndex() == 0:
            self.refresh()

    def hideEvent(self, event):
        if hasattr(self, "timer"):
            self.stop_capture()
        super().hideEvent(event)

    def tracking_selected(self):
        return (self.tabs.currentIndex() == 1 and self.alignment.mode.currentText() == "Fiducial"
                and self.alignment.track.isChecked())

    def update_start(self):
        self.start_button.setText("Start tracking" if self.tracking_selected() else "Start capture")

    def track_changed(self, *_):
        # A stationary stream never transitions to motion until Start is clicked.
        self.stop_capture()
        self.mode_changed()

    def mode_changed(self, *_):
        self.update_start()
        if self.timer.isActive() and self.tracking_selected():
            self.stop_capture()
        self.generation += 1
        if not self.timer.isActive():
            self.stream_status.setText("Stopped")
        if self.tracking_selected():
            self.alignment.invalidate("Track XYZ moves the stage when started. Check clearance.")
        else:
            self.alignment.invalidate("Looking for target…" if self.timer.isActive()
                                      else "Focus the selected target and start capture.")

    def tracking_frame(self, tracker, data):
        if tracker is not self.tracker or not self.stop_button.isEnabled():
            return
        if data is None:
            self.alignment.invalidate("Searching both sides of focus…")
            self.stream_status.setText("Acquiring focus…")
            return
        self.frames += 1
        self.level_reading(self.alignment.display(data))

    def tracking_progress(self, fraction, text):
        if self.tracker and self.stop_button.isEnabled():
            self.alignment.phase.setText(text)

    def tracking_done(self, tracker):
        if tracker is not self.tracker:
            return
        self.tracker = None
        self.alignment.set_tracking(False)
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        if self.tabs.currentIndex() == 1:
            message = tracker.error or tracker.result_message or "Stopped"
            if message == "Aborted":
                message = "Stopped"
            self.stream_status.setText(message)
            if tracker.error:
                self.alignment.invalidate(message)

    def start_tracking(self):
        if not self.ac.is_idle() or not getattr(self.ac, "capture_sink", None):
            self.stream_status.setText("Tracking requires an idle microscope and streaming camera.")
            return
        job = FiducialTracker(self.ac, self.tracking_host,
                              self.alignment.amplitude.value(), self.alignment.travel.value()*1000)
        try:
            job.start()
        except Exception as exc:
            self.stream_status.setText(str(exc))
            return
        self.tracker = job
        self.alignment.set_tracking(True)
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.alignment.invalidate("Checking the dot before moving…")
        self.stream_status.setText("Starting XYZ tracking…")

    def reset_mtf_range(self):
        # Discard any exposure that was already underway at the reset.
        self.generation += 1
        self.mtf.clear_range()

    def start_capture(self, *, setup=False):
        if self.tracker or self.stopping or self.timer.isActive() or not self.isVisible():
            return
        if self.tabs.currentIndex() not in (1, 2):
            return
        self.generation += 1
        self.frames = 0
        if self.tracking_selected():
            self.start_tracking()
            return
        if self.tabs.currentIndex() == 1:
            self.ac.log("Alignment: stationary capture, XYZ motion off")
        if self.tabs.currentIndex() == 2:
            self.mtf.clear_range()
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.timer.start()
        self.stream_status.setText("Capturing…")
        self.capture_message("Waiting for first frame…")
        if self.tabs.currentIndex() == 2 and (setup or self.mtf.continuous.isChecked()):
            self.begin_metering()
        self.capture_frame()

    def stop_requested(self):
        if self.tracker:
            self.tracker.finish.set()
            self.stop_button.setEnabled(False)
            self.stream_status.setText("Finishing sweep…")
        else:
            self.stop_capture()

    def stop_capture(self):
        if self.tracker:
            self.tracker.shutdown()
            self.stop_button.setEnabled(False)
            self.stream_status.setText("Stopping tracking…")
            return
        self.timer.stop()
        self.release_exposure()
        self.mtf.exposure.clear()
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        if self.tabs.currentIndex() == 1 and self.alignment.current:
            self.level_reading(self.alignment.refresh())
        else:
            self.stream_status.setText(f"Stopped · {self.frames} frames")

    def live_page(self):
        if self.stopping or not self.timer.isActive() or not self.isVisible():
            return None
        if self.tabs.currentIndex() == 2:
            return self.mtf
        if self.tabs.currentIndex() == 1:
            return self.alignment

    def level_reading(self, reading):
        state = "Live" if self.timer.isActive() or self.tracker else "Stopped"
        if self.tracker:
            self.stream_status.setText(f"#{self.frames} · {reading}")
        else:
            self.stream_status.setText(f"{state} · {self.frames} frames · {reading}")

    def capture_message(self, message):
        page = self.live_page()
        if page:
            page.invalidate(message)

    def capture_frame(self):
        page = self.live_page()
        if page is None or self.worker:
            return
        if not getattr(self.ac, "capture_sink", None):
            self.capture_message("Live measurements require a streaming GStreamer camera.")
            self.stop_capture()
            return
        try:
            self.ac.operations.check(resources={IMAGER}, parent=self.exposure_op)
            if self.ac.busy_message():
                raise OperationBusy()
        except OperationBusy:
            self.stream_status.setText("Paused · microscope busy")
            return
        worker = FrameWorker(self, page)
        if worker.level:
            cfg = self.ac.objective_config() or {}
            if cfg.get("um_per_pixel"):
                worker.upp = cfg["um_per_pixel"] * self.ac.usc.imager.scalar()
        if page is self.mtf:
            model = self.ac.imager_properties
            exposure = model.get_exposure_disp_property()
            vals = model.get_disp_properties_ts()
            if exposure in vals:
                unit = model.disp2prop[exposure].get('units')
                mode = "Auto" if any(vals.get(k) for k in
                                     model.auto_exposure_disp_properties()) else "Manual"
                if self.exposure_op:
                    mode = "Dot metering" if self.metering else "Locked"
                suffix = " µs" if unit == "us" else ""
                self.mtf.exposure.setText(f"{mode} • {vals[exposure]}{suffix}")
        self.worker = worker
        worker.finished.connect(self.finished)
        worker.start()

    def finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        if worker.generation != self.generation or worker.page is not self.live_page():
            return
        if worker.error:
            self.stream_status.setText(f"Retrying · {self.frames} valid frames")
            self.capture_message(worker.error)
            return
        if worker.settling:
            self.settle -= 1
            return
        if worker.meter:
            if "factor" in worker.data:
                self.adjust_exposure(worker.data["factor"])
                return
            self.adjustments = 0
            self.metering = self.mtf.continuous.isChecked()
        self.frames += 1
        if worker.level:
            reading = self.alignment.display(worker.data)
        else:
            self.mtf.display(worker.data)
            reading = "MTF50 %.4f cy/px" % worker.data["fits"]["Combined"]["mtf50"]
        state = "Stationary" if worker.level else "Live"
        self.stream_status.setText(f"{state} · {self.frames} frames · {reading}")

    def _shutdown_request(self, phase):
        if phase == ShutdownPhase.INITIAL:
            self.stopping = True
            self.reflections.cancel()
            self.stop_capture()
            if self.running_page:
                self.running_page.plugin.shutdown()
            if self.worker:
                self.worker.wait()

    def _shutdown_join(self):
        if self.reflections.job:
            self.reflections.job.join(timeout=5.)
        if self.tracker:
            self.tracker.join(timeout=5.)
