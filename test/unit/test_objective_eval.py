#!/usr/bin/env -S uv run
"""
Objective evaluation: analysis on synthetic images, the capture plan, the
run directory, and the capture job against the mock microscope
"""

import os
import shutil
import tempfile
import threading
import unittest

_TMP_ROOT = tempfile.mkdtemp(prefix="pyuscope-objective-eval-")
os.environ["PYUSCOPE_DATA_DIR"] = os.path.join(_TMP_ROOT, "data")
os.environ["PYUSCOPE_MICROSCOPE"] = "mock-grbl"

import cv2
import numpy as np

from uscope.objective_eval import analysis, compare, fiducial, lattice, sequence
from uscope.objective_eval.job import grid_summary, objective_identity
from uscope.objective_eval.run import EvalRun, list_runs, slug


def tearDownModule():
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


def blur(arr, sigma):
    if sigma <= 0:
        return arr
    return cv2.GaussianBlur(arr, (0, 0), sigma)


def edge_image(w=200, h=200, angle_deg=5.0, sigma=1.0, lo=40, hi=200):
    """Bright region right of a slanted edge through the center"""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    a = np.tan(np.radians(angle_deg))
    d = xx - (w / 2.0 + a * (yy - h / 2.0))
    im = np.where(d > 0, hi, lo).astype(np.float32)
    return np.clip(blur(im, sigma), 0, 255).astype(np.uint8)


def dots_image(w=400, h=300, cx=200, cy=150, pitch=12, n=8, sigma=0.0):
    """Grid of dark dots on a light background around (cx, cy)"""
    im = np.full((h, w), 200, np.float32)
    for i in range(n):
        for j in range(n):
            x = int(cx + (i - n / 2) * pitch)
            y = int(cy + (j - n / 2) * pitch)
            cv2.circle(im, (x, y), 2, 40, -1)
    return np.clip(blur(im, sigma), 0, 255).astype(np.uint8)


def rgb(gray):
    return np.dstack([gray, gray, gray])


class TestFocus(unittest.TestCase):

    def test_sharper_scores_higher(self):
        sharp = dots_image(sigma=0)
        soft = dots_image(sigma=3)
        self.assertGreater(
            analysis.focus_score(sharp)[1],
            analysis.focus_score(soft)[1])

    def test_normalized_is_exposure_invariant(self):
        im = dots_image(sigma=1).astype(np.float32)
        _raw1, norm1 = analysis.focus_score(im)
        _raw2, norm2 = analysis.focus_score(im * 0.5)
        self.assertAlmostEqual(norm1, norm2, delta=norm1 * 0.01)

    def test_flat(self):
        self.assertEqual(analysis.focus_score(np.full((50, 50), 7, np.uint8)),
                         (0.0, 0.0))

    def test_channel_scores(self):
        im = rgb(dots_image(sigma=1))
        im[:, :, 2] = blur(im[:, :, 2].astype(np.float32), 3).astype(np.uint8)
        s = analysis.channel_focus_scores(im)
        self.assertEqual(set(s), {"r", "g", "b"})
        self.assertGreater(s["g"], s["b"])

    def test_focus_curve(self):
        zs = np.arange(-30, 31, 5.0)
        scores = np.exp(-((zs - 4.0)**2) / (2 * 8.0**2))
        c = analysis.focus_curve(zs, scores)
        self.assertAlmostEqual(c["best_z"], 4.0, delta=1.0)
        # FWHM of a gaussian: 2.355 sigma
        self.assertAlmostEqual(c["width"], 2.355 * 8.0, delta=2.0)
        self.assertFalse(c["clipped"])

    def test_focus_curve_clipped(self):
        zs = [0, 1, 2, 3]
        c = analysis.focus_curve(zs, [1, 2, 3, 4])
        self.assertTrue(c["clipped"])
        self.assertIsNone(c["width"])
        self.assertEqual(analysis.focus_curve([], [])["best_z"], None)


class TestFeature(unittest.TestCase):

    def test_locate(self):
        im = dots_image(w=600, h=400, cx=450, cy=100)
        px, py, contrast = analysis.locate_feature(im)
        self.assertAlmostEqual(px, 450, delta=20)
        self.assertAlmostEqual(py, 100, delta=20)
        self.assertGreater(contrast, analysis.CLEAR_CONTRAST)

    def test_clear(self):
        rng = np.random.RandomState(0)
        flat = (200 + rng.normal(0, 1.0, (300, 400))).astype(np.uint8)
        self.assertTrue(analysis.is_clear(flat))
        self.assertFalse(analysis.is_clear(dots_image()))


class TestColor(unittest.TestCase):

    def test_channel_offsets(self):
        g = dots_image(sigma=1).astype(np.float32)
        m = np.float32([[1, 0, 1.5], [0, 1, -0.5]])
        r = cv2.warpAffine(g,
                           m, (g.shape[1], g.shape[0]),
                           borderMode=cv2.BORDER_REPLICATE)
        im = np.dstack([r, g, g]).astype(np.uint8)
        off = analysis.channel_offsets(im)
        self.assertAlmostEqual(off["r"]["dx"], 1.5, delta=0.3)
        self.assertAlmostEqual(off["r"]["dy"], -0.5, delta=0.3)
        self.assertAlmostEqual(off["b"]["dx"], 0.0, delta=0.2)
        self.assertIsNone(analysis.channel_offsets(g))

    def test_radial_and_tca(self):
        # Shift of (1, 0) at a point right of center is fully radial
        self.assertAlmostEqual(
            analysis.radial_component(1.0, 0.0, 300, 100, 400, 200), 1.0)
        self.assertAlmostEqual(
            analysis.radial_component(0.0, 1.0, 300, 100, 400, 200), 0.0)
        # r_red = 1.01 r_green
        k = analysis.tca_linear([(100, 1.0), (200, 2.0), (50, 0.5)])
        self.assertAlmostEqual(k, 1.01, places=6)
        self.assertEqual(analysis.tca_linear([]), 1.0)


class TestVignetting(unittest.TestCase):

    def test_profile_and_fit(self):
        w, h = 400, 300
        yy, xx = np.mgrid[0:h, 0:w]
        r2 = ((xx - w / 2.0)**2 +
              (yy - h / 2.0)**2) / (w / 2.0)**2 / (1 + (h / float(w))**2)
        k1 = -0.4
        im = (200 * (1 + k1 * r2)).astype(np.float32)
        profile = analysis.radial_profile(im)
        self.assertEqual(len(profile["r"]), 12)
        self.assertGreater(profile["mean"][0], profile["mean"][-1])
        ks = analysis.vignetting_fit(profile["r"], profile["mean"])
        self.assertAlmostEqual(ks[0], k1, delta=0.08)
        rgb_profile = analysis.radial_profile(rgb(im.astype(np.uint8)))
        self.assertIn("r_mean", rgb_profile)
        level = analysis.center_level(rgb(im.astype(np.uint8)))
        self.assertAlmostEqual(level["g"], 200, delta=3)


