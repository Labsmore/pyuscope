import math
import unittest

import numpy as np
from PIL import Image

from uscope.imagep.wafer import (WaferError, bounds, find_wafer, focus_heights,
                                 intersects)


class TestWafer(unittest.TestCase):
    def setUp(self):
        y, x = np.mgrid[:256, :256]
        self.dx = (x - 128) / 128
        self.dy = (128 - y) / 128

    def camera(self, inside):
        def capture(pos):
            mask = inside(pos[0] + self.dx, pos[1] + self.dy)
            return Image.fromarray(np.uint8(mask * 150 + 20)).convert("RGB")
        return capture

    def test_auto(self):
        for r in (12.7, 50, 150):
            with self.subTest(radius=r):
                camera = self.camera(lambda x, y: x*x + y*y < r*r)
                wafer = find_wafer(camera, [-r*math.cos(.24), r*math.sin(.24)], 2)
                self.assertAlmostEqual(wafer["radius"], r, delta=.06)
                self.assertAlmostEqual(wafer["x"], 0, delta=.06)
                self.assertAlmostEqual(wafer["y"], 0, delta=.06)

    def test_hint_and_flat(self):
        camera = self.camera(lambda x, y: (x*x + y*y < 2500) & (y < 47))
        wafer = find_wafer(camera, [50, 0], 2, "Right", 100, "Top")
        self.assertAlmostEqual(wafer["top"], 47, delta=.06)
        wafer["margin"] = .25
        corners = bounds(wafer, (2, 2), 3)
        self.assertAlmostEqual(corners["ul"]["y"], 46.25, delta=.06)
        self.assertFalse(intersects(wafer, corners["ll"], 2, 2))
        self.assertTrue(intersects(wafer, dict(x=51, y=0), 2, 2))
        with self.assertRaises(WaferError):
            find_wafer(camera, [-50, 0], 2, diameter=150)

    def test_secondary_flat_and_nominal_hint(self):
        # The opposite pole is inset by almost a field. It is not part of
        # the circular rim, even when the user only specifies a bottom flat.
        camera = self.camera(lambda x, y: ((x*x + y*y < 49.5**2)
                                           & (x < 48.5) & (y > -47)))
        for diameter, flat in ((None, "None"), (100, "Right"), (100, "Bottom")):
            with self.subTest(flat=flat):
                wafer = find_wafer(camera, [-49.5, 0], 2, diameter=diameter,
                                   flat=flat)
                self.assertAlmostEqual(wafer["radius"], 49.5, delta=.06)
                self.assertLess(wafer["max_error"], .06)
                wafer["margin"] = .25
                corners = bounds(wafer, (2, 2))
                if flat == "Right":
                    self.assertAlmostEqual(corners["lr"]["x"], 47.75, delta=.06)
                if flat == "Bottom":
                    self.assertAlmostEqual(corners["ll"]["y"], -46.25, delta=.06)

    def test_no_curvature(self):
        for camera in (self.camera(lambda x, y: x > 0),
                       self.camera(lambda x, y: x == x)):
            with self.assertRaises(WaferError):
                find_wafer(camera, [0, 0], 2)

    def test_interior_focus(self):
        # The corners are outside the disk. Use only the sampled Z range.
        wafer = dict(x=20, y=30, radius=10, focus_samples=[
            [12, 30, -10.1], [28, 30, -9.9], [20, 38, -10],
        ])
        sites = [dict(x=x, y=30) for x in (9, 16, 20, 28, 31)]
        np.testing.assert_allclose(focus_heights(wafer, sites),
                                   [-10.1, -10.05, -10, -9.9, -9.9])
        for bad in ([20, 30, -10], [28, 30, -10], [20, 38, np.nan],
                    [20, 41, -10]):
            wafer["focus_samples"][-1] = bad
            with self.assertRaises(WaferError):
                focus_heights(wafer, sites)

    def test_marginal_fit_requires_extra_views(self):
        def measure(skew):
            camera = self.camera(lambda x, y: (x+skew*y)**2 + y*y < 57**2)
            return find_wafer(camera, [-57, 0], 2, diameter=114.3,
                              log=logs.append)

        logs = []
        wafer = measure(.01)
        self.assertTrue(any("four more rim views" in s for s in logs))
        self.assertGreater(wafer["max_error"], .24)
        self.assertAlmostEqual(wafer["radius"], 57, delta=.1)
        with self.assertRaises(WaferError):
            measure(.025)
