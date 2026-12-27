"""Reflection survey with a simulated motion thread and camera."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import numpy as np
from PIL import Image

from uscope.imager.image_sequence import CapturedImage
from uscope.objective_eval.reflections import PLANES, ReflectionJob, offsets


class TestReflections(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        session = Mock()
        session.motion.epsilon.return_value = {"z": .000125}
        session.motion.get_soft_limits.return_value = {
            "mins": {"z": -65}, "maxs": {"z": 1}}
        session.microscope.model.return_value = "mock"
        session.microscope.serial.return_value = "123"
        session.resolution_selector.return_value = None
        session.usc.imager.raw_wh.return_value = (48, 36)
        self.crop = True
        session.usc.imager.crop_tblr.side_effect = lambda: self.crop
        session.set_crop_enabled.side_effect = lambda v: setattr(self, "crop", v)
        session.imager_properties.auto_exposure_enabled.return_value = False
        self.camera = session.microscope.imager_ts()
        self.camera.get_properties.return_value = {"gain": 123}
        self.camera.get.return_value = CapturedImage(
            Image.new("RGB", (48, 36)), data=np.full((36, 48), 31000, np.uint16))
        self.zs = [-42.]
        session.motion_thread.pos.side_effect = lambda: {"z": self.zs[-1]}
        session.motion_thread.move_absolute.side_effect = self.move
        self.job = ReflectionJob(session, Mock(), self.root,
                                 [v for v, _ in PLANES], "OBJ-035", "iris open")
        self.job.sleep = Mock()
        self.session = session

    def move(self, pos, block, backlash, velocity):
        self.assertEqual(set(pos), {"z"})
        self.assertTrue(block)
        self.assertFalse(backlash)
        self.assertLessEqual(abs(pos["z"]-self.zs[-1]), .250001)
        self.zs.append(pos["z"])

    def manifest(self):
        return json.loads((self.job.path / "manifest.json").read_text())

    def test_run(self):
        self.job.run()
        self.assertTrue(self.job.succeeded(), self.job.error)
        self.assertEqual((min(self.zs), max(self.zs), self.zs[-1]),
                         (-43.5, -39.5, -42))
        meta = self.manifest()
        self.assertTrue(meta["returned"])
        self.assertEqual(meta["microscope"]["serial"], "123")
        self.assertEqual([f["offset_mm"] for f in meta["frames"]],
                         [0, -1.5, -.75, -.5, .5, 1.5, 2.5, 0])
        with Image.open(self.job.path / meta["frames"][0]["file"]) as saved:
            self.assertEqual(saved.getpixel((0, 0)), 31000)
        self.assertTrue(self.crop)

    def test_bounds(self):
        for values in ([], [0], [-1.501], [2.501], [float("nan")], [.5, .5]):
            with self.assertRaises(ValueError):
                offsets(values)

    def test_limit_before_first_move(self):
        def check(pos):
            if pos["z"] > -40:
                raise ValueError("outside limits")
        self.session.motion.check_valid_position.side_effect = check
        self.job.run()
        self.assertEqual(self.job.error, "outside limits")
        self.assertEqual(self.zs, [-42.])
        self.camera.get.assert_not_called()

    def test_stop_no_return(self):
        def stop(*args, **kwargs):
            self.move(*args, **kwargs)
            self.job.shutdown()
        self.session.motion_thread.move_absolute.side_effect = stop
        self.job.run()
        self.assertEqual(self.zs, [-42., -42.25])
        self.assertEqual(self.manifest()["status"], "stopped")
        self.assertTrue(self.crop)

    def test_bad_readback(self):
        self.session.motion_thread.move_absolute.side_effect = None
        self.job.run()
        self.assertIn("readback", self.job.error)
        self.assertEqual(self.session.motion_thread.move_absolute.call_count, 1)
        self.assertTrue(self.crop)

    def test_camera_failure(self):
        self.camera.get.side_effect = [self.camera.get.return_value,
                                       TimeoutError("no camera")]
        self.job.run()
        self.assertEqual(self.manifest()["status"], "failed")
        self.assertEqual(len(self.manifest()["frames"]), 1)
        self.assertEqual(self.zs[-1], -43.5)
        self.assertTrue(self.crop)
