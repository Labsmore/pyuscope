import unittest

import cv2
import numpy as np

from uscope.imagep import wafer_focus
from uscope.imagep.wafer import WaferError, focus_heights


class TestWaferFocus(unittest.TestCase):
    def test_expand(self):
        visited = []

        def score(z):
            visited.append(z)
            return 100 * np.exp(-((z-.127)/.031)**2)

        z = wafer_focus.peak(score, -.1, -.15, .15, .01)
        self.assertAlmostEqual(z, .127, places=4)
        self.assertEqual(len(visited), len(set(visited)))
        self.assertTrue(all(-.15 <= t <= .15 for t in visited))

    def test_unbracketed(self):
        for fn in (lambda z: z+1, lambda z: 2):
            self.assertIsNone(wafer_focus.peak(fn, 0, -.1, .1, .01))
        for step in (0, np.nan, -.1, 1, .00001):
            with self.assertRaises(WaferError):
                wafer_focus.peak(lambda z: 2, 0, -.1, .1, step)

    def test_map(self):
        wafer = dict(x=50, y=50, radius=28, bottom=26)
        patch = np.random.default_rng(10).integers(
            0, 255, (96, 96, 3), dtype=np.uint8)

        def surface(x, y):
            return -5 + .002*(x-50) + .001*(y-50)

        def capture(x, y, z):
            self.assertGreater(y, wafer["bottom"])
            self.assertLessEqual(abs(z+5), .101)
            return cv2.GaussianBlur(patch, (0, 0),
                                    .5 + 3000*(z-surface(x, y))**2)

        wafer["focus_samples"] = wafer_focus.sample(
            wafer, -5, .1, .01, capture, lambda _msg: None)
        self.assertEqual(len(wafer["focus_samples"]), 17)
        pred = focus_heights(wafer, [dict(x=42, y=58)])
        self.assertAlmostEqual(pred[0], surface(42, 58), delta=.003)
