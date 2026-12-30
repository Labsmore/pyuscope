#!/usr/bin/env -S uv run
"""Z squareness: simulated leaning Z axis under a rotated, mirrored camera"""

import tempfile
import unittest

import numpy as np
from PIL import Image

from uscope.cal.analysis import track
from uscope.cal.calibrations.z_square import ZSquareCal, grade
from uscope.cal.dataset import Dataset


class _Cap:

    def __init__(self, arr):
        self.image = Image.fromarray(arr)

    def save(self, fn):
        self.image.save(fn)


class _ZCtx:
    """
    Fiducial dot, camera laid out like the planner: image +X is stage +X,
    image up is stage +Y for a "ll" origin (down for "ul")
    Moving +Z shifts the view as if the stage moved lean * dz in XY
    The dot is lost beyond LOST_MM from focus
    rotation_deg / mirror: camera off the planner layout
    cal_scale: calibrated um/pixel = true * cal_scale
    """
    W, H = 400, 300
    FOV_MM = 0.25
    LOST_MM = 0.06

    def __init__(self,
                 lean=(0.035, -0.01),
                 focus=1.0,
                 mode=track.FIDUCIAL,
                 approach=None,
                 origin="ll",
                 measure_scale=False,
                 rotation_deg=0.0,
                 mirror=False,
                 cal_scale=1.0):
        self.p = {"x": 0.0, "y": 0.0, "z": focus + 0.003}
        self.origin = origin
        self.measure_scale = measure_scale
        self.cal_scale = cal_scale
        # Backlash compensation direction per axis, 0 => none
        self._approach = approach or {"x": -1, "y": -1, "z": -1}
        # Compensation moves done (overshoot and back), per axis
        self.comp_moves = {"x": 0, "y": 0, "z": 0}
        self.xy_moves = 0
        self.focus = focus
        self.lean = lean
        self.mode = mode
        a = np.radians(rotation_deg)
        rot = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
        flip = np.diag([-1.0 if mirror else 1.0, 1.0])
        self.m = rot @ flip @ ((self.W / self.FOV_MM) *
                               np.diag([1.0, -1.0 if origin == "ll" else 1.0]))
        self.max_dz = 0.0
        self.lines = []

    def _frame(self):
        dz = self.p["z"] - self.focus
        self.max_dz = max(self.max_dz, abs(dz))
        rel = -np.array(
            [self.p["x"] + self.lean[0] * dz, self.p["y"] + self.lean[1] * dz])
        cx, cy = np.array([(self.W - 1) / 2, (self.H - 1) / 2]) + self.m @ rel
        dot = 255 if abs(dz) <= self.LOST_MM else 60
        arr = np.full((self.H, self.W), 15, dtype=np.uint8)
        yy, xx = np.ogrid[:self.H, :self.W]
        r = 0.2 * self.W / 2
        arr[(xx - cx)**2 + (yy - cy)**2 <= r * r] = dot
        return arr

    def image(self):
        return Image.fromarray(self._frame())

    def image_captured(self):
        return _Cap(self._frame())

    def pos(self):
        return dict(self.p)

    def move_absolute(self, pos):
        for axis, val in pos.items():
            delta = val - self.p[axis]
            self.xy_moves += axis in "xy"
            if delta and self._approach[axis] and np.sign(
                    delta) != self._approach[axis]:
                self.comp_moves[axis] += 1
        self.p.update(pos)

    def approach(self):
        return dict(self._approach)

    def autofocus(self, block=True):
        self.p["z"] = self.focus

    def option(self, cal_name, key, default=None):
        if key == track.OPTION:
            return self.mode
        if key == "measure_scale":
            return self.measure_scale
        return default

    def objective_config(self):
        return {
            "name": "test",
            "x_view": self.FOV_MM,
            "um_per_pixel": 1000 * self.FOV_MM / self.W * self.cal_scale,
        }

    def stage_origin(self):
        return self.origin

    def has_z(self):
        return True

    def can_image(self):
        return False

    def backlash_enable(self):
        pass

    def wait_imaging_ok(self):
        pass

    def wait_xy_sleep(self):
        pass

    def sleep(self, _t):
        pass

    def check_running(self):
        pass

    def progress(self, _frac, text):
        self.lines.append(text)

    def log(self, s):
        self.lines.append(s)