class TestMTF(unittest.TestCase):

    def test_sharper_edge_higher_mtf50(self):
        sharp = analysis.slanted_edge_mtf(edge_image(sigma=0.7))
        soft = analysis.slanted_edge_mtf(edge_image(sigma=2.5))
        self.assertTrue(sharp["ok"], sharp)
        self.assertTrue(soft["ok"], soft)
        self.assertGreater(sharp["mtf50"], soft["mtf50"])
        self.assertAlmostEqual(abs(sharp["angle_deg"]), 5.0, delta=1.0)
        # Gaussian edge: MTF50 = sqrt(2 ln 2) / (2 pi sigma)
        expect = np.sqrt(2 * np.log(2)) / (2 * np.pi * 2.5)
        self.assertAlmostEqual(soft["mtf50"], expect, delta=expect * 0.25)

    def test_horizontal_edge(self):
        im = edge_image(sigma=1.0).T.copy()
        m = analysis.slanted_edge_mtf(im)
        self.assertTrue(m["ok"], m)

    def test_flat_fails(self):
        m = analysis.slanted_edge_mtf(np.full((40, 40), 100, np.uint8))
        self.assertFalse(m["ok"])

    def test_find_edge_rois(self):
        im = edge_image(w=300, h=300, angle_deg=6.0, sigma=1.0)
        rois = analysis.find_edge_rois(im)
        self.assertTrue(rois)
        for r in rois:
            self.assertGreaterEqual(r["angle"], 1.5)
            # Every ROI straddles the edge
            x, y, w, h = r["roi"]
            sub = im[y:y + h, x:x + w]
            self.assertLess(sub.min(), 100)
            self.assertGreater(sub.max(), 150)
        # No edges in a flat or axis aligned edge image
        self.assertEqual(
            analysis.find_edge_rois(np.full((200, 200), 100, np.uint8)), [])
        self.assertEqual(
            analysis.find_edge_rois(edge_image(angle_deg=0.0, sigma=1.0)), [])
        result = analysis.image_mtf(im)
        self.assertGreater(result["n"], 0)
        self.assertGreater(result["mtf50"], 0.05)


class TestDistortion(unittest.TestCase):

    def test_poly3(self):
        k1 = 0.02
        ru = np.linspace(0.1, 1.0, 8)
        rd = ru * (1 - k1 + k1 * ru**2)
        fit = analysis.distortion_poly3(list(zip(ru, rd)))
        self.assertAlmostEqual(fit["k1"], k1, places=4)
        self.assertAlmostEqual(fit["scale"], 1.0, places=4)
        self.assertEqual(analysis.distortion_poly3([])["k1"], 0.0)

    def test_ruler_pitch(self):
        w, h = 400, 100
        im = np.full((h, w), 200, np.float32)
        pitch = 20
        for i in range(1, 19):
            x = int(i * pitch + 10)
            im[:, x:x + 2] = 30
        im = blur(im, 0.7).astype(np.uint8)
        r = analysis.ruler_pitch(im)
        self.assertEqual(r["axis"], "x")
        self.assertGreaterEqual(r["n"], 10)
        self.assertAlmostEqual(r["pitch_px"], pitch, delta=0.5)
        self.assertAlmostEqual(r["pitch_slope"], 0.0, delta=0.002)
        self.assertEqual(
            analysis.ruler_pitch(np.full((50, 50), 100, np.uint8))["n"], 0)


class TestField(unittest.TestCase):
    def test_vignetted_dot_and_clipping(self):
        from uscope.objective_eval import diagnostics
        a = np.zeros((900, 1200, 3), np.uint8)
        cv2.circle(a, (600, 450), 380, (42,)*3, -1)
        cv2.circle(a, (815, 420), 48, (190,)*3, -1)
        d = fiducial.locate(a)
        self.assertAlmostEqual(d["diameter_px"], 96, delta=2)
        self.assertAlmostEqual(d["x"], 815, delta=1)
        self.assertEqual(diagnostics.clipped_fraction(a, d), 0)
        a[415:425, 810:820, 0] = 255
        self.assertLess(np.mean(a == 255), .001)
        self.assertGreater(diagnostics.clipped_fraction(a, d), .01)
        self.assertIsNone(diagnostics.clipped_fraction(a, None))

    def test_spokes_and_extent(self):
        from uscope.objective_eval import field
        dot = dict(x=400, y=300, diameter_px=80)
        a = np.zeros((600, 800), np.uint16)
        cv2.circle(a, (400, 300), 270, 16000, -1)
        cv2.circle(a, (400, 300), 40, 60000, -1)
        cv2.circle(a, (620, 300), 2, 0, -1)
        result = field.illumination(a, dot)
        self.assertAlmostEqual(result['cutoff_radius_px'], 270, delta=4)
        self.assertAlmostEqual(result['area_fraction'], np.pi*270**2/a.size, places=3)
        self.assertAlmostEqual(field.safe_extent(result, 40, 2), .4, delta=.01)
        self.assertIsNone(field.illumination(a*0, dot))
        uniform = field.illumination(np.full_like(a, 25000), dot)
        self.assertEqual(uniform["crossings"], 0)
        self.assertIsNone(uniform["cutoff_radius_px"])
        self.assertEqual(field.safe_extent(uniform, 40, 2), 1)
        self.assertIsNone(field.illumination(a, dict(dot, x=750)))

    def test_center_plane(self):
        from uscope.objective_eval.diagnostics import center_plane
        p = dict(field=[0, 0], sweep_scores=[0, 5, 2], sweep_dz_um=[-1, 0, 1],
                 best_dz_um=.2, circular_mtf=dict(mtf50=.2))
        edge = dict(p, field=[1, 1])
        series = dict(direction=dict(z=[0., 1.], mtf50_by_z=[.12, .19]))
        positions = dict(c=p, a=edge, b=edge, d=dict(edge, issue="lost"))
        sites = dict(c=series, a=series, b=dict(direction=dict(z=[1.],
                     mtf50_by_z=[.19])), d=series)
        self.assertEqual(center_plane(positions, sites), dict(a=.12, c=.12))
        self.assertEqual(center_plane(dict(a=edge), sites), {})

    def test_accepted_span(self):
        from uscope.objective_eval import field
        p = dict(frame_wh=[800, 600], area_fraction=.91, cutoff_radius_px=350)
        def site(x, value):
            return dict(feature_px=[x, 300], best_dz_um=1,
                        field=[0 if x==400 else .7, 0], circular_mtf=dict(mtf50=value))
        pos = dict(a=site(400,.2), b=site(100,.15), c=site(700,.18),
                   d=dict(site(795,.03), issue='rejected'))
        m = field.metrics(p, pos, [.25,.25], .7)
        self.assertAlmostEqual(m["tested_span_um"], 150)
        self.assertAlmostEqual(m["field50_diameter_um"], 175)
        self.assertAlmostEqual(m["inscribed_field_um"], 150)
        self.assertAlmostEqual(m["worst_edge_relative_pct"], 75)
        self.assertIsNone(field.metrics(p, pos, None, .7)["tested_span_um"])

    def test_wide_grid(self):
        image = np.full((800,1200), 12, np.uint8)
        for i in range(-2,3):
            cv2.line(image,(600+i*100,190),(600+i*100,610),200,6)
            cv2.line(image,(390,400+i*100),(810,400+i*100),200,6)
        roi = lattice.find_roi(image, .5)
        self.assertIsNotNone(roi)
        fit = lattice.measure(image, roi)
        np.testing.assert_allclose(fit["pitch"], 100, atol=.3)
        np.testing.assert_allclose(fit["center"], [550,350], atol=.5)

    def test_frame_mode_and_geometry(self):
        from unittest.mock import Mock
        from uscope.objective_eval.job import ObjectiveEvalJob
        for raw, mode in [(True, "raw"), (False, "processed")]:
            with self.subTest(mode=mode):
                job = Mock(config={"unprocessed": raw}, _wh=None,
                           _expected_wh=(120, 90) if raw else None)
                job._fail.side_effect = ValueError
                job.eval_run.manifest = {}
                image = np.zeros((90, 120, 3), np.uint16)
                job.image_captured.return_value.data = image
                _, arr = ObjectiveEvalJob._frame(job)
                job.image_captured.assert_called_once_with(mode=mode)
                self.assertIs(arr, image)
                self.assertEqual(job.eval_run.manifest["imager"]["stored_wh"],
                                 [120, 90])
                job.image_captured.return_value.data = image[:80]
                with self.assertRaises(ValueError):
                    ObjectiveEvalJob._frame(job)
                if raw:
                    job._wh = None
                    with self.assertRaises(ValueError):
                        ObjectiveEvalJob._frame(job)

    def test_restore_geometry(self):
        from unittest.mock import Mock
        from uscope.objective_eval.job import ObjectiveEvalJob
        job = Mock(config={"unprocessed":True}, eval_run=None)
        job.imager_get_resolutions.return_value=[(1200,800),(600,400)]
        job.imager_get_resolution_selection.return_value=(600,400)
        camera = job.session.usc.imager
        camera.raw_wh.side_effect=[(600,400),(1200,800)]
        camera.crop_tblr.side_effect=[{"left":80},None]
        job._acquire.side_effect=RuntimeError("stop")
        with self.assertRaisesRegex(RuntimeError, "stop"):
            ObjectiveEvalJob.run_job(job)
        self.assertEqual([c.args[0] for c in job.imager_set_resolution.call_args_list],
                         [(1200,800),(600,400)])
        self.assertEqual([c.args[0] for c in job.imager_set_crop_enabled.call_args_list],
                         [False,True])
        job._restore_auto_exposure.assert_called_once()


