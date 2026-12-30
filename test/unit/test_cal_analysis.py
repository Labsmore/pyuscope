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
from uscope.cal.base import ROW_BREAK
from uscope.cal.calibrations.backlash_xy import BacklashXYCal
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
    def test_dirty_disk(self):
        image = np.array(_dot_image(500, 500, 250, 250, 76))
        image[228:257, 280:304] = 0
        image[259:262, 185:230] = 0
        image[31:38, 401:411] = 255
        for frame in [image, image.astype(np.uint16) * 257]:
            np.testing.assert_allclose(find_centroid(frame), (250, 250), atol=.1)
            result = fiducial.analyze_image(frame)
            self.assertTrue(result["ok"])
            np.testing.assert_allclose(result["centroid"], (250, 250), atol=.1)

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

    def test_session_scale_and_tables(self):
        tmp = tempfile.mkdtemp()
        obj = {"name": "5x", "um_per_pixel": 1.0}
        scale = Dataset.create(tmp, "scale", meta={"objective": obj})
        scale.write_processed({"ok": True, "values": {"um_per_pixel": 2.0}})
        params = {"n_moves": 4, "backlash": 0.1, "max_random_offset": 1.0}
        ds = Dataset.create(tmp, "repeat_xy", meta={
            "objective": obj,
            "params": params,
        })
        rng = np.random.RandomState(0)
        for axis in "xy":
            for i in range(4):
                im = _dot_image(cx=40 + rng.randn(), cy=40 + rng.randn())
                ds.add_capture("%s_%02u.tif" % (axis, i), {"axis": axis},
                               image=im)
        result = RepeatXYCal().analyze(ds)
        self.assertEqual(result.values["um_per_pixel"], 2.0)
        self.assertEqual(result.stats["x"]["n"], 4)
        tables = RepeatXYCal().result_tables(result.values, result.stats,
                                             params)
        self.assertEqual([t[0] for t in tables], ["Results (um)", "Settings"])
        labels = [row[0] for row in tables[1][2]]
        self.assertIn("Moves per axis", labels)
        self.assertIn("Scale (um/pix)", labels)
        for _label, cells, _tip in tables[0][2]:
            self.assertEqual(len(cells), 2)


def _fiducial(dot=255, bg=15, frac=0.22, cx=0.5, w=400, h=300, cy=0.5):
    arr = np.full((h, w), bg, dtype=np.uint8)
    yy, xx = np.ogrid[:h, :w]
    r = frac * w / 2
    arr[(xx - cx * w)**2 + (yy - cy * h)**2 <= r * r] = dot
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

    def test_overexposed(self):
        for level in (128, 240, 255):
            im = np.full((300, 400), level, np.uint8)
            with np.errstate(all="raise"):
                self.assertIn("bg_level", self._fatal(im)[1])
                self.assertEqual(fiducial.dot_levels(im), (None, level, level))

    def test_tune_bright_field(self):
        from unittest.mock import Mock
        for start in (10, 202, 453, 613):
            ctx = Mock()
            exposure = [start]
            ctx.exposure.side_effect = lambda: exposure[-1]
            ctx.get_auto_exposure.return_value = False
            ctx.exposure_range.return_value = (1, 5000)
            ctx.set_exposure.side_effect = exposure.append
            ctx.image.side_effect = lambda: _fiducial(
                dot=min(255, 5 * exposure[-1]),
                bg=min(255, round(1.5 * exposure[-1])))
            value = FiducialCal().auto_expose(ctx)
            self.assertEqual(value, exposure[-1])
            self.assertTrue(fiducial.analyze_image(ctx.image())["ok"])
            if start > 100:
                self.assertLess(exposure[1], start)
            ctx.image.side_effect = lambda: _fiducial(dot=255, bg=255)
            self.assertIsNone(FiducialCal().auto_expose(ctx))
            self.assertEqual(exposure[-1], value)

    def test_restore_on_failure(self):
        from unittest.mock import Mock
        ctx = Mock()
        ctx.option.side_effect = lambda name, key, default: default
        ctx.exposure.return_value = 202
        ctx.get_auto_exposure.return_value = True
        ctx.objective_config.return_value = {}
        ctx.exposure_range.return_value = (1, 5000)
        frame = Image.fromarray(_fiducial(dot=255, bg=255))
        ctx.image.return_value = frame
        ctx.image_captured.return_value = frame
        frame.image = frame
        cal = FiducialCal()
        with tempfile.TemporaryDirectory() as d:
            ds = Dataset.create(d, "fiducial")
            cal.collect(ctx, ds)
            self.assertFalse(cal.analyze(ds).ok)
            ctx.set_exposure.assert_called_with(202)
            ctx.set_auto_exposure.assert_called_with(True)
            ctx.autofocus.assert_not_called()
            ctx.move_absolute.assert_not_called()
            ctx.image.side_effect = [frame, frame, RuntimeError("lost video")]
            with self.assertRaisesRegex(RuntimeError, "lost video"):
                cal.collect(ctx, ds)
            ctx.set_exposure.assert_called_with(202)
            ctx.set_auto_exposure.assert_called_with(True)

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


