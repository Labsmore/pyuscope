#!/usr/bin/env -S uv run
"""Argus MainWindow constructed offscreen on mock-grbl: tab set and shutdown"""

import os
import tempfile
import unittest

_TMP = tempfile.mkdtemp(prefix="pyuscope-argus-gui-")
os.environ["PYUSCOPE_DATA_DIR"] = _TMP
os.environ["PYUSCOPE_MICROSCOPE"] = "mock-grbl"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib

matplotlib.use("Agg")

from PyQt5.QtWidgets import QApplication

from uscope.gui import video_sink

video_sink.setup_qt_platform()
app = QApplication.instance() or QApplication([])

from uscope import config as uconfig
from uscope.app.argus.main import MainWindow

MAIN_TABS = [
    "Main",
    "Snapshots",
    "Measure",
    "Minimap",
    "Panorama",
    "Imager",
]
EXPERT_TABS = [
    "GRBL",
    "Calibrate",
    "Objective eval",
    "Batch",
    "Scripting",
    "CloudStitch",
]


class TestArgusGui(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        uconfig.usc = None
        cls.mw = MainWindow(microscope="mock-grbl")

    @classmethod
    def tearDownClass(cls):
        cls.mw.shutdown()

    def shown_tabs(self):
        tw = self.mw.tab_widget
        return [tw.tabText(i) for i in range(tw.count())]

    def test_tab_order(self):
        self.assertEqual(list(self.mw.ac.tabs), MAIN_TABS + EXPERT_TABS)

    def test_expert_view(self):
        self.mw.expertView.setChecked(False)
        self.mw.expertViewTriggered()
        self.assertEqual(self.shown_tabs(), MAIN_TABS)
        self.mw.expertView.setChecked(True)
        self.mw.expertViewTriggered()
        self.assertEqual(self.shown_tabs(), MAIN_TABS + EXPERT_TABS)

    def test_get_tab(self):
        for name in ("Main", "Panorama", "Calibrate", "ObjectiveEval",
                     "objectives", "optics", "calibration", "instruments"):
            self.assertIsNotNone(self.mw.get_tab(name), name)
        self.assertIsNone(self.mw.get_tab("nonexistent"))

    def test_capture_modifiers(self):
        ac = self.mw.ac
        self.assertEqual(sorted(ac.capture_modifiers),
                         ["hdr", "stabilization", "stacker"])
        self.assertIsNone(ac.capture_modifier_pconfig("hdr"))

    def test_busy_sources(self):
        ac = self.mw.ac
        self.assertTrue(ac.is_idle())
        imaging = self.mw.mainTab.imaging_widget
        imaging.taking_snapshot = True
        try:
            self.assertFalse(ac.is_idle())
        finally:
            imaging.taking_snapshot = False
        self.assertTrue(ac.is_idle())

    def test_scan_done_stitch(self):
        ac = self.mw.ac
        self.assertTrue(ac.stitcher_thread.isRunning())
        imaging = self.mw.mainTab.imaging_widget
        calls = []
        orig = ac.stitch_add
        ac.stitch_add = lambda directory, ippj: calls.append((directory, ippj))
        stitch_gb = imaging.options.stitch_gb
        was_checked = stitch_gb.isChecked()
        try:
            stitch_gb.setChecked(True)
            hconfig = {
                "dry": False,
                "out_dir": "/tmp/scan",
                "pconfig": {
                    "ipp": {
                        "fiji_stitch": True
                    }
                },
            }
            imaging.scan_done(hconfig, {"result": "ok"})
            imaging.scan_done(dict(hconfig, dry=True), {"result": "ok"})
            imaging.scan_done(hconfig, {"result": "failed"})
            stitch_gb.setChecked(False)
            imaging.scan_done(hconfig, {"result": "ok"})
        finally:
            ac.stitch_add = orig
            stitch_gb.setChecked(was_checked)
        self.assertEqual(calls, [("/tmp/scan", {"fiji_stitch": True})])

    def test_log(self):
        ac = self.mw.ac
        text = ac.log_widget.toPlainText()
        self.assertTrue(text.startswith("pyuscope starting"), text[:200])
        # Logged by ArgusCommon before any tab exists
        self.assertIn("VIDSRC: Using Gstreamer source", text)
        ac.log("test_log message")
        self.assertIn("test_log message", ac.log_widget.toPlainText())

    def test_options_pages(self):
        tabs = self.mw.argus_options_window.tabs
        names = [tabs.tabText(i) for i in range(tabs.count())]
        self.assertEqual(
            names,
            ["General", "Objectives", "Optics", "Calibration", "Instruments"])


if __name__ == "__main__":
    unittest.main()
