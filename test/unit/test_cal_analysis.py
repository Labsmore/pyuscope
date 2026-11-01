#!/usr/bin/env -S uv run
"""Pure analysis tests: centroid, linearity, illumination, settle, usable area."""

import os
import tempfile
import unittest

import numpy as np
from PIL import Image

from uscope.cal.analysis.centroid import find_centroid
from uscope.cal.analysis.fitting import invert_linear, linear_fit, peak_quadratic
from uscope.cal.analysis.focus import settle_time
from uscope.cal.analysis.illumination import (
    IlluminationTables,
    dark_stats,
    gain_map,
    stack_median,
    usable_rect,
)
from uscope.cal.analysis.linearity import fit_response, invert_response
from uscope.cal.analysis import features, fiducial, track
from uscope.cal.calibrations.fiducial import FiducialCal
from uscope.cal.calibrations.repeat_xy import RepeatXYCal
from uscope.cal.calibrations.scale import ScaleCal
from uscope.cal.dataset import Dataset


def _dot_image(w=80, h=80, cx=30.0, cy=40.0, r=6):
    arr = np.zeros((h, w), dtype=np.uint8)
    yy, xx = np.ogrid[:h, :w]
    arr[(xx - cx)**2 + (yy - cy)**2 <= r * r] = 255
    return Image.fromarray(arr)


class TestCentroid(unittest.TestCase):
    def test_finds_dot(self):
        im = _dot_image(cx=30, cy=40, r=6)
        x, y = find_centroid(im)
        self.assertAlmostEqual(x, 30, delta=1.0)
        self.assertAlmostEqual(y, 40, delta=1.0)

    def test_missing_dot(self):
        im = Image.fromarray(np.zeros((40, 40), dtype=np.uint8))
        with self.assertRaises(ValueError):
            find_centroid(im)


class TestFitting(unittest.TestCase):
    def test_linear_and_invert(self):
        xs = [10, 20, 30, 40]
        ys = [5, 15, 25, 35]  # y = x - 5
        m, b = linear_fit(xs, ys)
        self.assertAlmostEqual(m, 1.0, places=5)
        self.assertAlmostEqual(b, -5.0, places=5)
        self.assertAlmostEqual(invert_linear(m, b, 0), 5.0, places=5)

    def test_peak_quadratic(self):
        xs = np.linspace(-2, 2, 21)
        ys = 1.0 - (xs - 0.3)**2
        xp, yp = peak_quadratic(xs, ys)
        self.assertAlmostEqual(xp, 0.3, delta=0.15)
        self.assertGreater(yp, 0.9)


class TestLinearity(unittest.TestCase):
    def test_fit_and_invert(self):
        t = np.array([10, 20, 40, 80, 160], dtype=float)
        v = 0.05 + 0.004 * t  # gamma=1
        model = fit_response(t, v)
        self.assertAlmostEqual(model["gamma"], 1.0, delta=0.15)
        t2 = invert_response(0.05 + 0.004 * 50, model)
        self.assertAlmostEqual(t2, 50, delta=5)


