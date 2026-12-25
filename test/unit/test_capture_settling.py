"""Motion gating without a running camera or motion controller."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from uscope.imager.autofocus import Autofocus
from uscope.imager.settling import CaptureSettling, StabilityWindow, wait_stable
from uscope.kinematics import Kinematics
from uscope.microscope import MicroscopeStop


class TestCaptureSettling(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(123)
        self.image = Image.fromarray(rng.integers(0, 255, (240, 360),
                                                  dtype=np.uint8))
        self.motion = SimpleNamespace(mv_lastt=1, since_last_motion=lambda: 0)
        self.imager = Mock()
        self.scope = SimpleNamespace(motion=self.motion, imager=self.imager,
                                     imager_ts=lambda: self.imager)
        self.k = Kinematics(microscope=self.scope, log=Mock())
        self.k._settled_move = None
        self.k.tsettle_motion = 1.1
        self.k.sleep = Mock()

    def test_window(self):
        tracker = StabilityWindow(3)
        for i in range(10):
            shifted = Image.fromarray(np.roll(self.image, 12 * (i % 2), axis=1))
            self.assertFalse(tracker.add(shifted, i * 0.1))
        for t in (1., 1.1, 1.2, 1.3):
            self.assertFalse(tracker.add(self.image, t))
        self.assertTrue(tracker.add(self.image, 1.41))
        for t in (2., 2.2, 2.4, 2.6, 2.8):
            self.assertFalse(tracker.add(Image.new("L", (360, 240)), t))

    def test_fresh_frames_after_motion(self):
        now = [0.]
        frames = []

        def get_frame(timeout):
            now[0] += .1
            offset = 12 if len(frames) in (1, 3) else 0
            image = Image.fromarray(np.roll(self.image, offset, axis=0))
            frames.append(now[0])
            return SimpleNamespace(image=image, t_arrival=now[0])

        with patch("uscope.imager.settling.time.monotonic",
                   side_effect=lambda: now[0]):
            result = wait_stable(SimpleNamespace(settling_frame=get_frame),
                                 CaptureSettling(), Mock())
        self.assertIsNone(result)
        self.assertGreaterEqual(len(frames), 9)
        self.assertLessEqual(len(frames), 10)

    def test_blank_and_duplicate_timeout(self):
        for image in (Image.new("L", (360, 240)), self.image):
            now = [0.]

            def get_frame(timeout):
                now[0] += min(timeout, 0.1)
                return SimpleNamespace(image=image, t_arrival=1.)

            with patch("uscope.imager.settling.time.monotonic",
                       side_effect=lambda: now[0]):
                source = SimpleNamespace(settling_frame=get_frame)
                self.assertIsNotNone(wait_stable(
                    source, CaptureSettling(timeout=1), Mock()))
            self.assertEqual(now[0], 1.)

    @patch("uscope.imager.settling.wait_stable", return_value=None)
    def test_modes_and_repeated_exposures(self, track):
        k = self.k
        k.wait_capture_motion(CaptureSettling(mode="fixed"), Mock())
        k.sleep.assert_called_once_with(1.1)
        track.assert_not_called()
        k.sleep.reset_mock()
        elapsed = [0.]
        k.sleep.side_effect = lambda dt: elapsed.__setitem__(0, elapsed[0] + dt)
        self.motion.since_last_motion = lambda: elapsed[0]
        k.wait_capture_motion(CaptureSettling(), Mock())
        self.assertAlmostEqual(elapsed[0], 0.4)
        k.wait_capture_motion(CaptureSettling(), Mock())
        self.assertEqual(track.call_count, 1)
        self.motion.mv_lastt += 1
        k.wait_capture_motion(CaptureSettling(mode="adaptive"), Mock())
        self.assertEqual(track.call_count, 2)
        self.assertAlmostEqual(elapsed[0], 0.4)

    @patch("uscope.imager.settling.wait_stable", return_value="no features")
    def test_fallback_and_stop(self, track):
        k = self.k
        with self.assertRaisesRegex(RuntimeError, "Capture stopped"):
            k.wait_capture_motion(CaptureSettling(mode="adaptive",
                                                  on_timeout="stop"), Mock())
        k.wait_capture_motion(CaptureSettling(mode="adaptive"), Mock())
        self.assertIn("WARNING", k.log.call_args.args[0])
        k.sleep.assert_called_once_with(1.1)
        self.assertEqual(track.call_count, 2)

    def test_cancel(self):
        with self.assertRaises(MicroscopeStop):
            self.k.wait_capture_motion(CaptureSettling(mode="adaptive"),
                                       Mock(side_effect=MicroscopeStop()))
        self.imager.settling_frame.assert_not_called()

    def test_autofocus_bypasses_tracking(self):
        self.scope.capture_settling = CaptureSettling()
        self.k.tsettle_autofocus = .05
        af = Autofocus(self.scope, Mock(), Mock(), self.imager, self.k, Mock())
        af.move_absolute_wait({"z": 1})
        self.k.sleep.assert_called_once_with(.05)
        self.imager.settling_frame.assert_not_called()