def _run(ctx, quality="quick"):
    ds = Dataset.create(tempfile.mkdtemp(), "z_square", meta={})
    cal = ZSquareCal()
    cal.collect(ctx, ds, quality=quality)
    return ds, cal.analyze(ds)


class TestZSquare(unittest.TestCase):

    def test_auto_sweep_limit(self):
        ctx = _ZCtx()
        ctx.FOV_MM = .664
        normal = ctx.option
        ctx.option = lambda name, key, default=None: (
            .025 if key == "max_range_mm" else normal(name, key, default))
        ds, _ = _run(ctx)
        self.assertAlmostEqual(ctx.max_dz, .025)
        self.assertAlmostEqual(ds.manifest["params"]["range_mm"], .025)

    def test_lean(self):
        ctx = _ZCtx(lean=(0.035, -0.01))
        ds, result = _run(ctx)
        v = result.values
        self.assertEqual(ctx.xy_moves, 0)
        self.assertAlmostEqual(v["x_deg"],
                               np.degrees(np.arctan(0.035)),
                               delta=0.1)
        self.assertAlmostEqual(v["y_deg"],
                               np.degrees(np.arctan(-0.01)),
                               delta=0.1)
        self.assertAlmostEqual(v["um_per_100um"],
                               100 * np.hypot(0.035, 0.01),
                               delta=0.2)
        self.assertAlmostEqual(v["um_per_pixel"],
                               1000 * ctx.FOV_MM / ctx.W,
                               delta=0.02)
        # > 1 deg: fail
        self.assertFalse(result.ok)
        # 20% of the field of view
        self.assertAlmostEqual(ds.manifest["params"]["range_mm"], 0.05)
        self.assertAlmostEqual(ctx.max_dz, 0.05)
        tables = ZSquareCal().result_tables(v, result.stats,
                                            ds.manifest["params"])
        self.assertEqual(tables[0][1], ["X", "Y", "Total"])

    def test_square(self):
        _ds, result = _run(_ZCtx(lean=(0.0, 0.0)), quality="full")
        self.assertTrue(result.ok, result.message)
        self.assertLess(result.values["angle_deg"], 0.05)
        self.assertEqual(result.values["grade"], "excellent")

    def test_target_lost(self):
        """Frames too far out of focus are skipped"""
        ctx = _ZCtx(lean=(0.035, 0.0))
        ctx.LOST_MM = 0.03
        _ds, result = _run(ctx)
        self.assertLess(result.stats["n"], result.stats["n_captured"])
        self.assertAlmostEqual(result.values["x_deg"],
                               np.degrees(np.arctan(0.035)),
                               delta=0.1)

    def test_compensation_moves(self):
        """One sweep in the compensated direction: only the move to its
        start and the return to focus go against it"""
        for z_dir in (-1, +1):
            ctx = _ZCtx(approach={"x": -1, "y": +1, "z": z_dir})
            ds, result = _run(ctx, quality="full")
            self.assertEqual(ds.manifest["params"]["sweep_dir"], z_dir)
            self.assertLessEqual(ctx.comp_moves["z"], 2)
            dz = [r["dz"] for r in ds.captures()]
            self.assertTrue(np.all(np.sign(np.diff(dz)) == z_dir))
            self.assertAlmostEqual(result.values["x_deg"],
                                   np.degrees(np.arctan(0.035)),
                                   delta=0.1)

    def test_uncompensated(self):
        ctx = _ZCtx(approach={"x": 0, "y": 0, "z": 0})
        ds, result = _run(ctx)
        self.assertEqual(ds.manifest["params"]["sweep_dir"], +1)
        self.assertAlmostEqual(result.values["y_deg"],
                               np.degrees(np.arctan(-0.01)),
                               delta=0.1)

    def test_ul_origin(self):
        """Image down is stage +Y"""
        _ds, result = _run(_ZCtx(lean=(0.01, 0.03), origin="ul"))
        self.assertAlmostEqual(result.values["y_deg"],
                               np.degrees(np.arctan(0.03)),
                               delta=0.1)

    def test_no_scale(self):
        ctx = _ZCtx()
        ctx.objective_config = lambda: {"name": "test"}
        _ds, result = _run(ctx)
        self.assertFalse(result.ok)
        self.assertIn("Imager scale", result.message)

    def test_features(self):
        """Stage features: phase correlation instead of the centroid"""
        ctx = _ZCtx(lean=(0.02, 0.0), mode=track.FEATURES)
        _ds, result = _run(ctx)
        self.assertAlmostEqual(result.values["x_deg"],
                               np.degrees(np.arctan(0.02)),
                               delta=0.15)

    def test_measure_scale_off(self):
        """Default: trusts the calibration, no XY moves"""
        ctx = _ZCtx()
        ds, result = _run(ctx)
        self.assertEqual(ctx.xy_moves, 0)
        self.assertEqual(ds.captures(kind="probe"), [])
        self.assertEqual(result.values["scale_source"], "calibration")

    def test_measure_scale(self):
        """Camera off the planner layout and a wrong calibrated scale: the
        measurement corrects the lean and reports the difference"""
        for mirror in (False, True):
            ctx = _ZCtx(lean=(0.035, -0.01),
                        measure_scale=True,
                        rotation_deg=7.0,
                        mirror=mirror,
                        cal_scale=1.05)
            ds, result = _run(ctx)
            v = result.values
            self.assertEqual(v["scale_source"], "measured")
            self.assertAlmostEqual(v["x_deg"],
                                   np.degrees(np.arctan(0.035)),
                                   delta=0.1)
            self.assertAlmostEqual(v["y_deg"],
                                   np.degrees(np.arctan(-0.01)),
                                   delta=0.1)
            self.assertAlmostEqual(v["scale_error_pct"],
                                   100 * (1 / 1.05 - 1),
                                   delta=0.5)
            self.assertEqual(v["mirrored"], mirror)
            if not mirror:
                self.assertAlmostEqual(v["rotation_deg"], 7.0, delta=0.3)
            # Probes go the compensated way: only the return compensates
            self.assertEqual(ctx.comp_moves["x"], 1)
            self.assertEqual(ctx.comp_moves["y"], 1)
            titles = [
                t[0] for t in ZSquareCal().result_tables(
                    v, result.stats, ds.manifest["params"])
            ]
            self.assertIn("Scale check", titles)

    def test_measure_scale_features(self):
        ctx = _ZCtx(lean=(0.02, 0.0),
                    mode=track.FEATURES,
                    measure_scale=True,
                    rotation_deg=-5.0,
                    cal_scale=0.97)
        _ds, result = _run(ctx)
        self.assertAlmostEqual(result.values["x_deg"],
                               np.degrees(np.arctan(0.02)),
                               delta=0.15)
        self.assertAlmostEqual(result.values["rotation_deg"], -5.0, delta=0.5)

    def test_note(self):
        """User note is saved with the dataset and shown in Settings"""
        ctx = _ZCtx()
        ds, result = _run(ctx)
        self.assertEqual(ds.manifest["params"]["note"], "")
        settings = ZSquareCal().result_tables(result.values, result.stats,
                                              ds.manifest["params"])[-1][2]
        self.assertNotIn("Note", [row[0] for row in settings])

        ctx = _ZCtx()
        ctx.option = lambda cal_name, key, default=None: (
            "shimmed Z rail"
            if key == "note" else _ZCtx.option(ctx, cal_name, key, default))
        ds, result = _run(ctx)
        self.assertEqual(ds.manifest["params"]["note"], "shimmed Z rail")
        self.assertEqual(ds.manifest["params"]["options"]["note"],
                         "shimmed Z rail")
        settings = ZSquareCal().result_tables(result.values, result.stats,
                                              ds.manifest["params"])[-1][2]
        self.assertIn(
            ("Note", ["shimmed Z rail"], "Entered by the user before the run"),
            settings)

    def test_grade(self):
        self.assertEqual(grade(0.05), "excellent")
        self.assertEqual(grade(0.7), "poor")
        self.assertEqual(grade(3.0), "bad")


if __name__ == "__main__":
    unittest.main()
