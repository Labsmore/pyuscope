"""RGB and IR lighting, without opening a USB device."""

import json
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtGui import QColor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QColorDialog

from uscope.gui_plugins.ring_light.tab import (
    ALL, ARC, CUSTOM, OFF, RingLightTab,
)

app = QApplication.instance() or QApplication([])


class TestRingLight(unittest.TestCase):

    def setUp(self):
        self.tab = self.make_tab()
        self.ring = self.tab.ring

    def make_tab(self):
        tab = RingLightTab(ac=Mock(snapshot_widget=None))
        tab._initUI()
        tab.ring = Mock(NLEDS=24)
        tab.ring.status.return_value = {}
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.update_timer.stop)
        return tab

    def test_full_white_and_immediate_off(self):
        t = self.tab
        t.sliders[0].setValue(10)
        t.bright_sb.setValue(12)
        t.full_pb.click()
        self.assertEqual(t.mode(), ALL)
        self.assertEqual(t.sliders[3].value(), 255)
        self.assertTrue(t.update_timer.isActive())
        t.update_timer.timeout.emit()
        self.ring.set_pixels.assert_called_once_with([(255, 255, 255)] * 24)
        self.ring.enable.assert_called_once()
        t.sliders[1].setValue(72)
        t.mode_pbs[OFF].click()
        self.assertFalse(t.update_timer.isActive())
        self.assertFalse(t._lit())
        self.ring.off.assert_called()

    def test_quadrants_and_leds(self):
        t = self.tab
        t.quadrants[0].click()
        t.quadrants[3].click()
        self.assertEqual(t._lit(), set(range(1, 7)) | set(range(19, 25)))
        t.leds[24].click()
        self.assertFalse(t.quadrants[3].isChecked())
        t.quadrants[0].click()
        self.assertEqual(t._lit(), set(range(19, 24)))
        t.set_mode(ARC)
        self.assertEqual(t._lit(), {24, 1, 2})
        t.leds[1].click()
        self.assertEqual(t._lit(), {24, 2})

    def test_rgb_and_cache(self):
        t = self.tab
        t.leds[2].click()
        with patch.object(QColorDialog, "getColor", return_value=QColor(8, 9, 10)):
            t._pick_color(1)
        for w, v in zip(t.sliders, [40, 80, 128, 55]):
            w.setValue(v)
        t._apply_pattern()
        self.ring.set_brightness.assert_called_with(55)
        pixels = [(8, 9, 10), (40, 80, 128)] + [(0, 0, 0)] * 22
        self.ring.set_pixels.assert_called_with(pixels)
        cache = {}
        t._cache_save(cache)
        t._shutdown_join()
        self.ring.off.assert_called_once()
        self.ring.close.assert_called_once()
        other = self.make_tab()
        other._cache_load(json.loads(json.dumps(cache)))
        self.assertEqual(other.mode(), CUSTOM)
        QTest.qWait(80)
        other.ring.set_brightness.assert_called_once_with(55)
        other.ring.set_pixels.assert_called_once_with(pixels)
        other.ring.enable.assert_called_once()
        self.assertEqual(other._pixels(), pixels)
        other._clear_colors()
        self.assertEqual(other._pixels()[0], (40, 80, 128))

    def test_restore_all_and_arc(self):
        t = self.tab
        t.width_sb.setValue(5)
        t.pos_slider.setValue(24)
        t.bright_sb.setValue(31)
        for mode in (ALL, ARC):
            with self.subTest(mode=mode):
                t.set_mode(mode)
                cache = {}
                t._cache_save(cache)
                other = self.make_tab()
                other._cache_load(cache)
                self.assertEqual(other.mode(), mode)
                QTest.qWait(80)
                other.ring.set_brightness.assert_called_once_with(31)
                other.ring.set_pixels.assert_called_once_with(t._pixels())
                other.ring.enable.assert_called_once()

    def test_off_and_legacy_cache_stay_dark(self):
        self.tab.quadrants[2].click()
        self.tab.set_mode(OFF)
        cache = {}
        self.tab._cache_save(cache)
        for mode in (OFF, None, "unknown"):
            if mode is None:
                del cache["ring_light"]["mode"]
            else:
                cache["ring_light"]["mode"] = mode
            other = self.make_tab()
            other._cache_load(cache)
            self.assertEqual(other.mode(), OFF)
            self.assertEqual(other.selected, set(range(13, 19)))
            self.assertFalse(other.update_timer.isActive())
            other.ring.enable.assert_not_called()

    def test_capture_restores_custom(self):
        t = self.tab
        t._cache_load({"ring_light": {"color": "blue"}})
        t.leds[24].click()
        t._set_running(True)
        self.assertFalse(t.sliders[1].isEnabled())
        self.assertFalse(t.update_timer.isActive())
        t.job = Mock()
        t.job.succeeded.return_value = True
        t._done()
        self.assertTrue(t.leds[1].isEnabled())
        self.ring.set_pixels.assert_called_with([(0, 0, 0)] * 23 + [(0, 0, 255)])

    def run_balance(self, camera):
        from uscope.gui_plugins.ring_light.tab import RingBalanceJob
        t = self.tab
        t.ac.imager_properties.auto_color_enabled.return_value = False
        t.ac.usc.imager.white_balance_gains.return_value = None
        with patch.object(RingBalanceJob, "start"):
            t.wb_pb.click()
        job = t.job
        job.sleep = Mock()
        job.image = Mock(side_effect=camera)
        job.imager_get_auto_exposure = Mock(return_value=True)
        job.imager_get_exposure = Mock(return_value=123)
        job.imager_set_auto_exposure = Mock()
        job.imager_set_exposure = Mock()
        job.run()
        job.imager_set_auto_exposure.assert_not_called()
        job.imager_set_exposure.assert_not_called()
        self.assertTrue(t.lighting.isEnabled())
        return job

    def test_balance_ring(self):
        from PIL import Image
        t = self.tab
        t.quadrants[0].click()
        t.bright_sb.setValue(170)

        def camera(mode):
            self.assertEqual(mode, "raw")
            r, g, b = self.ring.set_pixels.call_args.args[0][0]
            return Image.new("RGB", (64, 48), (round(r * .1), round(g * .4), round(b * .9)))

        job = self.run_balance(camera)
        self.assertTrue(job.succeeded(), t.wb_l.text())
        r, g, b = t._rgb()
        self.assertEqual(r, 255)
        self.assertAlmostEqual(g * .4, r * .1, delta=1.5)
        self.assertAlmostEqual(b * .9, r * .1, delta=1.5)
        self.assertEqual(t.bright_sb.value(), 170)
        self.assertEqual(t._lit(), set(range(1, 7)))
        self.ring.set_pixels.assert_called_with(t._pixels())

    def test_balance_dark_die(self):
        # The HY-800B crushes red in the presence of strong blue. Only the
        # outer metal pads provide enough signal at short exposure.
        from PIL import Image
        t = self.tab
        t.set_mode(ALL)

        def camera(mode):
            r, g, b = self.ring.set_pixels.call_args.args[0][0]
            color = (max(0, round(.16*r - .14*b)), round(.18*g), round(.65*b))
            frame = Image.new("RGB", (96, 96), (2, 4, 8))
            frame.paste(color, (0, 0, 96, 20))
            return frame

        job = self.run_balance(camera)
        self.assertTrue(job.succeeded(), t.wb_l.text())
        r, g, b = t._rgb()
        self.assertLess(b, g)
        self.assertLess(g, r)
        self.assertGreater(job.image.call_count, 2)

    def test_balance_dark_frame(self):
        from PIL import Image
        t = self.tab
        t.set_mode(ALL)
        job = self.run_balance(lambda mode: Image.new("RGB", (64, 48), (3, 5, 9)))
        self.assertFalse(job.succeeded())
        self.assertIn("too dark", t.wb_l.text())

    def test_balance_clipped_and_abort(self):
        from PIL import Image
        t = self.tab
        t.set_mode(ARC)
        t._set_rgb((190, 70, 40))
        original = t._pixels()
        job = self.run_balance(lambda mode: Image.new("RGB", (64, 48), "white"))
        self.assertFalse(job.succeeded())
        self.assertIn("clipped", t.wb_l.text())
        self.ring.set_pixels.assert_called_with(original)

        def cancel(mode):
            t.job.shutdown()
            return Image.new("RGB", (64, 48), "gray")

        self.assertFalse(self.run_balance(cancel).succeeded())
        self.ring.set_pixels.assert_called_with(original)

    def test_tagged_rotation(self):
        import tempfile
        from pathlib import Path
        from PIL import Image
        from uscope.gui_plugins.ring_light.tab import RotationJob
        t = self.tab
        t.job_name_le.setText("wafer 7")
        t.snapshot_suffix_cb.setCurrentIndex(1)
        t.steps_cb.setCurrentIndex(t.steps_cb.findData(4))
        t.analyze_cb.setChecked(False)
        t._cache_load({"ring_light": {"anim_width": 960}})
        with tempfile.TemporaryDirectory() as folder:
            t.ac.usc.app.return_value.snapshot_dir.return_value = folder
            with patch.object(RotationJob, "start"):
                t._start()
            job = t.job
            job.imager_get_auto_exposure = Mock(return_value=False)
            job.sleep = Mock()
            job.image = Mock(return_value=Image.new("RGB", (1280, 720), "gray"))
            job.run()
            self.assertTrue(job.succeeded(), job.result_message)
            out = Path(job.out_dir)
            self.assertTrue(out.name.endswith("_ring_rotate_wafer 7"))
            for path in (out / "frame_00.tif", out / "annotated/00.jpg",
                         out / (out.name + ".gif")):
                with Image.open(path) as frame:
                    self.assertEqual(frame.size, (1280, 720))
            import shutil
            from importlib.util import find_spec
            if shutil.which("ffmpeg") or find_spec("imageio_ffmpeg"):
                self.assertIn(str(out / (out.name + ".mp4")), job.files)
            for fn in job.files:
                if fn.endswith(".mp4"):
                    import cv2
                    stream = cv2.VideoCapture(fn)
                    try:
                        self.assertEqual(stream.read()[1].shape[:2], (720, 1280))
                    finally:
                        stream.release()

    def test_click_ring_and_preview(self):
        from PyQt5.QtCore import Qt
        t = self.tab
        t.resize(920, 740)
        t.show()
        self.addCleanup(t.close)
        app.processEvents()
        self.assertEqual([t.tabs.tabText(i) for i in range(t.tabs.count())],
                         ["Lighting", "Rotation capture"])
        self.assertFalse(t.start_pb.isVisible())
        center = t.diagram.center
        for n, (x, y) in {1: (0, -1), 7: (-1, 0), 13: (0, 1), 19: (1, 0)}.items():
            pos = t.leds[n].geometry().center()
            self.assertAlmostEqual(pos.x(), center.x() + x*t.diagram.radius, delta=1)
            self.assertAlmostEqual(pos.y(), center.y() + y*t.diagram.radius, delta=1)
        QTest.mouseClick(t.leds[7], Qt.LeftButton)
        self.assertEqual(t._lit(), {7})
        self.assertEqual(t.diagram.count, 1)
        self.assertTrue(t.leds[7].on)
        t._set_rgb((220, 20, 10))
        t.bright_sb.setValue(128)
        self.assertEqual(t.leds[7].color.getRgb()[:3], (110, 10, 5))
        t.bright_sb.setValue(0)
        self.assertEqual(t.diagram.count, 0)
        self.assertTrue(t.leds[7].isChecked())
        t.bright_sb.setValue(255)
        t.tabs.setCurrentIndex(1)
        app.processEvents()
        self.assertTrue(t.start_pb.isVisible())
        self.assertFalse(t.diagram.isVisible())
        t.rotation_start.setValue(24)
        self.assertEqual(t.pos_slider.value(), 24)
        self.assertEqual({n for n, led in t.rotation_diagram.leds.items() if led.on},
                         {23, 24, 1})
        self.assertEqual(t._lit(), {7})

    def test_drag_alignment(self):
        from PyQt5.QtCore import Qt, QPoint
        from uscope.gui_plugins.ring_light.tab import led_angle_image
        t = self.tab
        t.resize(920, 740)
        t.show()
        self.addCleanup(t.close)
        t.quadrants[0].click()
        t.update_timer.stop()
        app.processEvents()
        original = t._pixels()
        self.ring.reset_mock()
        for index, target, degrees in [(0, QPoint(175, 0), 0),
                                       (1, QPoint(0, 175), 270)]:
            t.tabs.setCurrentIndex(index)
            app.processEvents()
            ring = (t.diagram, t.rotation_diagram)[index]
            start = ring.transform.map(ring.usb.center()).toPoint()
            end = ring.center.toPoint() + target
            QTest.mousePress(ring, Qt.LeftButton, pos=start)
            QTest.mouseMove(ring, end)
            QTest.mouseRelease(ring, Qt.LeftButton, pos=end)
            self.assertEqual(t.led1_sb.value(), degrees)
            self.assertEqual(t.diagram.angle, degrees)
            self.assertEqual(t.rotation_diagram.angle, degrees)
            self.assertEqual(t._pixels(), original)
            self.assertFalse(t.update_timer.isActive())
        self.ring.set_pixels.assert_not_called()
        self.assertEqual(led_angle_image(7, 24, t.settings()["led1_deg"]), 0)
        cache = {}
        t._cache_save(cache)
        self.assertNotIn("clockwise", cache["ring_light"])
        cache["ring_light"]["clockwise"] = True  # obsolete setting
        other = self.make_tab()
        other._cache_load(cache)
        self.assertEqual(other.diagram.angle, 270)
        self.assertEqual(other.rotation_diagram.angle, 270)
        self.assertGreater(other.leds[7].x(), other.leds[1].x())

    def test_auto_rotate_quarters(self):
        t = self.tab
        ring = t.diagram
        q0 = t.quadrants[0]
        fixed = q0.pos()
        t.auto_quarters_cb.setChecked(True)
        t.led1_sb.setValue(0)
        self.assertEqual(q0.pos(), fixed)
        q0.click()
        self.assertEqual(t._lit(), set(range(7, 13)))
        t.update_timer.stop()
        t.auto_quarters_cb.setChecked(False)
        self.assertNotEqual(q0.pos(), fixed)
        self.assertTrue(t.quadrants[1].isChecked())
        self.assertFalse(q0.isChecked())
        q0.click()
        self.assertEqual(t._lit(), set(range(1, 13)))
        t.update_timer.stop()
        t.auto_quarters_cb.setChecked(True)
        t.led1_sb.setValue(106)
        self.assertEqual(ring.quarter(0), (24, 1, 2, 3, 4, 5))
        self.assertEqual(q0.pos(), fixed)
        self.assertFalse(q0.isChecked())
        self.assertEqual(t._lit(), set(range(1, 13)))
        self.assertFalse(t.update_timer.isActive())
        cache = {}
        t._cache_save(cache)
        other = self.make_tab()
        other._cache_load(cache)
        self.assertTrue(other.auto_quarters_cb.isChecked())
        self.assertEqual(other.diagram.quarter(0), ring.quarter(0))
        self.assertEqual(other.rotation_diagram.quarter(0), ring.quarter(0))

    def test_quarter_alignment(self):
        t = self.tab
        ring = t.diagram
        t.led1_sb.setValue(0)
        self.assertEqual(ring.quarter(0), (1, 2, 3, 4, 5, 6))
        t.quarter_alignment_cb.setCurrentText("45°")
        self.assertEqual(ring.quarter(0), (22, 23, 24, 1, 2, 3))
        t.quadrants[0].click()
        self.assertEqual(t._lit(), set(ring.quarter(0)))
        t.update_timer.stop()
        t.auto_quarters_cb.setChecked(True)
        self.assertEqual(ring.quarter(0), (4, 5, 6, 7, 8, 9))
        self.assertTrue(t.quadrants[3].isChecked())
        self.assertEqual(sorted(n for q in range(4) for n in ring.quarter(q)),
                         list(range(1, 25)))
        cache = {}
        t._cache_save(cache)
        other = self.make_tab()
        other._cache_load(cache)
        self.assertEqual(other.quarter_alignment_cb.currentData(), 45)
        self.assertEqual(other.rotation_diagram.quarter(0), ring.quarter(0))
        t.quarter_alignment_cb.setCurrentText("0°")
        self.assertEqual(ring.quarter(0), (7, 8, 9, 10, 11, 12))
        self.assertEqual(t._lit(), {22, 23, 24, 1, 2, 3})
        self.assertFalse(t.update_timer.isActive())
        self.assertEqual(t.led1_sb.value(), 0)

    def test_only_and_toggle_quarters(self):
        t = self.tab
        t.set_mode(ALL)
        t.quarter_alignment_cb.setCurrentText("45°")
        t.auto_quarters_cb.setChecked(True)
        t.led1_sb.setValue(0)
        only = t.diagram.only_buttons
        only[0].click()
        first = set(range(4, 10))
        self.assertEqual(t._lit(), first)
        only[0].click()
        self.assertEqual(t._lit(), first)
        t.quadrants[1].click()
        self.assertEqual(t._lit(), first | set(range(10, 16)))
        t.quadrants[0].click()
        self.assertEqual(t._lit(), set(range(10, 16)))
        only[3].click()
        self.assertEqual(t._lit(), {22, 23, 24, 1, 2, 3})
        self.assertEqual([b.isChecked() for b in t.quadrants],
                         [False, False, False, True])
        self.assertTrue(all(b.isHidden() for b in t.rotation_diagram.only_buttons))