class _CenterCtx:
    """
    Stage with mechanical backlash under a rotated, mirrored camera
    Compensated moves approach from below, like BacklashMM with +1
    """
    W, H = 400, 300
    FOV_MM = 1.0
    BACKLASH = 0.01

    def __init__(self, dot_mm=(0.3, -0.2), compensation=True, dot_r=0.1):
        self.cmd = {"x": 0.0, "y": 0.0}
        self.act = dict(self.cmd)
        self.dot_mm = dot_mm
        self.dot_r = dot_r
        self.compensation = compensation
        self.backlash = False
        self.moves = 0
        a = np.radians(7)
        # Mirrored in x, rotated
        self.m = (self.W / self.FOV_MM) * np.array(
            [[-np.cos(a), np.sin(a)], [np.sin(a), np.cos(a)]])

    def _mech(self, axis, cmd):
        half = self.BACKLASH / 2
        if cmd > self.act[axis] + half:
            self.act[axis] = cmd - half
        elif cmd < self.act[axis] - half:
            self.act[axis] = cmd + half
        self.cmd[axis] = cmd

    def move_absolute(self, pos):
        self.moves += 1
        for axis, val in pos.items():
            if self.backlash and self.compensation and val < self.cmd[axis]:
                self._mech(axis, val - self.BACKLASH)
            self._mech(axis, val)

    def pos(self):
        return dict(self.cmd)

    def image(self):
        rel = np.array([self.dot_mm[0] - self.act["x"],
                        self.dot_mm[1] - self.act["y"]])
        cx, cy = np.array([(self.W - 1) / 2,
                           (self.H - 1) / 2]) + self.m @ rel
        return _fiducial(frac=self.dot_r,
                         cx=cx / self.W,
                         cy=cy / self.H,
                         w=self.W,
                         h=self.H)

    def backlash_enable(self):
        self.backlash = True

    def backlash_compensation(self):
        return {"x": 1, "y": 1} if self.compensation else {}

    def objective_config(self):
        return {"x_view": self.FOV_MM}

    def wait_imaging_ok(self):
        pass

    def wait_xy_sleep(self):
        pass

    def sleep(self, _t):
        pass

    def check_running(self):
        pass

    def log(self, _s):
        pass