class TestIllumination(unittest.TestCase):
    def test_stack_median_rejects_outlier(self):
        a = np.ones((8, 8), dtype=np.uint8) * 10
        b = np.ones((8, 8), dtype=np.uint8) * 10
        c = np.ones((8, 8), dtype=np.uint8) * 10
        c[0, 0] = 255
        med = stack_median([a, b, c])
        self.assertEqual(med[0, 0], 10)

    def test_gain_and_apply(self):
        flat = np.ones((16, 16), dtype=np.float64) * 100
        flat[:, :8] = 50
        gain = gain_map(flat, reference="max")
        tables = IlluminationTables(gain=gain)
        img = np.ones((16, 16), dtype=np.uint8) * 40
        out = tables.apply(img)
        # Dark half should be boosted ~2x
        self.assertGreater(out[0, 0], out[0, 12])

    def test_dark_stats_hot_pixels(self):
        dark = np.ones((32, 32), dtype=np.float64) * 10
        dark[2, 3] = 200
        mean, std, mask = dark_stats(dark, k_sigma=6)
        self.assertTrue(mask[2, 3])
        self.assertGreater(mask.sum(), 0)

    def test_usable_rect_vignette(self):
        h, w = 64, 80
        yy, xx = np.ogrid[:h, :w]
        cy, cx = h / 2, w / 2
        rel = np.exp(-((xx - cx)**2 + (yy - cy)**2) / (2 * 18**2))
        crop = usable_rect(rel, threshold=0.5, margin=0, even=False)
        self.assertIsNotNone(crop)
        self.assertGreater(crop["top"], 0)
        self.assertGreater(crop["left"], 0)

    def test_tables_save_load(self):
        d = tempfile.mkdtemp()
        fn = os.path.join(d, "t.npz")
        t = IlluminationTables(gain=np.ones((4, 4), dtype=np.float32),
                               dark=np.zeros((4, 4), dtype=np.float32))
        t.save(fn)
        t2 = IlluminationTables.load(fn)
        self.assertEqual(t2.gain.shape, (4, 4))


class TestSettle(unittest.TestCase):
    def test_settle_time(self):
        times = [0.0, 0.1, 0.2, 0.3, 0.4]
        values = [10, 4, 1.2, 1.05, 1.0]
        t, ok = settle_time(times, values, tolerance=0.2)
        self.assertTrue(ok)
        self.assertGreaterEqual(t, 0.2)


class TestRepeatYStatsNotX(unittest.TestCase):
    """The old script computed Y stats from dxs. Guard the new analyzer."""

    def test_analyze_separates_axes(self):
        tmp = tempfile.mkdtemp()
        ds = Dataset.create(tmp, "repeat_xy", meta={
            "objective": {"um_per_pixel": 1.0},
        })
        # Synthetic: X cluster tight, Y cluster loose — but we only have
        # per-axis image folders. Create images with a dot shifted only in X
        # for axis=x and only in Y for axis=y.
        rng = np.random.RandomState(0)
        for i in range(8):
            im = _dot_image(cx=40 + rng.randn() * 0.2, cy=40)
            fn = "x_%02u.tif" % i
            im.save(ds.capture_path(fn))
            ds.manifest["captures"].append({
                "fn": "images/%s" % fn,
                "axis": "x"
            })
        for i in range(8):
            im = _dot_image(cx=40, cy=40 + rng.randn() * 4)
            fn = "y_%02u.tif" % i
            im.save(ds.capture_path(fn))
            ds.manifest["captures"].append({
                "fn": "images/%s" % fn,
                "axis": "y"
            })
        ds.save_manifest()
        result = RepeatXYCal().analyze(ds)
        self.assertTrue(result.ok)
        self.assertLess(result.values["x_std_um"], result.values["y_std_um"])


def _fiducial(dot=255, bg=15, frac=0.22, cx=0.5, w=400, h=300):
    arr = np.full((h, w), bg, dtype=np.uint8)
    yy, xx = np.ogrid[:h, :w]
    r = frac * w / 2
    arr[(xx - cx * w)**2 + (yy - h / 2)**2 <= r * r] = dot
    return arr


class TestFiducial(unittest.TestCase):
    def _fatal(self, arr):
        m = fiducial.analyze_image(arr)
        return m["ok"], {i.name for i in m["issues"] if i.fatal}

    def test_good(self):
        ok, fatal = self._fatal(_fiducial())
        self.assertTrue(ok, fatal)

    def test_problems(self):
        self.assertIn("dot_level", self._fatal(_fiducial(dot=150))[1])
        self.assertIn("bg_level", self._fatal(_fiducial(bg=110))[1])
        self.assertIn("centered", self._fatal(_fiducial(cx=0.75))[1])
        self.assertIn("dot_found", self._fatal(_fiducial(dot=60))[1])
        arr = _fiducial()
        arr[10:40, 10:40] = 255
        self.assertIn("single_dot", self._fatal(arr)[1])

    def test_analyze_dataset(self):
        d = tempfile.mkdtemp()
        ds = Dataset.create(d, "fiducial", meta={})
        for i in range(3):
            fn = "fiducial_%03u.tif" % i
            Image.fromarray(_fiducial()).save(ds.capture_path(fn))
            ds.manifest["captures"].append({"fn": "images/%s" % fn, "i": i})
        ds.save_manifest()
        result = FiducialCal().analyze(ds)
        self.assertTrue(result.ok, result.message)
        self.assertLess(result.values["centroid_jitter_px"], 0.1)
        self.assertTrue(os.path.exists(os.path.join(ds.path,
                                                    "fiducial.png")))


