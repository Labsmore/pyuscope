"""Flat-field target registration in the actual calibration page, offscreen."""
import os
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtWidgets import QApplication
from uscope.cal import flat_target
from uscope.cal.store import CalStore
from uscope.gui_plugins.calibrate.tab import CalRunWidget

app = QApplication.instance() or QApplication([])


class TestFlatTargetPanel(TestCase):

    def test_register(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CalStore(os.path.join(tmp, "calibration.j5"))
            ac = Mock()
            ac.microscope.cal_store = store
            ac.scan_runner.is_running.return_value = False
            ac.is_idle.return_value = True
            tab = SimpleNamespace(show_menu=lambda: None, running_page=None)
            page = CalRunWidget(ac, "flat_field", tab)
            panel = page.target_panel
            self.assertFalse(page.options()["flat_field"]["use_rectangle"])
            page.option_cbs["use_rectangle"].click()
            self.assertTrue(page.options()["flat_field"]["use_rectangle"])
            for key, x in [("lower_left", 1), ("upper_right", 4)]:
                ac.motion_thread.get_pos_cache.return_value = {
                    "x": x,
                    "y": x + 1,
                    "z": 99
                }
                panel.buttons[key, "Set to current"].click()
            self.assertEqual(flat_target.bounds(store), ({
                "x": 1,
                "y": 2
            }, {
                "x": 4,
                "y": 5
            }))
            panel.buttons["upper_right", "Go to XY"].click()
            ac.motion_thread.move_absolute.assert_called_once_with({
                "x": 4,
                "y": 5
            })
            panel.set_running(True)
            self.assertFalse(panel.buttons["lower_left", "Clear"].isEnabled())
            panel.set_running(False)
            panel.buttons["lower_left", "Clear"].click()
            self.assertNotIn("lower_left", flat_target.positions(store))
            self.assertFalse(panel.buttons["lower_left",
                                           "Go to XY"].isEnabled())
            page.deleteLater()
