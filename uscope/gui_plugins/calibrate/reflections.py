"""Argus controls for a bounded reflection survey."""
from pathlib import Path

from PyQt5.QtCore import QUrl, Qt
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (QCheckBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                             QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                             QPushButton, QScrollArea, QVBoxLayout, QWidget)

from uscope.gui.scripting import QtScriptHost
from uscope.objective_eval.reflections import (MAX_Z, MIN_Z, PLANES,
                                               ReflectionJob)


class ReflectionPage(QWidget):
    def __init__(self, ac):
        super().__init__()
        self.ac = ac
        self.job = None
        self.path = None
        self.host = QtScriptHost(self)
        self.host.progress_sig.connect(self.progress)
        self.host.done_sig.connect(self.done)
        self.host.log_sig.connect(ac.log)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.start = QPushButton("Start capture")
        self.start.clicked.connect(self.begin)
        self.stop = QPushButton("Stop capture")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.cancel)
        self.open = QPushButton("Open folder")
        self.open.setEnabled(False)
        self.open.clicked.connect(self.open_folder)
        for button in (self.start, self.stop, self.open):
            row.addWidget(button)
        layout.addLayout(row)
        self.status = QLabel("Ready")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        self.options = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.options)
        layout.addWidget(scroll, 1)
        form = QFormLayout(self.options)
        form.setContentsMargins(6, 6, 6, 6)
        intro = QLabel("Focus the MR400 dot or reflective patch. Disable auto "
                       "exposure. Full-sensor capture includes a reference before "
                       "and after the sweep. Stop leaves Z in place.\n"
                       "Z offsets from focus • VMU / OBJ-035 examples")
        intro.setWordWrap(True)
        form.addRow(intro)
        self.planes = []
        for delta, name in PLANES:
            check = QCheckBox(name)
            check.setChecked(True)
            value = QDoubleSpinBox()
            value.setDecimals(3)
            value.setRange(MIN_Z, MAX_Z)
            value.setSuffix(" mm")
            value.setSingleStep(.025)
            value.setValue(delta)
            check.toggled.connect(value.setEnabled)
            form.addRow(check, value)
            self.planes.append((check, value))
        reset = QPushButton("Restore VMU offsets")
        reset.clicked.connect(self.reset)
        form.addRow(reset)
        self.label = QLineEdit()
        self.label.setPlaceholderText("e.g. OBJ-035")
        self.notes = QLineEdit()
        self.notes.setPlaceholderText("Iris, target, illumination…")
        form.addRow("Run label", self.label)
        form.addRow("Notes", self.notes)
        data = Path(ac.microscope.bc.get_data_dir()).resolve()
        self.root = QLineEdit(str(data / "reflections"))
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.browse)
        output = QHBoxLayout()
        output.addWidget(self.root, 1)
        output.addWidget(browse)
        form.addRow("Output folder", output)

    def reset(self):
        for (check, value), (delta, _) in zip(self.planes, PLANES):
            check.setChecked(True)
            value.setValue(delta)

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "Reflection output folder",
                                                self.root.text())
        if path:
            self.root.setText(path)

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path)))

    def begin(self):
        if self.job:
            return
        try:
            if not self.ac.is_idle() or self.ac.scan_runner.is_running():
                raise ValueError("Wait for the microscope to be idle.")
            root = self.root.text().strip()
            if not root:
                raise ValueError("Choose an output folder.")
            values = [v.value() for c, v in self.planes if c.isChecked()]
            job = ReflectionJob(self.ac, self.host, Path(root).expanduser().resolve(),
                                values, self.label.text(), self.notes.text())
            travel = [0] + job.values
            reply = QMessageBox.warning(
                self, "Confirm Z clearance",
                f"Move Z from {min(travel):+.3f} to {max(travel):+.3f} mm "
                "relative to the current position and return?\n\n"
                "Check objective and slide clearance throughout this range. "
                "Stage limits cannot detect a collision. Stop or failure "
                "leaves Z in place.",
                QMessageBox.Ok | QMessageBox.Cancel, QMessageBox.Cancel)
            if reply != QMessageBox.Ok:
                return
            job.start()
        except Exception as e:
            self.status.setText(str(e))
            return
        self.job = job
        self.status.setText("Checking stage and camera…")
        self.options.setEnabled(False)
        self.start.setEnabled(False)
        self.stop.setEnabled(True)
        self.open.setEnabled(False)

    def progress(self, fraction, text):
        if self.job and self.stop.isEnabled():
            self.status.setText(text)

    def cancel(self):
        if self.job:
            self.job.shutdown()
            self.stop.setEnabled(False)
            self.status.setText("Stopping after the current operation…")

    def done(self, job):
        self.job = None
        self.path = job.path
        self.options.setEnabled(True)
        self.start.setEnabled(True)
        self.stop.setEnabled(False)
        self.open.setEnabled(bool(self.path and self.path.is_dir()))
        message = ("Complete. Check focus before measuring." if job.succeeded()
                   else job.error or job.result_message or "Stopped")
        if not job.returned:
            message += " Check Z before continuing."
        self.status.setText(message + (f"\n{self.path}" if self.path else ""))

    def hideEvent(self, event):
        self.cancel()
        super().hideEvent(event)