class _Stage:
    """Random texture under a vignetted camera: frames at stage offsets"""
    def __init__(self, w=320, h=240, margin=100, seed=0):
        import cv2
        self.cv2 = cv2
        self.w, self.h, self.margin = w, h, margin
        self.rng = np.random.RandomState(seed)
        tex = self.rng.rand(h + 2 * margin, w + 2 * margin).astype(np.float32)
        tex = cv2.GaussianBlur(tex, (0, 0), 2.5)
        self.tex = (tex - tex.min()) / (tex.max() - tex.min())
        yy, xx = np.mgrid[:h, :w]
        self.vignette = 1 - 1.6 * (((xx - w / 2) / w)**2 +
                                   ((yy - h / 2) / h)**2)

    def frame(self, dx=0.0, dy=0.0, noise=1.5):
        m = np.float32([[1, 0, -self.margin - dx], [0, 1, -self.margin - dy]])
        im = self.cv2.warpAffine(self.tex,
                                 m, (self.w, self.h),
                                 flags=self.cv2.INTER_CUBIC,
                                 borderMode=self.cv2.BORDER_REFLECT)
        im = im * self.vignette * 190 + 20 + self.rng.randn(*im.shape) * noise
        return np.clip(im, 0, 255).astype(np.uint8)


def _add_capture(ds, arr, fn, **tags):
    Image.fromarray(arr).save(ds.capture_path(fn))
    ds.manifest["captures"].append(dict(fn="images/%s" % fn, **tags))


class TestTrack(unittest.TestCase):
    def test_feature_shift(self):
        stage = _Stage()
        tracker = track.FeatureTracker(stage.frame())
        ref = tracker.position(stage.frame())
        for dx, dy in ((0.4, -0.3), (2.25, 1.5), (48, 0), (0, -36)):
            x, y = tracker.position(stage.frame(dx, dy))
            # Image content moves opposite to the frame offset
            self.assertAlmostEqual(x - ref[0], -dx, delta=0.15)
            self.assertAlmostEqual(y - ref[1], -dy, delta=0.15)

    def test_feature_no_match(self):
        stage = _Stage()
        tracker = track.FeatureTracker(stage.frame())
        self.assertIsNone(tracker.position(_Stage(seed=1).frame()))

    def test_reference_unchanged(self):
        stage = _Stage()
        tracker = track.FeatureTracker(stage.frame())
        im = stage.frame(1.5, 0.5)
        self.assertEqual(tracker.shift(im), tracker.shift(im))

    def test_positions_fiducial(self):
        d = tempfile.mkdtemp()
        fns = []
        for i, cx in enumerate((30, 34)):
            fn = os.path.join(d, "%u.tif" % i)
            _dot_image(cx=cx).save(fn)
            fns.append(fn)
        fns.append(os.path.join(d, "missing.tif"))
        poss = track.positions(fns, track.FIDUCIAL)
        self.assertAlmostEqual(poss[1][0] - poss[0][0], 4, delta=0.5)
        self.assertIsNone(poss[2])