class TestDot(unittest.TestCase):

    @staticmethod
    def dot(x=128, y=128, sigma=1):
        arr = np.full((256, 256), 20, np.uint8)
        cv2.circle(arr, (x, y), 48, 200, -1)
        return blur(arr, sigma)

    def test_live_mtf(self):
        from uscope.objective_eval.live import mtf_frame
        gray = self.dot()
        rgb = np.stack([gray, self.dot(sigma=2), gray], axis=-1)
        fits = mtf_frame(rgb, meter=True)['fits']
        self.assertGreater(mtf_frame(rgb // 2, meter=True)['factor'], 1)
        self.assertGreater(fits['Red']['mtf50'], fits['Green']['mtf50'])
        self.assertAlmostEqual(fits['Combined']['mtf50'],
                               fiducial.circular_mtf(rgb)['mtf50'], places=3)
        self.assertEqual(len(fits['Combined']['response']), 129)
        with self.assertRaisesRegex(ValueError, "clipped"):
            rgb[100:140, 100:140, 0] = 255
            mtf_frame(rgb)
        self.assertLess(mtf_frame(rgb, meter=True)["factor"], 1)
        with self.assertRaises(ValueError):
            mtf_frame(self.dot(0))

    def test_fit_and_mtf(self):
        sharp = self.dot(95, 132)
        fit = fiducial.locate(sharp.astype(np.uint16) * 256)
        self.assertAlmostEqual(fit["x"], 95, places=1)
        self.assertAlmostEqual(fit["y"], 132, places=1)
        self.assertAlmostEqual(fit["diameter_px"], 96, delta=2)
        self.assertIsNone(fiducial.locate(self.dot(25)))
        self.assertIsNone(fiducial.locate(np.zeros_like(sharp)))
        self.assertGreater(
            fiducial.circular_mtf(sharp)["mtf50"],
            fiducial.circular_mtf(self.dot(sigma=2))["mtf50"])

    def test_burst(self):
        dots = [fiducial.locate(self.dot(x)) for x in (122, 124, 125)]
        self.assertEqual(fiducial.select(dots, [1.8, 2.1, 2], 4)["index"], 2)
        self.assertIsNone(fiducial.select(dots, [1, 3, 2], 2)["index"])
        self.assertEqual(
            fiducial.select(dots, [1, 3, 2], 4)["reason"], "unstable focus")
        dots[1] = None
        self.assertEqual(
            fiducial.select(dots, [1, 3, 2], 4)["reason"], "dot lost")

    def test_sweep_quality(self):
        curve = dict(clipped=False, width=3)

        def issue(indices):
            scores = [10 - abs(i - 8) for i in indices]
            return fiducial.sweep_issue(curve, indices, scores, indices, 17)

        self.assertIsNone(issue(list(range(2, 15))))
        self.assertEqual(issue(list(range(2, 14))), "insufficient Z coverage")
        self.assertEqual(issue([i for i in range(17) if i != 9]),
                         "gap beside focus peak")

    def test_peak_without_width(self):
        z = list(range(7))
        for scores, issue in (([1, 2, 4, 7, 10, 9, 8], None),
                              ([1, 2, 4, 7, 10, 10, 8], "uncertain focus peak"),
                              ([1, 2, 4, 7, 8, 9, 10], "peak at Z limit")):
            curve = fiducial.check_sweep(analysis.focus_curve(z, scores), z,
                                         scores, z, len(z))
            self.assertIsNone(curve['width'])
            self.assertEqual(curve.get('issue'), issue)
            if issue:
                self.assertIsNone(curve['best_z'])
            else:
                self.assertIsNotNone(curve['best_z'])
                self.assertIn('width_issue', curve)

    def test_retry_budget(self):
        from unittest.mock import Mock, patch
        from uscope.objective_eval.job import ObjectiveEvalJob
        job = Mock(config={})
        job._frames_total = 3
        job.eval_run = EvalRun.create(_TMP_ROOT, "timing")
        job._stability_left = 3
        clock = [0.]

        def wait(delay):
            clock[0] += delay

        def capture(name, step, roi, attempt, tags):
            job.eval_run.manifest['captures'].extend({} for _ in range(3))
            clock[0] += .6
            return dict(ok=True) if attempt == 2 else None

        job.sleep.side_effect = wait
        job._dot_triplet.side_effect = capture
        with patch('uscope.objective_eval.job.time.monotonic',
                   side_effect=lambda: clock[0]):
            self.assertTrue(ObjectiveEvalJob._dot_burst(job, 'a', 'grid', None))
            self.assertAlmostEqual(job._stability_left, 1.4)
            job._dot_triplet.side_effect = lambda *args: None
            self.assertIsNone(ObjectiveEvalJob._dot_burst(job, 'b', 'grid', None))
            self.assertAlmostEqual(job._stability_left, .4)
            self.assertEqual(job._dot_triplet.call_count, 6)
            self.assertTrue(job.eval_run.manifest['captures'][-1]['exhausted'])
        with self.assertRaises(ValueError):
            sequence.normalize_config(dict(stability_timeout_s=-1))

    def test_keep_supported_first_pass(self):
        from unittest.mock import Mock
        from uscope.objective_eval.job import ObjectiveEvalJob
        from uscope.scripting import HeadlessScriptHost
        cfg = dict(sequence.dot_preset(.42), grid_n=1)
        job = ObjectiveEvalJob(None, host=HeadlessScriptHost(log_fn=lambda msg: None),
                               config=cfg, positions={cfg['primary']: dict(x=1, y=2)})
        job.z0 = 0
        job.eval_run = EvalRun.create(_TMP_ROOT, 'partial', dict(config=cfg))
        job.move_absolute = job.sleep = job.log_main = Mock()
        job.check_running = Mock()

        def capture(key, step, site, offset, zs):
            job.eval_run.manifest['captures'].append(dict(step=step, fn=key))
            if key.endswith('_retry'):
                return dict(issue='no stable fixed frame', best_dz_um=None)
            result = dict(field=[0, 0], best_dz_um=1., width_um=5., clipped=False)
            if step == 'grid':
                result.update(width_um=None, width_issue='missing half-height crossing')
            return result

        job._grid_site = capture
        job._step_grid(dict(x_view=.2, y_view=.2))
        self.assertEqual(job.eval_run.captures(step='grid')[0]['fn'], 'x0y0')
        self.assertEqual(job.eval_run.captures(step='superseded')[0]['fn'], 'x0y0_retry')
        results = job.eval_run.manifest['results']
        self.assertTrue(results['grid']['x0y0']['retained_first'])
        self.assertEqual(results['grid_summary']['drift_um'], 0)

    def test_preset(self):
        c = sequence.dot_preset(.42, 1.25)
        self.assertEqual(c["z_step_um"], 1.25)
        self.assertEqual(sequence.plan_counts(c)["grid"], 540)
        self.assertEqual(sequence.visits(c)[0], sequence.visits(c)[-1])
        with self.assertRaises(ValueError):
            sequence.normalize_config(dict(c, grid_n=2))
        with self.assertRaises(ValueError):
            sequence.normalize_config(dict(c, primary="div_0p01mm"))

    def test_wrong_magnification(self):
        from uscope.objective_eval.job import ObjectiveEvalJob
        from uscope.scripting import TestFailed
        job = ObjectiveEvalJob(None, config=sequence.dot_preset(.42))
        job._frame = lambda: (None, self.dot())
        job.log_main = lambda msg: None
        with self.assertRaisesRegex(TestFailed, "expected"):
            job._check_dot("fiducial_0p07mm", dict(x_view=4.5))

    def test_capture(self):
        from PIL import Image
        from uscope.imager.image_sequence import CapturedImage
        from uscope.objective_eval.job import ObjectiveEvalJob
        from uscope.microscope import StopEvent
        from uscope.scripting import HeadlessScriptHost
        cfg = dict(sequence.dot_preset(.42),
                   stability_timeout_s=0,
                   grid_extent=.4,
                   z_step_um=1,
                   z_range_um=3)
        pos = dict(x=5., y=5., z=0.)
        host = HeadlessScriptHost(log_fn=lambda msg: None)
        job = ObjectiveEvalJob(None,
                               host=host,
                               config=cfg,
                               positions={cfg["primary"]: dict(pos, z=42.)})
        job.se = StopEvent(None)
        job.eval_run = EvalRun.create(_TMP_ROOT, "dot", dict(config=cfg))
        job.move_absolute = pos.update
        job._xyz = pos.copy
        job._exposure = lambda: 1
        job.log = lambda msg: None
        job.log_main = job.log
        job.image_captured = lambda **kwargs: CapturedImage(Image.fromarray(self.dot()))
        job._setup(cfg["primary"], dict(x_view=.19))
        self.assertEqual(pos["z"], 0)
        n = 0

        def snap(**kwargs):
            nonlocal n
            n += 1
            # Inject a moving frame into the first fixed burst after probes.
            x = 128 - round((pos["x"] - 5) * 1000) + (10 if n == 14 else 0)
            y = 128 + round((pos["y"] - 5) * 1000)
            a = self.dot(x, y, 1 + abs(pos["z"] * 1000) * .7)
            return CapturedImage(Image.fromarray(a))

        job.image_captured = snap
        job.sleep = lambda seconds: None
        # Drop one peak neighbor twice in the original center sweep.
        original = job._dot_burst

        def dropout(name, *args, **kwargs):
            if name == "grid_x1y1_z02":
                job.image_captured = lambda **kwargs: CapturedImage(
                    Image.fromarray(self.dot(0)))
            try:
                return original(name, *args, **kwargs)
            finally:
                job.image_captured = snap

        job._dot_burst = dropout
        job._step_grid(dict(x_view=.256, y_view=.256))
        job.eval_run.finish("ok")
        first = job.eval_run.captures(step="grid", sweep=True)[0]
        self.assertNotIn("crop_origin", first)
        self.assertEqual(analysis.load_image(job.eval_run.abspath(first)).shape, (256,256))
        self.assertLess(first["roi"][2], 256)
        grid = compare.analyze_run(job.eval_run.path)["grid"]
        self.assertEqual(grid["n"], 9)
        self.assertEqual(grid["sweep_retries"], 1)
        self.assertEqual(len(job.eval_run.captures(step="superseded")), 7)
        self.assertEqual(len(job.eval_run.captures(step="grid")), 72)
        self.assertEqual(grid["rejected_bursts"], 3)
        self.assertEqual(grid["excluded_bursts"], 1)
        self.assertEqual(grid["invalid_sites"], 0)
        self.assertAlmostEqual(grid["drift_um"], 0)
        self.assertGreater(grid["best_center_mtf50"], 0)
        self.assertEqual(len(job.eval_run.captures(step="center_repeat")), 8)
        self.assertEqual(len(job.eval_run.captures()),
                         sequence.plan_counts(cfg)["grid"] + 6 + 24)


class TestStationary(unittest.TestCase):

    @staticmethod
    def grid(dx=0, sigma=1):
        a = np.full((400, 400), 12, np.uint8)
        for p in range(60, 400, 90):
            cv2.line(a, (p + dx, 0), (p + dx + 4, 330), 210, 5)
            cv2.line(a, (0, p), (340, p - 4), 210, 5)
        return blur(a, sigma)

    def test_live_alignment(self):
        from uscope.objective_eval import live
        data = live.grid_frame(self.grid(), None)
        self.assertEqual(data["fit"]["energy"].size, 48)

    def test_live_taper(self):
        from uscope.objective_eval import level
        row, col = np.indices((4, 4)) - 1.5
        points = np.stack([100*col, 100*row], axis=-1)
        rotation = np.array([[.8, .6], [-.6, .8]])
        ideal = level.grid_error(points @ rotation + [350, 500])
        self.assertAlmostEqual(ideal["rms"], 0.)
        np.testing.assert_allclose(ideal["vector"], 0., atol=1e-10)
        points[..., 1] *= 1 + col*.002
        points[..., 0] *= 1 - row*.001
        distorted = level.grid_error(points)
        np.testing.assert_allclose(distorted["vector"], [.6, -.3], atol=.0001)
        self.assertGreater(distorted["rms"], 0.)
        image = self.grid()
        grid = level.measure(image, None)
        self.assertEqual(grid["kind"], "grid")
        self.assertEqual(grid["points"].shape, (4, 4, 2))
        with self.assertRaises(ValueError):
            level.measure(np.zeros_like(image), None, grid["roi"])

    def test_live_halo(self):
        from uscope.objective_eval import level
        # Translating the dot must not create an offset. Changing the edge
        # width on just one side must shift the readout in that direction.
        y, x = np.indices((300, 300))
        x, y = x-135, y-170
        r = np.hypot(x, y)
        for dx, dy in [(0, 0), (.5, 0), (0, -.5)]:
            width = 1 + (dx*x + dy*y) / np.maximum(1, r)
            image = (30 + 170/(1 + np.exp((r-75)/width))).astype(np.uint8)
            measured = level.measure(image, None)
            self.assertEqual(measured["kind"], "halo")
            np.testing.assert_allclose(measured["vector"], [2*dx, 2*dy], atol=.06)
            self.assertFalse(measured["clipped"])
        image[r < 74] = 255
        self.assertTrue(level.measure(image, None)["clipped"])

    def test_target_lock(self):
        from uscope.objective_eval import level
        grid = self.grid()
        dot = TestDot.dot()
        self.assertEqual(level.measure(grid, None, mode="Grid")["kind"], "grid")
        self.assertEqual(level.measure(dot, None, mode="Fiducial")["kind"], "halo")
        with self.assertRaises(ValueError):
            level.measure(grid, None, mode="Fiducial")
        with self.assertRaises(ValueError):
            level.measure(dot, None, mode="Grid")

    def test_tracking(self):
        self.run_tracking(stalled=False)

    def test_xy_mismatch_keeps_autofocus_running(self):
        self.run_tracking(stalled=True)

    def run_tracking(self, stalled):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from uscope.objective_eval.tracking import FiducialTracker
        session = Mock()
        host = Mock()
        session.imager_properties.auto_exposure_enabled.return_value = False
        session.motion.epsilon.return_value = dict(x=.00025, y=.00025, z=.000125)
        session.objective_config.return_value = {"um_per_pixel": 1.}
        session.usc.imager.scalar.return_value = 1.
        pos = dict(x=0., y=0., z=0.)
        session.motion_thread.pos.side_effect = pos.copy
        session.usc.imager.frame_latency.return_value = 0.
        session.usc.motion.origin.return_value = "ul"
        pending = []
        clock = [100.]
        def move(p, block=False, backlash=True, callback=None, done=None, velocity=None):
            if "z" in p:
                self.assertFalse(backlash)
            if block:
                pos.update(p)
            else:
                self.assertGreater(velocity, 0.)
                for fraction in np.linspace(0, 1, 10)[1:]:
                    point = {k: pos[k]+fraction*(v-pos[k]) for k, v in p.items()}
                    pending.append((point, callback, done))
        session.motion_thread.move_absolute.side_effect = move
        yy, xx = np.indices((256, 256))
        drift = np.array([4., -3.])
        frames = []
        tracker = FiducialTracker(session, host, 4.)
        tracker.sleep = Mock()

        def capture(**kwargs):
            clock[0] += .075
            if pending:
                point, callback, done = pending.pop(0)
                pos.update(point)
                status = session.motion_thread.motion.register_status_cb.call_args.args[0]
                status(dict(pos=pos.copy()))
                if not pending:
                    callback(None, None, None)
                    done.set()
            # A rotated camera, with best focus initially outside the sweep.
            dx, dy = drift if stalled else drift + np.array([pos["y"], -pos["x"]])*1000
            radius = np.hypot(xx - 128 - dx, yy - 128 - dy)
            focus = 9. if stalled and tracker.xy and tracker.xy.pause_reason else 6.5
            blur = 1. + .05 * (pos["z"]*1000 - focus)**2
            arr = (25 + 175/(1 + np.exp((radius-54)/blur))).astype(np.uint8)
            return SimpleNamespace(data=arr, t_arrival=clock[0])

        def report(job, data):
            if data is None:
                return
            frames.append(data)
            if len(frames) == 5:
                self.assertTrue(all(set(c.args[0]) == {"z"} for c in
                                    session.motion_thread.move_absolute.call_args_list))
                drift[:] += [14., -7.]
            if len(frames) == 24:
                tracker.finish.set()

        tracker.imager().get.side_effect = capture
        host.sample.emit.side_effect = report
        from unittest.mock import patch
        with patch("uscope.objective_eval.tracking.time.time", side_effect=lambda: clock[0]):
            tracker.run()
        self.assertTrue(tracker.succeeded(), tracker.error)
        self.assertEqual(len(frames), 24)
        moves = [c.args[0] for c in session.motion_thread.move_absolute.call_args_list]
        self.assertTrue(all("z" in p for p in moves))
        self.assertTrue(any("x" in p or "y" in p for p in moves))
        heights = [p["z"] for p in moves]
        self.assertEqual(heights[0], .004)
        self.assertGreater(max(heights), .0065)
        self.assertTrue(all(abs(z) <= .020 for z in heights))
        self.assertEqual(heights[-1], frames[-1]["focus_mm"])
        self.assertEqual({frame["direction"] for frame in frames}, {-1, 1})
        if stalled:
            self.assertIn("XY paused", tracker.xy.pause_reason)
            self.assertTrue(all(set(p) == {"z"} for p in moves[-5:]))
            self.assertAlmostEqual(heights[-1]*1000, 9., delta=.5)
            tracker.xy.observe(None, clock[0])
            tracker.xy.confirm_center(drift)
            self.assertTrue(tracker.xy.pause_reason)
            tracker.xy.confirm_center(np.zeros(2))
            self.assertIsNone(tracker.xy.pause_reason)
            return
        self.assertLessEqual(np.linalg.norm(frames[-1]["offset"]), .04*256)
        self.assertGreater(np.linalg.norm(frames[-1]["offset"]), 1.)
        self.assertAlmostEqual(frames[-1]["focus_mm"]*1000, 6.5, delta=.5)
        session.motion_thread.move_absolute.reset_mock()
        tracker.imager().get.side_effect = lambda **kw: SimpleNamespace(
            data=np.zeros((256, 256), np.uint8))
        tracker.reset()
        tracker.run()
        self.assertIn("fiducial", tracker.error)
        session.motion_thread.move_absolute.assert_not_called()

    def test_tracking_refocus_after_adjustment(self):
        from unittest.mock import Mock
        from uscope.objective_eval.tracking import FiducialTracker
        for shift in (-.028, .028, -2.4, 2.4):
            job = FiducialTracker(Mock(), Mock(), 6., travel_um=3000.)
            job.se = Mock()
            job.eps = {"z": .000125}
            job.origin = {"z": 0.}
            job.z = 0.
            job.latency = .2
            job.center_band = 10
            readings, moves = [], []
            target = 0.

            def direct(z):
                self.assertLessEqual(abs(z), 3.)
                job.z = z

            def sweep(end, frames):
                moves.append(end)
                self.assertLess(len(moves), 55, moves)
                trace = []
                # 13 fps. No dot is recognizable far from focus.
                count = max(4, round(13*abs(end-job.z)/job.scan_rate))
                for z in np.linspace(job.z, end, count):
                    t = len(frames)
                    trace.append((t, z))
                    if abs(z-target) > (.011 if abs(shift) > 1 else .045):
                        frames.append((t, dict(missing=True)))
                    else:
                        frames.append((t, dict(sharpness=1/(1+((z-target)/.005)**2),
                                               offset=np.zeros(2), vector=np.zeros(2), width=1.)))
                direct(end)
                return trace

            def report(_, reading):
                nonlocal target
                if reading is None:
                    return
                readings.append(reading)
                if len(readings) == 1:
                    target = shift
                elif abs(reading["focus_mm"]-shift) < .001:
                    job.finish.set()

            job.direct_z = direct
            job.sweep = sweep
            job.host.sample.emit.side_effect = report
            job.follow(0., .006)
            self.assertAlmostEqual(readings[-1]["focus_mm"], shift, delta=.001)
            self.assertEqual(job.z, readings[-1]["focus_mm"])

    def test_continuous_focus_feedback(self):
        from unittest.mock import Mock
        from uscope.objective_eval.tracking import FiducialTracker
        job = FiducialTracker(Mock(), Mock(), 6., travel_um=2000.)
        job.se = Mock()
        job.eps = {"z": .000125}
        job.origin = {"z": 0.}
        job.z = 0.
        job.latency = .2
        job.center_band = 10
        moves, centers = [], []

        def measure(end):
            moves.append(end)
            i = len(moves)
            target = i*.0005
            start, job.z = job.z, end
            if i == 21:
                job.finish.set()
            return [(z, dict(sharpness=1/(1+((z-target)/.005)**2),
                             offset=np.zeros(2), vector=np.zeros(2), width=1.))
                    for z in np.linspace(start, end, 25)]

        job.measure_pass = measure
        job.direct_z = Mock()
        job.host.sample.emit.side_effect = lambda _, r: centers.append(r and r["focus_mm"])
        job.follow(0., .006)
        self.assertEqual(len(centers), 20)
        np.testing.assert_allclose(centers[2:], np.arange(3, 21)*.0005, atol=.0005)
        self.assertGreater(moves[-1]-moves[0], .008)
        self.assertGreater(moves[-2]-moves[1], .008)

    def test_tracking_continues_when_dot_disappears(self):
        from unittest.mock import Mock
        from uscope.objective_eval.tracking import FiducialTracker
        job = FiducialTracker(Mock(), Mock(), 6., travel_um=2000.)
        job.se = Mock()
        job.eps = {"z": .000125}
        job.origin = {"z": 0.}
        job.z = 0.
        moves = []

        def measure(end):
            moves.append(end)
            job.z = end
            if len(moves) == 20:
                job.finish.set()
            return [(end, dict(missing=True))]

        job.measure_pass = measure
        job.follow(0., .006)
        np.testing.assert_allclose(np.abs(moves[-6:]), 2.)
        np.testing.assert_allclose(np.abs(np.diff(moves[-6:])), 4.)
        self.assertTrue(all(c.args[1] is None for c in job.host.sample.emit.call_args_list))

    def test_sweep_peak(self):
        from uscope.objective_eval.tracking import pass_samples, sweep_peak
        trace = [(0., .003), (1., .001), (2., -.001), (3., -.003)]
        frames = [(t, dict(sharpness=10-(t-1.6)**2, offset=np.zeros(2),
                           width=1., vector=np.array([t, -t])))
                  for t in np.arange(-1., 4., .5)]
        samples = pass_samples(trace, frames)
        self.assertEqual(len(samples), 7)
        result, direction = sweep_peak(samples)
        self.assertEqual(direction, 0)
        self.assertAlmostEqual(result["focus_mm"], -.0002)
        np.testing.assert_allclose(result["vector"], [1.6, -1.6])
        self.assertEqual(sweep_peak(samples[3:]), (None, 1))
        with self.assertRaisesRegex(ValueError, "Too few"):
            sweep_peak(samples[:2])

    def test_sweep_camera_failure(self):
        from unittest.mock import Mock
        from uscope.objective_eval.tracking import FiducialTracker
        job = FiducialTracker(Mock(), Mock(), 6.)
        job.se = Mock()
        job.origin = {"z": 0.}
        job.z = .006
        job.sample = Mock(side_effect=ValueError("lost dot"))
        mt = job.session.motion_thread
        with self.assertRaisesRegex(ValueError, "lost dot"):
            job.sweep(-.006, [])
        mt.halt_move.assert_called_once_with(block=True)
        mt.motion.unregister_status_cb.assert_called_once_with(
            mt.motion.register_status_cb.call_args.args[0])
        mt.move_absolute.assert_called_once()
        with self.assertRaisesRegex(ValueError, "travel limit"):
            job.sweep(-.021, [])
        mt.move_absolute.assert_called_once()

    def test_xy_velocity(self):
        from uscope.objective_eval.tracking import XYController
        xy = XYController(dict(x=1., y=2.), dict(x=.00125, y=.00125),
                          80, .08, np.diag([-5000., 5000.]))
        for i in range(20):
            xy.observe(np.array([60., -15.]), i*.075)
            self.assertEqual(xy.command(.75), {})
        for i in range(20, 42):
            before = xy.velocity.copy()
            xy.observe(np.array([130., -75.]), i*.075)
            self.assertLessEqual(np.linalg.norm(xy.velocity-before), .006*.075+1e-10)
            self.assertLessEqual(np.linalg.norm(xy.velocity), .0040001)
        move = xy.command(.75)
        self.assertGreater(move["x"], 1.)
        self.assertGreater(move["y"], 2.)
        self.assertLessEqual(move["x"], 1.00375)
        self.assertEqual(xy.command(10.), {})
        xy.observe(None, 3.2)
        self.assertEqual(xy.command(.75), {})

    def test_tracking_limits(self):
        from unittest.mock import Mock
        from uscope.objective_eval.tracking import FiducialTracker, XYController
        job = FiducialTracker(Mock(), Mock(), 4.)
        job.origin = dict(x=1., y=2., z=-45.)
        job.se = Mock()
        with self.assertRaisesRegex(ValueError, "travel limit"):
            job.direct_z(-44.979)
        job.session.motion_thread.move_absolute.assert_not_called()
        xy = XYController(job.origin, dict(x=.001, y=.001), 10, .08, -np.eye(2)*1000)
        xy.position[0] += .08
        for i in range(12):
            xy.observe(np.array([100., 0.]), i*.1)
        with self.assertRaisesRegex(ValueError, "travel limit"):
            xy.command(.75)

    def test_geometry(self):
        f = lattice.measure(self.grid())
        np.testing.assert_allclose(f["pitch"], 90, atol=.3)
        self.assertAlmostEqual(f["angle"], 90, delta=.15)
        self.assertIsNone(lattice.measure(np.zeros((200, 200), np.uint8)))
        self.assertIsNone(lattice.measure(self.grid()[:250]))
        self.assertEqual(
            lattice.burst([f, f, lattice.measure(self.grid(7))], 5)["reason"],
            "motion")
        self.assertEqual(lattice.burst([f, None, f], 5)["reason"], "grid lost")

    def test_plan(self):
        cfg = sequence.stationary_preset(.42, 1.25)
        self.assertEqual(sequence.plan_counts(cfg), {"stationary": 52})
        for override in [
                dict(steps=["grid"]),
                dict(autofocus=True),
                dict(dot_mode=True),
                dict(z_step_um=20)
        ]:
            with self.assertRaises(ValueError):
                sequence.normalize_config(dict(cfg, **override))

    def test_stack(self):
        from PIL import Image
        from uscope.imager.image_sequence import CapturedImage
        from uscope.objective_eval.job import ObjectiveEvalJob
        from uscope.microscope import StopEvent
        from uscope.scripting import HeadlessScriptHost
        cfg = dict(sequence.stationary_preset(.42), z_step_um=1, z_range_um=3)
        pos = dict(x=5., y=5., z=0.)
        host = HeadlessScriptHost(log_fn=lambda msg: None)
        job = ObjectiveEvalJob(None, host=host, config=cfg)
        job.se = StopEvent(None)
        job.eval_run = EvalRun.create(_TMP_ROOT, "stationary",
                                      dict(config=cfg))

        def move(p):
            self.assertEqual(set(p), {"z"})
            pos.update(p)

        job.move_absolute = move
        job._xyz = pos.copy
        job.sleep = lambda t: None
        job.log_main = lambda msg: None

        def snap(**kwargs):
            img = self.grid(dx=7 if len(job.eval_run.manifest["captures"]) == 1
                            and host.shift else 0,
                            sigma=1 + abs(pos["z"] * 1000) * .5)
            host.shift = False if pos["z"] else True
            return CapturedImage(Image.fromarray(img))

        job.image_captured = snap
        job._stationary()
        job._return_origin()
        self.assertEqual(pos["z"], 0.)
        report = job.eval_run.manifest["results"]["stationary"]
        self.assertEqual(len(job.eval_run.captures(step="stationary")), 24)
        self.assertIsNone(report["reason"])
        self.assertEqual(len(report["arms"]), 48)
        self.assertAlmostEqual(report["focus_um"], 0, places=4)
        self.assertEqual(report, compare.analyze_stationary(job.eval_run))


class TestScale(unittest.TestCase):

    def test_ruler(self):
        from uscope.objective_eval import scale
        a = np.zeros((360, 480), np.uint8)
        for p in range(20, 480, 36):
            cv2.line(a, (p, 0), (p + 6, 359), 160, 7)
        for g, axis in ((a, "x"), (a.T, "y")):
            fit = scale.ruler(g, axis)
            self.assertAlmostEqual(fit["pitch_px"], 36, delta=.05)
        self.assertIsNone(scale.ruler(a, "y"))
        self.assertIsNone(scale.ruler(TestStationary.grid(), "x"))
        self.assertIsNone(scale.ruler(a[:, :230], "x"))

    def test_evidence(self):
        from uscope.objective_eval import scale
        groups = dict(ruler_x=[dict(um_per_pixel=.25)] * 12,
                      ruler_y=[dict(um_per_pixel=.251)],
                      grid=[dict(pitch_px=[200., 199.])],
                      dot70=[dict(um_per_pixel=.25)])
        r = scale.combine(groups)
        self.assertAlmostEqual(r["checked_um_per_pixel"], .2505)
        np.testing.assert_allclose(r["inferred_grid_pitch_um"], 50, atol=.06)
        for change in [
                dict(dot70=[None]),
                dict(dot150=[dict(um_per_pixel=.26)]),
                dict(ruler_y=[]),
                dict(ruler_x=[dict(um_per_pixel=.26)]),
                dict(grid=[dict(pitch_px=[200., 175.])])
        ]:
            r = scale.combine(dict(groups, **change))
            self.assertTrue(r["warnings"])
            self.assertNotIn("checked_um_per_pixel", r)


class TestSequence(unittest.TestCase):

    def test_normalize(self):
        c = sequence.normalize_config({"grid_n": "2", "steps": ["grid"]})
        self.assertEqual(c["grid_n"], 2)
        self.assertEqual(c["steps"], ["grid"])
        self.assertEqual(c["center_n"], sequence.DEFAULT_CONFIG["center_n"])
        with self.assertRaises(ValueError):
            sequence.normalize_config({"z_step_um": 0})
        with self.assertRaises(ValueError):
            sequence.normalize_config({"sweep_crop": 2})

    def test_grid(self):
        g = sequence.grid_positions(3, 0.8)
        self.assertEqual(len(g), 9)
        self.assertEqual(g[0], (0, 0, -0.8, -0.8))
        self.assertEqual(g[4], (1, 1, 0.0, 0.0))
        self.assertEqual(g[8], (2, 2, 0.8, 0.8))
        self.assertEqual(sequence.grid_positions(1, 0.8), [(0, 0, 0.0, 0.0)])
        self.assertEqual(sequence.stage_offset_mm(0.5, -1.0, 2.0, 1.5),
                         (0.5, -0.75))

    def test_z_list(self):
        zs = sequence.z_list(1.0, 10.0, 5.0)
        self.assertEqual(len(zs), 5)
        self.assertAlmostEqual(zs[0], 0.99)
        self.assertAlmostEqual(zs[2], 1.0)
        self.assertEqual(sequence.z_list(1.0, 0.0, 5.0), [1.0])

    def test_crop_and_expected(self):
        self.assertEqual(sequence.expected_feature_px(0.5, -0.5, 400, 200),
                         (300.0, 50.0))
        self.assertEqual(sequence.crop_rect(300, 50, 400, 200, 0.5),
                         (200, 0, 200, 100))
        self.assertEqual(sequence.crop_rect(390, 190, 400, 200, 0.5),
                         (200, 100, 200, 100))
        self.assertEqual(sequence.crop_rect(0, 0, 400, 200, 1.0),
                         (0, 0, 400, 200))

    def test_defaults_from_na(self):
        rng, step = sequence.default_z_sweep(0.14)
        dof = sequence.depth_of_field_um(0.14)
        self.assertAlmostEqual(dof, 28.06, delta=0.1)
        self.assertAlmostEqual(rng, 56, delta=1)
        self.assertAlmostEqual(step, 5.6, delta=0.1)
        self.assertEqual(sequence.default_z_sweep(None),
                         (sequence.DEFAULT_CONFIG["z_range_um"],
                          sequence.DEFAULT_CONFIG["z_step_um"]))

    def test_plan_counts(self):
        counts = sequence.plan_counts({
            "grid_n": 2,
            "z_range_um": 10,
            "z_step_um": 5,
            "center_n": 2,
            "clear_n": 1
        })
        self.assertEqual(counts, {"center": 2, "grid": 4 * 6, "clear": 1})


class TestRun(unittest.TestCase):

    def test_create_load(self):
        root = tempfile.mkdtemp(dir=_TMP_ROOT)
        run = EvalRun.create(root, "Mitutoyo 5x / Apo",
                             {"objective": {
                                 "label": "Mitutoyo 5x / Apo"
                             }})
        self.assertTrue(run.path.endswith("_mitutoyo_5x_apo"))
        rec = run.add_capture("a",
                              array=np.zeros((10, 20, 3), np.uint8),
                              step="center")
        self.assertEqual(rec["fn"], "images/a.png")
        self.assertTrue(os.path.exists(run.abspath(rec)))
        run.add_capture("b", array=np.zeros((10, 20), np.uint16), step="grid")
        run.set_result("x", 1)
        run.finish("ok", seconds=1.5)
        self.assertRegex(run.manifest["run_id"],
                         r"^\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_objective-eval_")
        run.log("hello")
        with open(run.log_fn) as f:
            self.assertRegex(f.read(),
                             r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} hello\n$")
        again = EvalRun.load(run.path)
        self.assertEqual(len(again.captures(step="center")), 1)
        self.assertEqual(again.manifest["status"], "ok")
        self.assertEqual(again.manifest["results"]["x"], 1)
        self.assertEqual(again.label(), "Mitutoyo 5x / Apo")
        self.assertEqual(list_runs(root), [run.path])
        arr = analysis.load_image(run.abspath("images/b.png"))
        self.assertEqual(arr.dtype, np.uint16)
        # Second run with the same label and second doesn't collide
        run2 = EvalRun.create(root, "Mitutoyo 5x / Apo")
        self.assertNotEqual(run2.path, run.path)
        self.assertEqual(slug(""), "objective")
        self.assertEqual(slug("20x OBJ-035 dot3"), "20x_obj-035_dot3")
        self.assertEqual(slug("OBJ_041 vs OBJ-021"), "obj-041_vs_obj-021")

    def test_identity_and_summary(self):
        ident = objective_identity({
            "label": "x",
            "na": "0.2"
        }, {
            "name": "5X",
            "na": 0.14,
            "magnification": 5
        })
        self.assertEqual(ident["na"], 0.2)
        self.assertEqual(ident["magnification"], 5.0)
        self.assertEqual(ident["pyuscope"]["name"], "5X")
        s = grid_summary({
            "a": {
                "field": [0, 0],
                "best_dz_um": 1.0
            },
            "b": {
                "field": [0.8, 0.8],
                "best_dz_um": 5.0
            },
            "c": {
                "field": [-0.8, 0.8],
                "best_dz_um": 3.0
            },
            "d": {
                "field": [0.8, 0],
                "best_dz_um": 2.0
            },
        })
        self.assertEqual(s["center_vs_corners_um"], 3.0)
        self.assertEqual(s["spread_um"], 4.0)


class TestJob(unittest.TestCase):
    """The capture job end to end on the mock microscope"""
    session = None

    @classmethod
    def setUpClass(cls):
        from uscope.session import HeadlessSession
        cls.session = HeadlessSession(microscope_name="mock-grbl")

    @classmethod
    def tearDownClass(cls):
        if cls.session:
            cls.session.shutdown()

    def run_job(self, config, **kwargs):
        from uscope.scripting import HeadlessScriptHost
        from uscope.objective_eval.job import ObjectiveEvalJob
        logs = []
        host = HeadlessScriptHost(log_fn=logs.append, assume_yes=True)
        metrics = []
        host.metric = metrics.append
        root = tempfile.mkdtemp(dir=_TMP_ROOT)
        job = ObjectiveEvalJob(self.session,
                               host=host,
                               config=config,
                               objective={
                                   "label": "Mock 5x",
                                   "na": 0.14
                               },
                               positions={
                                   "div_0p01mm": {
                                       "x": 10.0,
                                       "y": 10.0
                                   },
                                   "div_0p1mm": {
                                       "x": 5.0,
                                       "y": 10.0
                                   }
                               },
                               root=root,
                               **kwargs)
        job.start()
        self.assertTrue(host.done_event.wait(120), "job did not finish")
        job.join(timeout=5)
        return job, logs, metrics

    def test_full(self):
        config = {
            "unprocessed": False,
            "center_n": 2,
            "grid_n": 2,
            "z_range_um": 10.0,
            "z_step_um": 5.0,
            "clear_n": 1,
            "sweep_crop": 0.5,
            # Mock camera image doesn't change with Z: autofocus can't succeed
            "autofocus": False,
        }
        job, logs, metrics = self.run_job(config)
        self.assertTrue(job.succeeded(), (job.result_message, logs))
        run = EvalRun.load(job.eval_run.path)
        m = run.manifest
        self.assertEqual(m["status"], "ok")
        self.assertTrue(os.path.isfile(run.abspath("report.pdf")))
        self.assertTrue(os.path.isfile(run.abspath("report.json")))
        self.assertEqual(m["microscope"]["model"], self.session.microscope.model())
        self.assertEqual(m["microscope"]["serial"], self.session.microscope.serial())
        self.assertEqual(m["objective"]["label"], "Mock 5x")
        self.assertEqual(m["objective"]["na"], 0.14)
        self.assertIn("z0", m)
        self.assertEqual(len(run.captures(step="center")), 2)
        self.assertEqual(len(run.captures(step="targets")), 1)
        fixed = [r for r in run.captures(step="grid") if not r.get("sweep")]
        self.assertEqual(len(fixed), 4)
        sweep = run.captures(step="grid", sweep=True)
        self.assertEqual(len(sweep), 4 * 5)
        self.assertEqual(len(run.captures(step="clear")), 1)
        for rec in m["captures"]:
            self.assertTrue(os.path.exists(run.abspath(rec)), rec)
            self.assertIn("pos", rec)
            self.assertIn("focus_score_norm", rec)
        # Sweep frames are crops
        w, _h = m["imager"]["width"], m["imager"]["height"]
        arr = analysis.load_image(run.abspath(sweep[0]))
        self.assertEqual(arr.shape[1], sweep[0]["roi"][2])
        self.assertLess(arr.shape[1], w)
        self.assertEqual(len(m["results"]["grid"]), 4)
        self.assertTrue(any(d.get("type") == "grid" for d in metrics))
        # Stage is back where it started
        pos = self.session.motion_thread.get_pos_cache()
        self.assertAlmostEqual(pos["x"], m["origin"]["x"], delta=0.01)
        # Post processing runs on it
        a = compare.analyze_run(run.path)
        self.assertEqual(a["label"], "Mock 5x")
        self.assertEqual(a["grid"]["n"], 4)
        self.assertIsNotNone(a["clear"])
        self.assertIsNotNone(a["center"])
        rows = compare.compare([a, a])
        text = compare.format_table(rows, ["a", "b"])
        self.assertIn("MTF50", text)
        self.assertIn("x0y0", compare.format_field_table(a))
        # Cached
        self.assertTrue(os.path.exists(os.path.join(run.path,
                                                    "analysis.json")))
        self.assertEqual(compare.analyze_run(run.path)["label"], "Mock 5x")

    def test_autofocus_flat(self):
        # Flat mock image: autofocus refuses rather than picking an endpoint
        job, _logs, _metrics = self.run_job({"center_n": 1})
        self.assertFalse(job.succeeded())
        self.assertIn("flat focus sweep", job.result_message)
        self.assertTrue(os.path.isfile(job.eval_run.abspath("report.pdf")))
        self.assertEqual(
            EvalRun.load(job.eval_run.path).manifest["status"], "failed")

    def test_missing_primary(self):
        job, logs, _metrics = self.run_job({"primary": "fiducial_0p15mm"})
        self.assertFalse(job.succeeded())
        self.assertTrue(any("no saved XY" in l for l in logs), logs)

    def test_stop(self):
        from uscope.scripting import HeadlessScriptHost
        from uscope.objective_eval.job import ObjectiveEvalJob
        host = HeadlessScriptHost(log_fn=lambda s: None, assume_yes=True)
        root = tempfile.mkdtemp(dir=_TMP_ROOT)
        job = ObjectiveEvalJob(
            self.session,
            host=host,
            config={
                "grid_n": 3,
                "z_range_um": 100,
                "z_step_um": 2,
                "autofocus": False,
            },
            objective={"label": "stop"},
            positions={"div_0p01mm": {
                "x": 10.0,
                "y": 10.0
            }},
            root=root)
        job.start()
        # Let it get going, then abort
        for _ in range(200):
            if job.eval_run is not None and len(
                    job.eval_run.manifest["captures"]) >= 3:
                break
            threading.Event().wait(0.05)
        job.shutdown()
        self.assertTrue(host.done_event.wait(60))
        job.join(timeout=5)
        self.assertFalse(job.succeeded())
        self.assertEqual(
            EvalRun.load(job.eval_run.path).manifest["status"], "aborted")


if __name__ == "__main__":
    unittest.main()