class TestIRRingLight(unittest.TestCase):
    def make_tab(self):
        from uscope.gui_plugins.ring_light.tab import IRRingLightTab
        tab = IRRingLightTab(ac=Mock(snapshot_widget=None))
        tab._initUI()
        tab.ring = Mock(NLEDS=24, status=Mock(return_value={}))
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.update_timer.stop)
        return tab

    def test_discovery(self):
        from uscope.gui_plugins.ring_light import ilr_present, vlr_present
        import sys
        driver = Mock()
        driver.ILR.PRODUCT = "ILR-USB"
        driver.VLR.PRODUCT = "VLR-USB"
        with patch.dict(sys.modules, lmled=driver):
            for devices in ([], ["ILR-USB"], ["VLR-USB"], ["ILR-USB", "VLR-USB"]):
                driver.find_ports.side_effect = lambda product: product in devices
                self.assertEqual(ilr_present(), "ILR-USB" in devices)
                self.assertEqual(vlr_present(), "VLR-USB" in devices)
        with patch.dict(sys.modules, lmled=None):
            self.assertFalse(ilr_present())
            self.assertFalse(vlr_present())

    def test_ir_panorama(self):
        t = self.make_tab()
        pc = {"points-xy3p": {}}
        t._update_pconfig(pc)
        self.assertNotIn("ir_die", pc)
        t.die_scan.setChecked(True)
        t.focus_radius.setValue(30)
        t._update_pconfig(pc)
        self.assertEqual(pc["ir_die"]["focus_radius_um"], 30)
        self.assertFalse(pc["ir_die"]["die_current"])
        t._scan_running(True)
        self.assertFalse(t.isEnabled())
        with t.lock:
            t._apply_pattern()
            t._connect()
        t.ring.off.assert_not_called()
        t._scan_running(False)
        self.assertTrue(t.isEnabled())

    def test_scale_and_patterns(self):
        t = self.make_tab()
        self.assertEqual(len(t.sliders), 1)
        self.assertFalse(hasattr(t, "wb_pb"))
        self.assertFalse(hasattr(t, "color_cb"))
        t.sliders[0].setValue(73)
        t.set_mode(ALL)
        t.update_timer.timeout.emit()
        t.ring.set_pwms.assert_called_with([73] * 24)
        t.set_mode(ARC)
        t.update_timer.timeout.emit()
        t.ring.set_pwms.assert_called_with([73, 73] + [0] * 21 + [73])
        self.assertEqual(t.rotation_diagram.count, 3)
        self.assertIn("IR PWM 73", t.leds[24].toolTip())
        t.diagram.only_buttons[1].click()
        t.leds[8].click()
        t.update_timer.timeout.emit()
        t.ring.set_pwms.assert_called_with([0] * 6 + [73, 0] + [73] * 4 + [0] * 12)
        t.bright_sb.setValue(0)
        t.update_timer.timeout.emit()
        self.assertEqual(t.diagram.count, 0)
        t.ring.off.assert_called_once()
        t._start()
        self.assertIsNone(t.job)
        t.set_mode(OFF)
        self.assertFalse(t.update_timer.isActive())
        t.ring.set_pixels.assert_not_called()
        t.ring.set_brightness.assert_not_called()

    def test_independent_cache_starts_off(self):
        t = self.make_tab()
        t.leds[9].click()
        t.bright_sb.setValue(42)
        t.led1_sb.setValue(120)
        cache = {"ring_light": {"mode": ALL, "brightness": 90}}
        t._cache_save(cache)
        self.assertEqual(cache["ring_light"], {"mode": ALL, "brightness": 90})
        self.assertFalse({"rgb", "color", "overrides"} & cache["ir_ring_light"].keys())
        other = self.make_tab()
        other._cache_load(json.loads(json.dumps(cache)))
        self.assertEqual(other.mode(), OFF)
        self.assertEqual(other.led1_sb.value(), 120)
        other.ring.enable.assert_not_called()
        other.set_mode(CUSTOM)
        other.update_timer.timeout.emit()
        other.ring.set_pwms.assert_called_with([0] * 8 + [42] + [0] * 15)

    def test_rotation(self):
        import tempfile
        from pathlib import Path
        from PIL import Image
        from uscope.gui_plugins.ring_light.tab import RotationJob
        t = self.make_tab()
        t.bright_sb.setValue(67)
        t.leds[9].click()
        t.steps_cb.setCurrentIndex(t.steps_cb.findData(4))
        t.width_sb.setValue(1)
        t.mp4_cb.setChecked(False)
        with tempfile.TemporaryDirectory() as folder:
            t.ac.usc.app.return_value.snapshot_dir.return_value = folder
            with patch.object(RotationJob, "start"):
                t._start()
            job = t.job
            job.imager_get_auto_exposure = Mock(return_value=False)
            job.sleep = Mock()
            job.image = Mock(return_value=Image.new("L", (320, 240), 64))
            job.run()
            self.assertTrue(job.succeeded(), job.result_message)
            out = Path(job.out_dir)
            self.assertIn("_ir_ring_rotate", out.name)
            self.assertTrue((out / "analysis" / "mean.jpg").is_file())
            self.assertEqual(len(list(out.glob("frame_*.jpg"))), 4)
            self.assertEqual([c.args[0] for c in t.ring.set_pwms.call_args_list],
                             [[0] * i + [67] + [0] * (23 - i)
                              for i in (0, 6, 12, 18, 8)])
            self.assertTrue(t.start_pb.isEnabled())
            self.assertEqual(t.diagram.count, 1)

    def test_die_snapshot(self):
        import tempfile
        from pathlib import Path
        from PIL import Image
        from uscope.gui_plugins.ring_light.tab import DieSnapshotJob
        t = self.make_tab()
        t.die_current.setChecked(True)
        t.die_axis.setValue(3)
        t.die_frames.setValue(2)
        t.bright_sb.setValue(80)
        t.ring.iref.return_value = 9
        t.ring.status.return_value = {"fault": "none", "en": True}
        t.ring.pwms.side_effect = lambda: t.ring.set_pwms.call_args.args[0]
        with tempfile.TemporaryDirectory() as folder:
            t.ac.usc.app.return_value.snapshot_dir.return_value = folder
            with patch.object(DieSnapshotJob, "start"):
                t.die_start.click()
            job = t.job
            self.assertFalse(t.start_pb.isEnabled())
            t.ac.imager_properties.auto_exposure_enabled.return_value = False
            job.imager_get_disp_properties = Mock(return_value={})
            from uscope.imager.image_sequence import CapturedImage
            job.image_captured = Mock(side_effect=[
                CapturedImage(Image.new("RGB", (128, 96), (x, 0, x)))
                for x in (10, 30, 60, 100)])
            job.run()
            self.assertTrue(job.succeeded(), job.result_message)
            out = Path(job.out_dir)
            self.assertEqual(len(list(out.glob("*.png"))), 8)
            for name in ("texture.jpg", "texture-small.jpg"):
                with Image.open(out / name) as thumb:
                    self.assertEqual(thumb.size, (8, 6))
                    self.assertEqual(thumb.mode, "L")
            for i in (1, 2):
                with Image.open(out / f"axis_{i}.png") as image:
                    self.assertEqual(image.mode, "L")
                    self.assertEqual(image.size, (64, 48))
            self.assertEqual(json.loads((out / "capture.json").read_text())["pairs"],
                             [[3, 15], [9, 21]])
            with Image.open(out / "reference.png") as image:
                self.assertEqual(image.size, (64, 48))
                self.assertEqual(image.getextrema(), (50, 50))
            with Image.open(out / "pair_2.png") as image:
                self.assertEqual(image.getpixel((0, 0)), 80 * 257)
            self.assertEqual(job.image_captured.call_count, 4)
            self.assertEqual([c.args[0] for c in t.ring.set_pwms.call_args_list],
                             [[80 if k in p else 0 for k in range(1, 25)]
                              for p in ((3, 15), (9, 21))])
            t.ring.set_current_ma.assert_called_once_with(24)
            t.ring.set_iref.assert_called_once_with(9)
            self.assertTrue(t.die_start.isEnabled())

    def test_die_abort_restores_current(self):
        import tempfile
        from uscope.scripting import TestAborted
        from uscope.gui_plugins.ring_light.tab import DieSnapshotJob
        t = self.make_tab()
        t.ring.iref.return_value = 0
        t.die_current.setChecked(True)
        t.bright_sb.setValue(255)
        with tempfile.TemporaryDirectory() as folder:
            t.ac.usc.app.return_value.snapshot_dir.return_value = folder
            with patch.object(DieSnapshotJob, "start"):
                t.die_start.click()
            job = t.job
            t.ac.imager_properties.auto_exposure_enabled.return_value = False
            job.image_captured = Mock(side_effect=TestAborted())
            job.run()
            self.assertFalse(job.succeeded())
            self.assertIn("Aborted", t.die_status.text())
            t.ring.set_iref.assert_called_once_with(0)
            self.assertTrue(t.die_start.isEnabled())

    def test_die_rejects_auto_exposure(self):
        import tempfile
        from uscope.gui_plugins.ring_light.tab import DieSnapshotJob
        t = self.make_tab()
        t.bright_sb.setValue(255)
        with tempfile.TemporaryDirectory() as folder:
            t.ac.usc.app.return_value.snapshot_dir.return_value = folder
            with patch.object(DieSnapshotJob, "start"):
                t.die_start.click()
            job = t.job
            t.ac.imager_properties.auto_exposure_enabled.return_value = True
            job.run()
            t.ring.set_pwms.assert_not_called()
            self.assertIn("manual exposure", t.die_status.text())

    def test_die_planes(self):
        import numpy as np
        from uscope.gui_plugins.ring_light.die import ir_plane, fuse, led_pairs
        self.assertEqual(led_pairs(6), [[6, 18], [12, 24]])
        rgb = np.full((129, 129, 3), [20, 240, 40], dtype=np.uint8)
        rgb[1, 1, 0] = 100
        a = ir_plane(rgb)
        self.assertEqual(a.shape, (64, 64))
        self.assertEqual(a[0, 0], 40)
        self.assertEqual(a[1, 1], 30)
        with self.assertRaises(ValueError):
            ir_plane(rgb[:, :, 0])
        a = np.full((256, 256), 50, dtype=np.float32)
        a[80:150, 90:168] = 255
        detail, mask, ref = fuse(a, a)
        self.assertEqual(mask[110, 120], 255)
        self.assertEqual(mask[15, 15], 0)
        self.assertTrue(np.all(detail == 128))
        np.testing.assert_array_equal(a, ref)
        b = a.copy()
        b[:, 32:40] = 75
        detail, mask, ref = fuse(a, b)
        self.assertGreater(detail[15, 36], 200)
        self.assertLess(fuse(b, a)[0][15, 36], 55)

    def test_busy_camera_restores_controls(self):
        import tempfile
        from uscope.operations import OperationBusy
        t = self.make_tab()
        t.ac.reserve_script.side_effect = OperationBusy("Camera busy")
        with tempfile.TemporaryDirectory() as folder:
            t.ac.usc.app.return_value.snapshot_dir.return_value = folder
            t._start()
        self.assertIsNone(t.job)
        self.assertTrue(t.lighting.isEnabled())
        self.assertTrue(t.start_pb.isEnabled())
        self.assertEqual(t.run_l.text(), "Camera busy")
        t.ring.off.assert_called_once()


