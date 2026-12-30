"""Unattended workflow with real session folders and a disposable store."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from uscope.cal import flat_target, target
from uscope.cal.analysis.flat_check import dirty_sites
from uscope.cal.automatic import AutoCalibrationJob, review_reason
from uscope.cal.base import Result
from uscope.cal.store import CalEntry, CalStore
from uscope.microscope import MicroscopeStop
from uscope.objective_eval import suite
from uscope.scripting import ScriptHost


class TestScreen(unittest.TestCase):
    def test_incomplete_response(self):
        result = Result("exposure_linearity",
                        stats={"n_ceiling_frames": [3, 1, 2]})
        self.assertIn("ceiling", review_reason(result))
        result.stats["n_ceiling_frames"][1] = 2
        self.assertIsNone(review_reason(result))

    def test_checked_rulers(self):
        from uscope.cal.automatic import ruler_scale
        stage = Result("scale", values=dict(um_per_pixel_native=.124,
                                            um_per_pixel=.248),
                       entries=[CalEntry("optics.objective_um_per_pixel", .124,
                                         scope={"objective": "20x"})])
        imager = dict(capture_mode="raw", stored_wh=[5440, 3648],
                      native_width=5440, native_height=3648)
        manifest = dict(imager=imager, status="ok", objective=dict(label="20x"))
        names = ("ruler_x", "ruler_y", "dot70", "dot150")
        check = dict(checked_um_per_pixel=.1224, ruler_um_per_pixel=[.1223, .1225],
                     samples={k: dict(endpoint=False) for k in names},
                     targets={k: dict(n=3) for k in names})
        r = ruler_scale(stage, manifest, check)
        self.assertAlmostEqual(r.values["um_per_pixel"], .2448)
        self.assertEqual(r.entries[0].value, .1224)
        self.assertEqual(stage.entries[0].value, .124)
        self.assertFalse(ruler_scale(stage, manifest, dict(
            check, checked_um_per_pixel=.15)).applicable())
        imager["crop"] = {"top": 20}
        self.assertIsNone(ruler_scale(stage, manifest, check))
        imager["crop"] = None
        check["samples"]["ruler_y"]["endpoint"] = True
        self.assertIsNone(ruler_scale(stage, manifest, check))

    def test_native_dot_sweep_storage(self):
        from uscope.objective_eval.job import ObjectiveEvalJob
        y, x = np.indices((256, 384))
        frame = np.where((x-192)**2 + (y-128)**2 < 50**2, 180, 30).astype(np.uint8)
        job = Mock(config=dict(unprocessed=True, sweep_crop=.5,
                               motion_limit_px=5, store_sweep_roi=True),
                   z0=0., _frames_done=0)
        job._xyz.return_value = {"z": 0.}
        job._frame.return_value = (object(), frame)
        roi = (96, 64, 192, 128)
        for region in (roi, None):
            ObjectiveEvalJob._dot_triplet(job, "site", "grid", region, 0, {})
            saved = job.eval_run.add_capture.call_args.kwargs
            if region:
                self.assertEqual(saved["crop_origin"], [96, 64])
                np.testing.assert_array_equal(saved["array"], frame[64:192, 96:288])
            else:
                self.assertIn("captured", saved)
                self.assertNotIn("crop_origin", saved)

    def test_scale_approach_and_cleanup(self):
        from uscope.cal.calibrations.scale import ScaleCal
        from uscope.cal.context import CalContext
        cal = ScaleCal()
        plugin = Mock()
        plugin.get_objective_config.return_value = dict(x_view=.38)
        plugin.pos.return_value = dict(x=0., y=0.)
        ctx = CalContext(plugin=plugin, microscope=SimpleNamespace(),
                         options=dict(scale=dict(all_sites=False,
                                                 matched_approach=True)))
        ds = Mock(manifest=dict(captures=[]))
        with patch.object(cal, "_n_moves", return_value=2):
            cal.collect(ctx, ds)
        xs = [c.args[0]["x"] for c in plugin.move_absolute.call_args_list
              if "x" in c.args[0]]
        np.testing.assert_allclose(xs, [-.157, -.057, .057, .157, .057, -.057, 0])
        self.assertEqual(plugin.backlash_enable.call_count, 2)
        plugin.move_absolute.side_effect = MicroscopeStop
        with self.assertRaises(MicroscopeStop):
            cal.collect(ctx, ds)
        self.assertEqual(plugin.backlash_enable.call_count, 3)

    def test_settle_needs_stable_tail_on_every_repeat(self):
        from PIL import Image
        from uscope.cal.calibrations.settle import SettleCal
        cal = SettleCal()
        ds = Mock(manifest=dict(params=dict(axes="z", repeats=2)))
        ds.captures.return_value = [
            dict(axis="z", repeat=i, t=t)
            for i in range(2) for t in (.1, .4, .7)]
        with patch.object(cal, "_plot"), patch.object(Image, "open"), patch(
                "uscope.cal.calibrations.settle.focus_score") as score:
            score.side_effect = [1, 2, 2, 1, 1.5, 2]
            result = cal.analyze(ds)
            self.assertFalse(result.ok)
            self.assertFalse(result.entries)
            score.side_effect = [1, 2, 2, 1, 2.01, 2]
            result = cal.analyze(ds)
            self.assertTrue(result.ok)
            self.assertEqual(result.values["z_s"], .4)

    def test_reject_moving_dirt_keep_sensor_pattern(self):
        model = np.tile(np.linspace(.1, 1, 100), (100, 1))
        model[50:60, 60:70] *= .3
        fields = [model * i for i in range(95, 104)]
        fields[1][60:70, 30:40] *= .4
        fields[5] *= .3
        fields[7][41, 55] = 0
        self.assertEqual(dirty_sites(fields), [1, 5])
        self.assertEqual(dirty_sites([model * 0] * 6), list(range(6)))

    def test_reverse_focus_sweep(self):
        from uscope.cal.analysis.fitting import peak_quadratic
        x = np.arange(-6, 7) * .002 - 45
        y = 1 - ((x + 45.0004) * 10)**2
        for direction in (1, -1):
            peak, _ = peak_quadratic(x[::direction], y[::direction])
            self.assertAlmostEqual(peak, -45.0004)

    def test_zero_backlash(self):
        from uscope.cal.calibrations.backlash_xy import BacklashXYCal
        points = {i: (5 + 2.5 * i, 10) for i in range(6)}
        self.assertEqual(BacklashXYCal._fit(2.5, points)[-1], 0)

    def test_median_pair(self):
        from uscope.cal.analysis.illumination import stack_median
        a = np.array([[65535, 500]], dtype=np.uint16)
        b = np.array([[65534, 700]], dtype=np.uint16)
        np.testing.assert_equal(stack_median([a, b]), [[65534.5, 600.]])

    def test_temporal_average(self):
        from PIL import Image
        from uscope.cal.calibrations.exposure_linearity import average_exposure
        from uscope.imager.image_sequence import CapturedImage
        ctx = Mock()
        for dtype in (np.uint8, np.uint16):
            def cap(value):
                a = np.full((8, 8, 3), value, dtype=dtype)
                return CapturedImage(Image.fromarray(a.astype(np.uint8)),
                                     data=a if dtype == np.uint16 else None)

            high = np.iinfo(dtype).max
            first = cap(high)
            ctx.image_captured.return_value = cap(high - 10)
            out = average_exposure(ctx, first, 2)
            if dtype == np.uint16:
                self.assertEqual(out.data[0, 0, 0], high - 5)
                self.assertEqual(first.data[0, 0, 0], high)
            else:
                self.assertEqual(out.image.getpixel((0, 0))[0], high - 5)
                self.assertEqual(first.image.getpixel((0, 0))[0], high)

    def test_review(self):
        self.assertTrue(review_reason(Result("white_balance",
                                             extra=dict(warning="WB"))))
        self.assertTrue(review_reason(Result("backlash_z",
                                             stats=dict(boundary_peaks=1))))
        self.assertTrue(review_reason(Result("backlash_z",
                                             values=dict(compensation=1),
                                             stats=dict(approach=-1))))
        self.assertTrue(review_reason(Result("flat_field")))
        self.assertTrue(review_reason(Result("settle", stats={"x": [1]})))
        axis = dict(um_per_pix=.2, n=10, std=.001)
        scale = Result("scale", stats=dict(x=axis, y=dict(axis)))
        self.assertIsNone(review_reason(scale))
        scale.values["fiducial_diameters"] = [dict(error_pct=-53)]
        self.assertTrue(review_reason(scale))
        scale.values.clear()
        self.assertTrue(review_reason(Result("backlash_xy", stats={
            "x": dict(slope=1.), "y": dict(slope=.41)})))
        motion = dict(x=dict(x_view_mm=.249), y=dict(x_view_mm=.363))
        scan = Result("pushbroom", values={"imager.pushbroom": dict(motion=motion)})
        self.assertTrue(review_reason(scan))
        motion["x"]["x_view_mm"] = .36
        self.assertIsNone(review_reason(scan))
        profile = scan.values["imager.pushbroom"]
        profile["sensor"] = {"kind": "inconclusive"}
        self.assertTrue(review_reason(scan))
        profile["sensor"]["kind"] = "rolling"
        self.assertIsNone(review_reason(scan))
        scan.values["imager.pushbroom"]["x_view"] = .5
        self.assertTrue(review_reason(scan))
        scale.stats["y"]["um_per_pix"] = .24
        self.assertTrue(review_reason(scale))


class TestAutomatic(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = CalStore(str(self.root / "calibration.j5"))
        self.scope = SimpleNamespace(model=lambda: "mock", serial=lambda: "1",
                                     cal_store=self.store)
        self.session = Mock(microscope=self.scope)
        self.start = dict(x=50., y=42., z=-2.)
        self.moves = []
        self.tests = []
        self.host = Mock(spec=ScriptHost)
        self.job = AutoCalibrationJob(self.session, host=self.host,
                                      path=self.root / "run")
        self.job.check_running = Mock()
        here = self.start.copy()
        self.job.pos = here.copy

        def move(pos):
            self.moves.append(pos)
            here.update(pos)

        self.job.move_absolute = move
        self.job.get_active_objective = lambda: "20x"
        self.job.imager_get_disp_properties = lambda: {}
        self.job.imager_get_auto_exposure = lambda: False
        self.job.imager_get_exposure = lambda: 100
        self.job.get_objective_config = lambda: dict(na=.42, magnification=20)
        self.job.imager_set_exposure = Mock()
        self.job.imager_set_auto_exposure = Mock()
        report = patch("uscope.cal.automatic.write_report")
        report.start()
        self.addCleanup(report.stop)

    def white(self):
        flat_target.set_corner(self.store, "lower_left", dict(x=1, y=2))
        flat_target.set_corner(self.store, "upper_right", dict(x=5, y=6))

    def simulate(self, name):
        self.tests.append(name)
        result = Result(name)
        if name == "white_balance":
            result.entries = [CalEntry(key="imager.white_balance",
                                       value={"gains": [1, 1, 1]})]
        if name == "exposure_linearity":
            raise ValueError("bad exposure")
        if name == "scale":
            result.ok = False
        if name == "flat_field":
            result.values = dict(shading_check=dict(after_pct=1.))
        self.job.cal.results[name] = result
        return result

    def run_fake(self):
        self.job.test = lambda n: self.job.measure(n, lambda: self.simulate(n))
        self.job.run_job()
        return json.loads((self.job.path / "summary.json").read_text())

    def test_only(self):
        self.white()
        before = Path(self.store.path).read_bytes()
        summary = self.run_fake()
        self.assertEqual(Path(self.store.path).read_bytes(), before)
        self.assertEqual(summary["results"]["exposure_linearity"]["state"],
                         "failed")
        self.assertIn("usable_area", self.tests)
        self.assertEqual(summary["results"]["objective_eval"]["state"],
                         "skipped")
        self.assertEqual(self.moves[0], dict(x=3, y=4))
        self.assertEqual(self.moves[-1], dict(x=50, y=42))

    def test_update(self):
        self.white()
        self.job.update = True
        summary = self.run_fake()
        self.assertEqual(summary["results"]["white_balance"]["applied"],
                         ["imager.white_balance"])
        self.store.load()
        self.assertEqual(self.store.get("imager.white_balance", {}).value,
                         {"gains": [1, 1, 1]})

    def test_independent_target_heights(self):
        self.white()
        flat_target.set_focus(self.store, "20x", -1.)
        self.store.load()
        self.assertIsNone(flat_target.focus_z(self.store, "5x"))
        target.set_positions(self.store, "MR400", {
            suite.DOT: dict(x=30., y=50., z=-4.)})
        self.job.characterize = lambda: Result("objective_eval")
        summary = self.run_fake()
        self.assertEqual(summary["white_balance_site"], dict(x=3, y=4, z=-1.))
        self.assertEqual(self.moves, [
            dict(z=-1.), dict(x=3, y=4), dict(x=30, y=50), dict(z=-4.),
            dict(z=-2.), dict(x=50, y=42)])

    def test_retracted_start_clears_both_targets(self):
        self.white()
        flat_target.set_focus(self.store, "20x", -4.)
        target.set_positions(self.store, "MR400", {
            suite.DOT: dict(x=30., y=50., z=-5.)})
        self.job.characterize = lambda: Result("objective_eval")
        self.run_fake()
        self.assertEqual(self.moves, [
            dict(x=3, y=4), dict(z=-4.), dict(z=-2.),
            dict(x=30, y=50), dict(z=-5.), dict(z=-2.), dict(x=50, y=42)])

    def test_xy_only_slide_after_lower_white_target(self):
        self.white()
        flat_target.set_focus(self.store, "20x", -4.)
        target.set_positions(self.store, "MR400", {
            suite.BIG: dict(x=30., y=50.)})
        self.job.characterize = lambda: Result("objective_eval")
        self.run_fake()
        self.assertEqual(self.moves, [
            dict(x=3, y=4), dict(z=-4.), dict(z=-2.),
            dict(x=30, y=50), dict(x=50, y=42)])

    def test_z_teach(self):
        self.white()
        flat_target.set_corner(self.store, "lower_left", dict(x=1, y=2, z=-5),
                               objective="20x")
        self.assertEqual(flat_target.focus_z(self.store, "20x"), -5)
        self.assertEqual(flat_target.center(self.store), dict(x=3, y=4))
        with self.assertRaises(ValueError):
            flat_target.set_focus(self.store, "20x", float("nan"))
        flat_target.set_corner(self.store, "upper_right", None)
        self.assertIsNone(flat_target.focus_z(self.store, "20x"))

    def screen_grid(self, rejected, insufficient=False):
        self.white()
        self.job.update = True
        real = self.simulate

        def grid(name):
            result = real(name)
            if name == "flat_field":
                result.values.update(rejected=rejected, too_few_clean=insufficient)
                result.ok = not insufficient
                ds = self.job.cal.datasets[name] = Mock()
                ds.captures.return_value = [
                    dict(fn="near", pos=dict(x=3.1, y=4)),
                    dict(fn="far", pos=dict(x=4, y=4)),
                ]
            return result

        self.simulate = grid
        return self.run_fake()

    def test_even_grid_uses_observed_site(self):
        summary = self.screen_grid([])
        self.assertEqual(summary["white_balance_site"], dict(x=3.1, y=4))
        self.assertIn(summary["white_balance_site"], self.moves)

    def test_skip_dirty_site(self):
        summary = self.screen_grid(["near"])
        self.assertEqual(summary["white_balance_site"], dict(x=4, y=4))
        self.assertIn(summary["white_balance_site"], self.moves)

    def test_failed_screen_prevents_white_update(self):
        summary = self.screen_grid(["near", "far"], insufficient=True)
        self.assertEqual(summary["results"]["white_balance"]["state"], "skipped")
        self.assertNotIn("white_balance", self.tests)
        self.assertIsNone(self.store.get("imager.white_balance", {}))

    @patch("uscope.cal.automatic.auto_expose_target")
    def test_slide(self, expose):
        target.set_positions(self.store, "MR400", {
            suite.DOT: self.start,
            suite.BIG: dict(x=34., y=42., z=-2.),
            suite.DIV: dict(x=19.56, y=42., z=-2.),
        })
        def capture(job):
            self.assertEqual(self.job.ctx.options["z_square"],
                             dict(autofocus=False, max_range_mm=.025))
            self.assertTrue(job.config["comprehensive"])
            self.assertTrue(job.config["relative_z"])
            self.assertTrue(job.config["store_sweep_roi"])
            self.assertEqual(job.config["z_range_um"], 24)
            self.assertEqual(job.config["z_step_um"], 3)
            job.log("WARNING: crosshairs not framed")
            job.eval_run = SimpleNamespace(path=job.root)
        with patch("uscope.cal.automatic.ObjectiveEvalJob.run_job",
                   new=capture):
            summary = self.run_fake()
        self.assertNotIn("repeat_xy", self.tests)
        self.assertIn("backlash_z", self.tests)
        self.assertEqual(summary["results"]["objective_eval"]["state"], "passed")
        self.assertEqual(summary["objective_warnings"], ["WARNING: crosshairs not framed"])
        self.assertIn("crosshairs not framed", (self.job.path / "run.log").read_text())
        self.assertIn("crosshairs not framed", summary["results"]["objective_eval"]["message"])
        expose.assert_called_once()

    def test_video_retry_restores_camera_on_failure(self):
        job = self.job
        job.path.mkdir()
        (job.path / "pushbroom").mkdir()
        job.summary = {}
        job.outcomes["pushbroom"] = dict(state="review", message="slow")
        job.cal = SimpleNamespace(results={}, datasets={})
        job.ctx = Mock(options={})
        job.ctx.objective_config.return_value = dict(magnification=20)
        props = dict(expoagain=148, expotime=260000)
        job.ctx.get_disp_properties.side_effect = [props, dict(expoagain=3000)]
        job.ctx.exposure.return_value = 8000
        self.session.imager_properties.get_property_config.return_value = dict(max=4000)
        job.imager_get_resolutions = lambda: [(1824, 1216)]
        job.imager_get_resolution_selection = Mock(side_effect=[None, (1824, 1216)])
        job.imager_set_resolution = Mock()
        job.imager_set_disp_property = Mock()
        job.imager_set_disp_properties = Mock()
        job.sleep = Mock()
        job.test = Mock(side_effect=RuntimeError("stop"))
        with self.assertRaisesRegex(RuntimeError, "stop"):
            job.retry_pushbroom()
        job.imager_set_resolution.assert_called_with(None)
        job.imager_set_disp_properties.assert_called_with(props)
        self.assertTrue((job.path / "pushbroom_initial").is_dir())

    def test_noisy_sweep_retried_once(self):
        self.white()
        real = self.simulate

        def noisy(name):
            if name == "exposure_linearity" and name not in self.tests:
                self.tests.append(name)
                (self.job.path / name).mkdir()
                result = Result(name, ok=False, values=dict(consistency=1.3))
                self.job.cal.results[name] = result
                return result
            return real(name)

        self.simulate = noisy
        summary = self.run_fake()
        self.assertEqual(self.tests.count("exposure_linearity"), 2)
        self.assertIn("exposure_linearity_initial", summary["results"])
        self.assertIn("flat_field", self.tests)

    def test_sparse_sweep_retried_once(self):
        self.white()
        real = self.simulate

        def sparse(name):
            if name != "exposure_linearity":
                return real(name)
            self.tests.append(name)
            (self.job.path / name).mkdir()
            result = Result(name, ok=False, values=dict(n_well_exposed=5))
            self.job.cal.results[name] = result
            return result

        self.simulate = sparse
        self.run_fake()
        self.assertEqual(self.tests.count("exposure_linearity"), 2)
        self.assertTrue(self.job.ctx.option("exposure_linearity", "dense_sweep"))
        self.assertIn("flat_field", self.tests)

    def test_stop(self):
        self.white()
        self.job.update = True
        self.job.test = Mock(side_effect=MicroscopeStop)
        with self.assertRaises(MicroscopeStop):
            self.job.run_job()
        self.assertEqual(self.moves, [dict(x=3, y=4)])
        self.assertIn("interrupted", (self.job.path / "summary.json").read_text())


class TestAutoWidget(unittest.TestCase):
    def test_buttons_and_busy_state(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication
        from uscope.gui_plugins.calibrate.tab import AutoCalibrationWidget

        app = QApplication.instance() or QApplication([])
        ac = Mock()
        ac.microscope.cal_store = CalStore(None)
        ac.microscope.get_active_objective.return_value = "20x"
        ac.motion_thread.get_pos_cache.return_value = dict(x=1, y=2, z=-4)
        ac.scan_runner.is_running.return_value = False
        ac.is_idle.return_value = True
        tab = Mock(running_page=None)
        page = AutoCalibrationWidget(ac, tab)
        self.assertEqual(page.slide.slide_view.pixmap().width(), 540)
        self.assertFalse(page.slide.slide_view.isHidden())
        page.white.buttons["lower_left", "Set to current"].click()
        self.assertIn("-4.00000", page.white.height.text())
        page.white.clear_z.click()
        self.assertFalse(page.white.clear_z.isEnabled())
        page.white.set_z.click()
        self.assertTrue(page.white.clear_z.isEnabled())

        def set_running(value):
            tab.running_page = value
            page.refresh()

        tab.set_running.side_effect = set_running
        with patch("uscope.cal.automatic.AutoCalibrationJob") as make:
            for button, update in ((page.test, False),
                                   (page.update_button, True)):
                button.click()
                self.assertEqual(make.call_args.kwargs["update"], update)
                make.return_value.start.assert_called_once()
                self.assertFalse(page.test.isEnabled())
                self.assertFalse(page.update_button.isEnabled())
                self.assertFalse(page.white.isEnabled())
                page.done(SimpleNamespace(succeeded=lambda: True,
                                          path=None, outcomes={}))
                self.assertTrue(page.update_button.isEnabled())
                make.reset_mock()
            ac.is_idle.return_value = False
            page.test.click()
            make.assert_not_called()
        page.deleteLater()
        app.processEvents()