class TestFeatures(unittest.TestCase):
    def _fatal(self, arr):
        m = features.analyze_image(arr)
        return m["ok"], {i.name for i in m["issues"] if i.fatal}

    def test_good(self):
        ok, fatal = self._fatal(_Stage().frame())
        self.assertTrue(ok, fatal)

    def test_problems(self):
        rng = np.random.RandomState(0)
        blank = np.clip(100 + rng.randn(240, 320), 0, 255).astype(np.uint8)
        self.assertIn("texture", self._fatal(blank)[1])
        yy, xx = np.mgrid[:240, :320]
        grid = (np.sin(xx / 5.0) * np.sin(yy / 5.0) * 60 + 120).astype(
            np.uint8)
        self.assertIn("periodic", self._fatal(grid)[1])
        bright = np.clip(_Stage().frame().astype(float) * 3, 0,
                         255).astype(np.uint8)
        self.assertIn("saturated", self._fatal(bright)[1])
        self.assertIn("level", self._fatal(_Stage().frame() // 8)[1])

    def test_check_dataset(self):
        stage = _Stage()
        d = tempfile.mkdtemp()
        ds = Dataset.create(d, "fiducial", meta={})
        ds.manifest["params"] = {"track": track.FEATURES}
        for i in range(3):
            _add_capture(ds, stage.frame(), "fiducial_%03u.tif" % i, i=i)
        ds.save_manifest()
        result = FiducialCal().analyze(ds)
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.values["track"], track.FEATURES)
        self.assertLess(result.values["centroid_jitter_px"], 0.1)

    def test_check_dataset_noise(self):
        """Static noise doesn't match between frames"""
        rng = np.random.RandomState(0)
        d = tempfile.mkdtemp()
        ds = Dataset.create(d, "fiducial", meta={})
        ds.manifest["params"] = {"track": track.FEATURES}
        for i in range(3):
            noise = np.clip(100 + rng.randn(240, 320) * 6, 0, 255)
            _add_capture(ds, noise.astype(np.uint8),
                         "fiducial_%03u.tif" % i,
                         i=i)
        ds.save_manifest()
        result = FiducialCal().analyze(ds)
        self.assertFalse(result.ok)
        self.assertIn("match", " ".join(result.extra["issues"]))

    def test_scale_dataset(self):
        """2 um/pixel: +/- 50 um moves shift the image +/- 25 pixels"""
        stage = _Stage()
        d = tempfile.mkdtemp()
        ds = Dataset.create(d, "scale", meta={"objective": {}})
        ds.manifest["params"] = {"delta_mm": 0.1, "track": track.FEATURES}
        _add_capture(ds, stage.frame(), "origin.tif", side="origin")
        for axis in "xy":
            for move in range(3):
                for side, sign in (("plus", 1), ("minus", -1)):
                    off = 25.0 * sign
                    arr = stage.frame(off if axis == "x" else 0,
                                      off if axis == "y" else 0)
                    _add_capture(ds,
                                 arr,
                                 "%s_%u_%s.tif" % (axis, move, side),
                                 axis=axis,
                                 side=side,
                                 move=move)
        ds.save_manifest()
        result = ScaleCal().analyze(ds)
        self.assertAlmostEqual(result.values["um_per_pixel_x"], 2.0, delta=0.01)
        self.assertAlmostEqual(result.values["um_per_pixel_y"], 2.0, delta=0.01)

    def test_repeat_dataset(self):
        stage = _Stage()
        rng = np.random.RandomState(1)
        d = tempfile.mkdtemp()
        ds = Dataset.create(d, "repeat_xy",
                            meta={"objective": {"um_per_pixel": 1.0}})
        ds.manifest["params"] = {"track": track.FEATURES}
        for i in range(6):
            _add_capture(ds, stage.frame(rng.randn() * 0.2, 0),
                         "x_%02u.tif" % i,
                         axis="x")
            _add_capture(ds, stage.frame(0, rng.randn() * 3),
                         "y_%02u.tif" % i,
                         axis="y")
        ds.save_manifest()
        result = RepeatXYCal().analyze(ds)
        self.assertTrue(result.ok, result.message)
        self.assertLess(result.values["x_std_um"], 0.5)
        self.assertGreater(result.values["y_std_um"], 1.0)


if __name__ == "__main__":
    unittest.main()