class TestRingSync(unittest.TestCase):
    """Exercise ScriptJob.image and real planner kinematics without USB."""

    def setUp(self):
        from uscope.config import USCKinematics
        from uscope.imager.imager import MockImager
        from uscope.imager.settling import CaptureSettling
        from uscope.kinematics import Kinematics
        from uscope.gui_plugins.ring_light.tab import RingCaptureJob
        import threading

        self.session = Mock()
        scope = self.session.microscope
        scope.motion = None
        scope.capture_settling = CaptureSettling(mode="adaptive")
        scope.usc.kinematics = USCKinematics({"frame_sync_frames_hdr": 3})
        self.camera = scope.imager = MockImager()
        scope.imager_ts.return_value = self.camera
        scope.kinematics = Kinematics(microscope=scope)
        scope.kinematics.configure(tsettle_motion=0, tsettle_hdr=.3,
                                   tsettle_autofocus=0)
        scope.kinematics.sleep = Mock()
        self.ring = Mock(NLEDS=24)
        self.job = RingCaptureJob(self.session, Mock(), self.ring, threading.Lock())
        self.job.se = Mock()

    def test_each_write_flushes_previous_light(self):
        from PIL import Image
        from uscope.imager.image_sequence import CapturedImage
        from uscope.gui_plugins.ring_light.tab import arc_pixels

        # Three stale frames per write, including subsequent steps without
        # any camera property writes or stage motion.
        queued = []
        level = 0

        def change(pixels):
            nonlocal level
            queued[:] = [level] * 3
            level = next(i for i, p in enumerate(pixels, 1)
                         if p not in (0, (0, 0, 0)))

        def frame():
            value = queued.pop() if queued else level
            return CapturedImage(image=Image.new("L", (16, 16), value))

        self.camera.get = Mock(side_effect=frame)
        self.ring.set_pwms.side_effect = change
        self.ring.set_pixels.side_effect = change
        for rgb, mode in [(None, "processed"), ((64, 31, 32), "processed"),
                          ((255, 220, 200), "raw")]:
            for n in (1, 7, 13, 19):
                pixels = arc_pixels(24, [n], rgb, 88)
                im = self.job.capture_pattern([n], pixels, 88, rgb is None,
                                              first=n == 1, mode=mode)
                self.assertEqual(im.getpixel((0, 0)), n)
        self.assertEqual(self.camera.get.call_count, 12 * 4)
        self.assertEqual(self.session.microscope.kinematics.sleep.call_count, 12)

    def test_uses_frozen_planner_settings_and_cancel(self):
        from uscope.scripting import TestAborted
        scope = self.session.microscope
        settings = scope.capture_settling
        scope.capture_settling = None
        self.camera.get = Mock()
        scope.kinematics.wait_imaging_ok = Mock(side_effect=lambda **kw: self.job.shutdown())
        with self.assertRaises(TestAborted):
            self.job.capture_pattern([1], [64] + [0] * 23, 64, True)
        scope.kinematics.wait_imaging_ok.assert_called_once_with(
            capture_settings=settings, poll=self.job.check_running)
        self.camera.get.assert_not_called()
