#!/usr/bin/env -S uv run
"""Objective eval tab (GUI plugin) constructed offscreen, no job run"""

import os
import tempfile
import unittest

_TMP = tempfile.mkdtemp(prefix="pyuscope-objective-eval-gui-")
os.environ["PYUSCOPE_DATA_DIR"] = _TMP
os.environ["PYUSCOPE_MICROSCOPE"] = "mock-grbl"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtWidgets import QApplication, QWidget

from uscope import config as uconfig
from uscope.cal import target as cal_target
from uscope.gui import plugins as gui_plugins
from uscope.microscope import Microscope

app = QApplication.instance() or QApplication([])


class FakeScanRunner:

    def is_running(self):
        return False


class FakeAC(QObject):
    objectiveChanged = pyqtSignal(dict)

    def __init__(self, microscope):
        super().__init__()
        self.microscope = microscope
        self.logs = []
        self.scan_runner = FakeScanRunner()
        self.idle = True

    def initUI(self):
        pass

    def log(self, msg):
        self.logs.append(msg)

    def is_idle(self):
        return self.idle


class Host(QWidget):

    def add_awidget(self, name, awidget):
        pass


class TestObjectiveEvalGui(unittest.TestCase):

    def setUp(self):
        uconfig.usc = None
        self.m = Microscope(name="mock-grbl",
                            log=lambda *a, **k: None,
                            hardware=False)
        self.m.cal_store._user = []
        self.m.cal_store._factory = []
        self.ac = FakeAC(self.m)
        self.host = Host()
        plugin = [
            p for p in gui_plugins.load_plugins(log=lambda s: None)
            if p.name == "ObjectiveEval"
        ][0]
        self.assertTrue(plugin.expert_only)
        self.tab = plugin.create(self.ac, parent=self.host)
        self.tab.initUI()
        self.tab.post_ui_init()

    def tearDown(self):
        self.tab.shutdown_request(phase=None)
        self.tab.deleteLater()

    def test_config_round_trip(self):
        config = self.tab.config()
        self.assertTrue(config["unprocessed"])
        self.assertEqual(config["grid_n"], 3)
        self.assertEqual(config["primary"], "div_0p01mm")
        self.assertTrue(config["autofocus"])
        self.tab.set_config({
            "unprocessed": False,
            "grid_n": 2,
            "steps": ["grid"],
            "z_range_um": 20,
            "autofocus": False
        })
        config = self.tab.config()
        self.assertFalse(config["unprocessed"])
        self.assertEqual(config["grid_n"], 2)
        self.assertEqual(config["steps"], ["grid"])
        self.assertEqual(config["z_range_um"], 20)
        self.assertFalse(config["autofocus"])
        self.assertIn("frames", self.tab.estimate_l.text())

    def test_identity_and_cache(self):
        self.tab.set_identity({
            "label": "Mitutoyo 5x",
            "na": 0.14,
            "magnification": 5,
            "notes": "Setup A\nSecond line"
        })
        ident = self.tab.identity()
        self.assertEqual(ident["label"], "Mitutoyo 5x")
        self.assertEqual(ident["na"], 0.14)
        self.tab.na_le.setText("bad")
        self.assertIsNone(self.tab.identity()["na"])
        self.tab.na_le.setText("0.14")
        cachej = {}
        self.tab.cache_save(cachej)
        self.assertEqual(cachej["objective_eval"]["objective"]["label"],
                         "Mitutoyo 5x")
        self.tab.set_identity({})
        self.tab.cache_load(cachej)
        self.assertEqual(self.tab.identity()["label"], "Mitutoyo 5x")
        self.assertEqual(self.tab.identity()["notes"], "Setup A\nSecond line")
        self.tab.clear_pos = {"x": 1.0, "y": 2.0}
        snj = {}
        self.tab.cache_sn_save(snj)
        self.tab.clear_pos = None
        self.tab.cache_sn_load(snj)
        self.assertEqual(self.tab.clear_pos, {"x": 1.0, "y": 2.0})
        self.assertIn("1.000", self.tab.clear_l.text())

    def test_z_from_na(self):
        self.tab.na_le.setText("0.14")
        self.tab._z_from_na()
        self.assertAlmostEqual(self.tab.z_step_sb.value(), 5.6, delta=0.1)
        self.assertAlmostEqual(self.tab.z_range_sb.value(), 56, delta=1)

    def test_start_refused(self):
        self.tab.label_le.setText("x")
        self.ac.idle = False
        self.tab._start()
        self.assertIsNone(self.tab.job)
        self.assertIn("busy", self.ac.logs[-1])
        self.ac.idle = True
        self.tab.label_le.setText("")
        self.tab._start()
        self.assertIsNone(self.tab.job)
        self.assertIn("label", self.tab.status_l.text())
        # No primary position saved
        self.tab.label_le.setText("x")
        self.tab._start()
        self.assertIsNone(self.tab.job)
        self.assertIn("position", self.tab.status_l.text())

    def test_flat_center(self):
        from uscope.cal import flat_target
        tab = self.tab
        store = self.m.cal_store
        tab.clear_pos = {"x": 1, "y": 3}
        tab.flat_center_cb.click()
        with self.assertRaises(ValueError):
            tab._clear_location()
        flat_target.set_corner(store, "lower_left", dict(x=4, y=8))
        flat_target.set_corner(store, "upper_right", dict(x=10, y=12))
        self.assertEqual(tab._clear_location(), {"x": 7, "y": 10})
        self.assertFalse(tab.clear_set_pb.isEnabled())
        tab.step_cbs["clear"].setChecked(False)
        self.assertFalse(tab.flat_center_cb.isChecked())
        self.assertEqual(tab._clear_location(), tab.clear_pos)
        for key in flat_target.CORNERS:
            flat_target.set_corner(store, key, None)

    def test_comprehensive(self):
        tab = self.tab
        tab._minimum_step = lambda: 1.25
        tab._objective_config = lambda: dict(na=.42, magnification=20)
        tab.suite_cb.click()
        self.assertTrue(tab.config()["comprehensive"])
        self.assertTrue(tab.raw_cb.isEnabled())
        self.assertTrue(tab.grid_extent_sb.isEnabled())
        self.assertFalse(tab.relative_z_cb.isChecked())
        tab.relative_z_cb.setChecked(True)
        tab.settle_sb.setValue(.55)
        self.assertEqual(tab.config()["tracking_settle_s"], .55)
        self.assertFalse(tab.autofocus_cb.isEnabled())
        self.assertFalse(tab.config()["autofocus"])
        self.assertFalse(tab.config()["flat_grid"])
        self.assertEqual(tab.config()["stability_timeout_s"], 30)
        self.assertTrue(tab.stability_sb.isEnabled())
        tab.stability_sb.setValue(55)
        tab.flat_grid_cb.click()
        config = tab.config()
        self.assertTrue(config["flat_grid"])
        tab._dot_preset()
        self.assertFalse(tab.config()["flat_grid"])
        tab.set_config(config)
        self.assertEqual(tab.config(),config)
        cache = {}
        tab._cache_save(cache)
        tab._cache_load(cache)
        self.assertFalse(tab.relative_z_cb.isChecked())

    def test_stationary_preset(self):
        tab = self.tab
        tab._minimum_step = lambda: 1.25
        tab._objective_config = lambda: dict(na=.42, magnification=20)
        tab.stationary_cb.click()
        cfg = tab.config()
        self.assertTrue(cfg["stationary"])
        self.assertEqual(cfg["steps"], [])
        self.assertFalse(cfg["autofocus"])
        self.assertFalse(tab.goto_pb.isEnabled())
        self.assertFalse(tab.dot_cb.isEnabled())
        tab.set_config({})
        self.assertTrue(tab.goto_pb.isEnabled())
        tab.set_config(cfg)
        self.assertEqual(tab.config(), cfg)
        tab._dot_preset()
        self.assertFalse(tab.stationary_cb.isChecked())
        self.assertTrue(tab.dot_cb.isEnabled())

    def test_dot_preset(self):
        tab = self.tab
        tab._minimum_step = lambda: 1.25
        tab._objective_config = lambda: dict(na=.42, magnification=20)
        tab._dot_preset()
        config = tab.config()
        self.assertTrue(config["dot_mode"])
        self.assertEqual(config["steps"], ["center", "grid"])
        self.assertEqual(config["primary"], "fiducial_0p07mm")
        self.assertFalse(config["autofocus"])
        self.assertEqual(config["z_step_um"], 1.25)
        tab.set_config({})
        tab.set_config(config)
        self.assertEqual(tab.config(), config)
        tab.label_le.setText("20x")
        tab.mag_le.setText("1")
        tab._start()
        self.assertIn("magnification", tab.status_l.text())
        self.assertIsNone(tab.job)

    def test_fill_from_objective(self):
        self.tab._fill_from_objective()
        self.assertEqual(self.tab.label_le.text(),
                         self.m.objective_state.config()["name"])

    def test_clear_fiducial_position(self):
        panel = self.tab.target_panel
        store = self.m.cal_store
        other = {"x": 0.0, "y": 4.0}
        cal_target.set_positions(store, "MR400", {
            "fiducial_0p15mm": dict(other, z=1.0),
            "fiducial_0p07mm": other,
        })
        panel.refresh()
        row = [point for point, _ in panel.points].index("fiducial_0p15mm")
        clear = panel.table.cellWidget(row, panel.COL_CLEAR)
        panel.set_running(True)
        self.assertFalse(clear.isEnabled())
        panel.set_running(False)
        clear.click()
        self.assertEqual(cal_target.positions(store),
                         {"fiducial_0p07mm": other})
        self.assertFalse(clear.isEnabled())
        for col in range(1, 4):
            self.assertEqual(panel.table.item(row, col).text(), "")
        panel.table.item(row, 1).setText("0")
        self.assertTrue(clear.isEnabled())
        clear.click()
        self.assertNotIn("fiducial_0p15mm", cal_target.positions(store))

    def test_target_positions_shared(self):
        cal_target.set_position(self.m.cal_store, "MR400", "div_0p01mm", {
            "x": 3.0,
            "y": 4.0
        })
        self.tab.target_panel.refresh()
        self.assertEqual(
            self.tab.target_panel.table.item(1, 1).text(), "3.0000")


if __name__ == "__main__":
    unittest.main()