class TestCenter(unittest.TestCase):
    def test_centers(self):
        ctx = _CenterCtx()
        ret = FiducialCal().center(ctx)
        self.assertTrue(ret["ok"], ret.get("message"))
        self.assertTrue(ctx.backlash)
        self.assertLess(ret["offset_frac"], fiducial.CENTER_TOL)
        m = fiducial.analyze_image(ctx.image())
        self.assertLess(m["center_offset_frac"], fiducial.CENTER_TOL)

    def test_near_edge(self):
        """Probe moves that push the dot out of view are reversed"""
        ctx = _CenterCtx(dot_mm=(-0.435, 0.0))
        lines = []
        ctx.log = lines.append
        ret = FiducialCal().center(ctx)
        self.assertTrue(ret["ok"], ret.get("message"))
        self.assertTrue(any("probe x -" in s for s in lines), lines)

    def test_no_dot(self):
        ctx = _CenterCtx(dot_mm=(5.0, 5.0))
        ret = FiducialCal().center(ctx)
        self.assertFalse(ret["ok"])
        self.assertEqual(ctx.pos(), {"x": 0.0, "y": 0.0})

    def test_analyze_centering_failed(self):
        d = tempfile.mkdtemp()
        ds = Dataset.create(d, "fiducial", meta={})
        ds.manifest["centering"] = {"ok": False, "message": "dot lost"}
        _add_capture(ds, _fiducial(), "fiducial_000.tif", i=0)
        ds.save_manifest()
        result = FiducialCal().analyze(ds)
        self.assertFalse(result.ok)
        self.assertIn("Centering failed", result.message)

    def test_analyze_off_center(self):
        d = tempfile.mkdtemp()
        ds = Dataset.create(d, "fiducial", meta={})
        _add_capture(ds, _fiducial(cx=0.56), "fiducial_000.tif", i=0)
        ds.save_manifest()
        result = FiducialCal().analyze(ds)
        # Not centered by the check itself: warning only
        self.assertTrue(result.ok, result.message)
        self.assertAlmostEqual(result.values["center_offset_frac"], 0.06,
                               delta=0.01)
        self.assertIn("from center", " ".join(result.extra["issues"]))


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
        tables = ScaleCal().result_tables(result.values, result.stats,
                                          ds.manifest["params"])
        self.assertEqual(tables[0][1], ["X", "Y", "Mean"])
        self.assertAlmostEqual(float(tables[0][2][0][1][0]), 2.0, delta=0.01)

    def test_scale_fiducial_diameter(self):
        """
        At a known MR400 site the dot diameter is reported: 0.15 mm at
        2 um/pixel is 75 px across
        """
        import cv2

        def frame(dx=0.0, dy=0.0):
            arr = np.full((240, 320), 20, dtype=np.uint8)
            cv2.circle(arr, (int(round(160 + dx)), int(round(120 + dy))),
                       37, 250, -1, lineType=cv2.LINE_AA)
            return cv2.GaussianBlur(arr, (5, 5), 0)

        d = tempfile.mkdtemp()
        ds = Dataset.create(d, "scale", meta={"objective": {}})
        site = {
            "target": "MR400",
            "point": "fiducial_0p15mm",
            "label": "Fiducial (0.15 mm)",
            "diameter_mm": 0.15,
            "distance_mm": 0.0,
        }
        ds.manifest["params"] = {
            "delta_mm": 0.1,
            "track": track.FIDUCIAL,
            "fiducial_site": site,
        }
        _add_capture(ds, frame(), "origin.tif", side="origin")
        for axis in "xy":
            for move in range(3):
                for side, sign in (("plus", 1), ("minus", -1)):
                    off = 25.0 * sign
                    _add_capture(ds,
                                 frame(off if axis == "x" else 0,
                                       off if axis == "y" else 0),
                                 "%s_%u_%s.tif" % (axis, move, side),
                                 axis=axis,
                                 side=side,
                                 move=move)
        ds.save_manifest()
        result = ScaleCal().analyze(ds)
        self.assertAlmostEqual(result.values["um_per_pixel"], 2.0, delta=0.01)
        (diameter, ) = result.values["fiducial_diameters"]
        self.assertAlmostEqual(diameter["mm"], 0.15, delta=0.003)
        self.assertLess(abs(diameter["error_pct"]), 2)
        self.assertIn("diameter", result.message)
        # Report only: the stored scale doesn't depend on it
        self.assertEqual(len(result.entries), 1)
        self.assertEqual(result.entries[0].key, "optics.um_per_pixel_raw_1x")
        tables = ScaleCal().result_tables(result.values, result.stats,
                                          ds.manifest["params"])
        titles = [None if t is ROW_BREAK else t[0] for t in tables]
        # Each table on its own row
        self.assertEqual(titles[-2:], [None, "Fiducial diameter"])
        self.assertTrue(all(t is not None for t in titles[0::2]))
        self.assertTrue(all(t is None for t in titles[1::2]))

        # Not at a known site: nothing measured
        del ds.manifest["params"]["fiducial_site"]
        result = ScaleCal().analyze(ds)
        self.assertNotIn("fiducial_diameters", result.values)

    @staticmethod
    def _dot_frame(dx=0.0, dy=0.0, r=37):
        import cv2
        arr = np.full((240, 320), 20, dtype=np.uint8)
        cv2.circle(arr, (int(round(160 + dx)), int(round(120 + dy))), r, 250,
                   -1, lineType=cv2.LINE_AA)
        return cv2.GaussianBlur(arr, (5, 5), 0)

    SITES = [
        {
            "target": "MR400",
            "point": "fiducial_0p15mm",
            "label": "Fiducial (0.15 mm)",
            "diameter_mm": 0.15,
        },
        {
            "target": "MR400",
            "point": "fiducial_0p07mm",
            "label": "Fiducial (0.07 mm)",
            "diameter_mm": 0.07,
        },
    ]

    def test_scale_sites(self):
        """
        Both MR400 dots: 2 um/pixel at one, 2.1 at the other (combined), each
        dot's diameter reported
        """
        d = tempfile.mkdtemp()
        ds = Dataset.create(d, "scale", meta={"objective": {}})
        ds.manifest["params"] = {
            "delta_mm": 0.1,
            "track": track.FIDUCIAL,
            "sites": self.SITES,
        }
        for site, um, r in ((self.SITES[0], 2.0, 37), (self.SITES[1], 2.1,
                                                       16)):
            match = {"site": site["point"]}
            off = 50.0 / um
            _add_capture(ds,
                         self._dot_frame(r=r),
                         "%s_origin.tif" % site["point"],
                         side="origin",
                         **match)
            for axis in "xy":
                for move in range(3):
                    for side, sign in (("plus", 1), ("minus", -1)):
                        _add_capture(
                            ds,
                            self._dot_frame(off * sign if axis == "x" else 0,
                                            off * sign if axis == "y" else 0,
                                            r=r),
                            "%s_%s_%u_%s.tif" %
                            (site["point"], axis, move, side),
                            axis=axis,
                            side=side,
                            move=move,
                            **match)
        ds.save_manifest()
        result = ScaleCal().analyze(ds)
        self.assertTrue(result.ok, result.message)
        sites = result.values["sites"]
        self.assertEqual([s["point"] for s in sites],
                         ["fiducial_0p15mm", "fiducial_0p07mm"])
        self.assertAlmostEqual(sites[0]["um_per_pix"]["x"], 2.0, delta=0.05)
        self.assertAlmostEqual(sites[1]["um_per_pix"]["x"], 2.1, delta=0.05)
        self.assertGreater(result.values["um_per_pixel"], 2.0)
        self.assertLess(result.values["um_per_pixel"], 2.1)
        self.assertEqual(len(result.entries), 1)
        diameters = result.values["fiducial_diameters"]
        self.assertEqual([d["label"] for d in diameters],
                         ["Fiducial (0.15 mm)", "Fiducial (0.07 mm)"])
        self.assertIn("2 sites combined", result.message)
        titles = [
            t[0] for t in ScaleCal().result_tables(
                result.values, result.stats, ds.manifest["params"])
            if t is not ROW_BREAK
        ]
        self.assertIn("Sites (um/pixel)", titles)

    def test_backlash_sites(self):
        """Largest backlash per axis across the sites is applied"""
        d = tempfile.mkdtemp()
        ds = Dataset.create(d,
                            "backlash_xy",
                            meta={"objective": {
                                "um_per_pixel": 1.0
                            }})
        step_mm = 0.002
        ds.manifest["params"] = {
            "step_size": {
                "x": step_mm,
                "y": step_mm
            },
            "track": track.FIDUCIAL,
            "sites": self.SITES,
        }
        rng = np.random.RandomState(0)
        # site => axis => backlash (um)
        backlash = {
            "fiducial_0p15mm": {
                "x": 6.0,
                "y": 10.0
            },
            "fiducial_0p07mm": {
                "x": 8.0,
                "y": 4.0
            },
        }
        for site in self.SITES:
            for axis in "xy":
                b = backlash[site["point"]][axis]
                for stepi in range(10):
                    move = stepi * step_mm * 1000
                    for repeat in range(3):
                        moved = max(0.0, move - b) + rng.randn() * 0.1
                        _add_capture(
                            ds,
                            self._dot_frame(moved if axis == "x" else 0,
                                            -moved if axis == "y" else 0,
                                            r=16),
                            "%s_%s_%u_%u.tif" %
                            (site["point"], axis, stepi, repeat),
                            axis=axis,
                            stepi=stepi,
                            repeat=repeat,
                            site=site["point"])
        ds.save_manifest()
        result = BacklashXYCal().analyze(ds)
        self.assertEqual(result.stats["x"]["site"], "Fiducial (0.07 mm)")
        self.assertEqual(result.stats["y"]["site"], "Fiducial (0.15 mm)")
        by_site = {s["label"]: s for s in result.stats["sites"]}
        self.assertGreater(by_site["Fiducial (0.07 mm)"]["x_um"],
                           by_site["Fiducial (0.15 mm)"]["x_um"])
        entries = {e.scope["axis"]: e for e in result.entries}
        self.assertAlmostEqual(entries["x"].value * 1000,
                               result.values["x_um"])
        self.assertAlmostEqual(result.values["x_um"],
                               by_site["Fiducial (0.07 mm)"]["x_um"])
        self.assertAlmostEqual(result.values["y_um"],
                               by_site["Fiducial (0.15 mm)"]["y_um"])
        self.assertIn("largest of 2 sites", result.message)
        tables = BacklashXYCal().result_tables(result.values, result.stats,
                                               ds.manifest["params"])
        self.assertEqual(tables[0][0], "Sites (um)")

    def test_repeat_sites(self):
        """Worst σ per axis across the sites"""
        d = tempfile.mkdtemp()
        ds = Dataset.create(d,
                            "repeat_xy",
                            meta={"objective": {
                                "um_per_pixel": 1.0
                            }})
        ds.manifest["params"] = {"track": track.FIDUCIAL, "sites": self.SITES}
        rng = np.random.RandomState(2)
        noise = {"fiducial_0p15mm": 0.3, "fiducial_0p07mm": 1.5}
        for site in self.SITES:
            for axis in "xy":
                for i in range(8):
                    _add_capture(ds,
                                 self._dot_frame(
                                     rng.randn() * noise[site["point"]], 0,
                                     r=16),
                                 "%s_%s_%02u.tif" % (site["point"], axis, i),
                                 axis=axis,
                                 site=site["point"])
        ds.save_manifest()
        result = RepeatXYCal().analyze(ds)
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.stats["x"]["site"], "Fiducial (0.07 mm)")
        by_site = {s["label"]: s for s in result.stats["sites"]}
        self.assertAlmostEqual(result.values["x_std_um"],
                               by_site["Fiducial (0.07 mm)"]["x_std_um"])
        self.assertGreater(by_site["Fiducial (0.07 mm)"]["x_std_um"],
                           by_site["Fiducial (0.15 mm)"]["x_std_um"])
        titles = [t[0] for t in RepeatXYCal().result_tables(
            result.values, result.stats, ds.manifest["params"])]
        self.assertIn("Sites (um)", titles)

    def test_sites_each(self):
        """Collection visits each saved fiducial, else stays put"""
        from types import SimpleNamespace
        from uscope.cal import sites as cal_sites
        from uscope.cal import target as cal_target
        from uscope.cal.store import CalStore

        store = CalStore(os.path.join(tempfile.mkdtemp(), "calibration.j5"))
        moves = []

        class Ctx:
            microscope = SimpleNamespace(cal_store=store)
            options = {}

            def option(self, name, key, default=None):
                return self.options.get(name, {}).get(key, default)

            def log(self, s):
                pass

            def pos(self):
                return dict(moves[-1]) if moves else {"x": 0.0, "y": 0.0}

            def save_origin(self):
                return self.pos()

            def move_absolute(self, pos):
                moves.append(pos)

            def backlash_enable(self):
                pass

            def wait_imaging_ok(self):
                pass

            def check_running(self):
                pass

            def progress(self, frac, text):
                pass

        ctx = Ctx()
        cal = RepeatXYCal()
        calls = []

        def collect_site(origin, match, progress):
            calls.append((origin, match))

        ds = Dataset.create(tempfile.mkdtemp(), "repeat_xy", meta={})
        ds.manifest["params"] = {}
        # No saved positions: here only
        cal_sites.each(ctx, ds, cal, collect_site)
        self.assertEqual(calls, [({"x": 0.0, "y": 0.0}, {})])

        cal_target.set_positions(
            store, "MR400", {
                "fiducial_0p15mm": {
                    "x": 1.0,
                    "y": 2.0,
                    "z": 3.0
                },
                "fiducial_0p07mm": {
                    "x": 17.0,
                    "y": 2.0,
                    "z": 3.1
                },
                "div_0p1mm": {
                    "x": -31.0,
                    "y": 2.0
                },
            })
        calls.clear()
        cal_sites.each(ctx, ds, cal, collect_site)
        self.assertEqual(moves[-2:], [{
            "x": 1.0,
            "y": 2.0,
            "z": 3.0
        }, {
            "x": 17.0,
            "y": 2.0,
            "z": 3.1
        }])
        self.assertEqual([m for _o, m in calls], [{
            "site": "fiducial_0p15mm"
        }, {
            "site": "fiducial_0p07mm"
        }])
        self.assertEqual(
            [s["point"] for s in ds.manifest["params"]["sites"]],
            ["fiducial_0p15mm", "fiducial_0p07mm"])

        # Off (option) or stage features: here only
        for options, c in (({
                "repeat_xy": {
                    cal_sites.OPTION: False
                }
        }, cal), ({
                "scale": {
                    cal_sites.OPTION: False
                }
        }, ScaleCal()), ({
                "repeat_xy": {
                    track.OPTION: track.FEATURES
                }
        }, cal)):
            ctx.options = options
            calls.clear()
            cal_sites.each(ctx, ds, c, collect_site)
            self.assertEqual([m for _o, m in calls], [{}])

    def test_xy_sleep(self):
        """
        Calibration suite delay: only where a calibration asks for it, off
        for calibrations that measure settling
        """
        from types import SimpleNamespace
        from uscope.cal.context import CalContext
        from uscope.cal.session import CalSession
        from uscope.cal.calibrations.settle import SettleCal

        sleeps = []

        class Plugin:
            def check_running(self):
                pass

            def sleep(self, t):
                sleeps.append(t)

            def wait_imaging_ok(self):
                pass

            def image_captured(self, **kwargs):
                return kwargs

        ctx = CalContext(plugin=Plugin(),
                         microscope=SimpleNamespace(),
                         log=lambda s: None,
                         xy_sleep=1.0)
        # Regular imaging waits are unchanged
        ctx.wait_imaging_ok()
        ctx.image_captured()
        self.assertEqual(sleeps, [])
        ctx.wait_xy_sleep()
        self.assertEqual(sleeps, [1.0])

        # Motion settle measures settling itself: no extra wait
        self.assertFalse(SettleCal.xy_sleep)
        session = CalSession.__new__(CalSession)
        session.microscope = None
        session.path = tempfile.mkdtemp()
        session.quality = "quick"
        session.datasets = {}
        seen = []

        class Cal:
            title = "Fake"
            needs_full_sensor = False

            def __init__(self, xy_sleep):
                self.xy_sleep = xy_sleep

            def collect(self, ctx, ds, quality=None):
                seen.append((ctx.xy_sleep_active(),
                             ds.manifest["xy_sleep_s"]))

        ctx.save_origin = lambda: None
        ctx.restore_origin = lambda: None
        from uscope.cal import session as session_mod
        get_was = session_mod.get_cal
        try:
            for xy_sleep in (False, True):
                session_mod.get_cal = lambda _n, e=xy_sleep: Cal(e)
                session.collect_one(ctx, "fake")
        finally:
            session_mod.get_cal = get_was
        self.assertEqual(seen, [(0.0, 0.0), (1.0, 1.0)])
        self.assertTrue(ctx.xy_sleep_enabled)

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
