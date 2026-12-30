import json
import tempfile
import unittest
from types import SimpleNamespace

import cv2
import numpy as np

from uscope.cal.analysis.pushbroom import (calibrated_rates, cruise_velocity,
                                            dot, readout)
from uscope.cal.pushbroom import lookup, settings
from uscope.cal.registry import get
from uscope.cal.store import CalStore
from uscope.planner.pushbroom import validate


class TestPerformance(unittest.TestCase):
    def test_target(self):
        im = np.full((360, 640), 20, dtype=np.uint8)
        self.assertIsNone(dot(im))
        cv2.circle(im, (300, 190), 55, 200, -1)
        for gray in (im, 255-im):
            target = dot(gray)
            np.testing.assert_allclose(target["center"], [300, 190])
            self.assertAlmostEqual(target["diameter"], 110, delta=2)
            self.assertIsNone(dot(gray, 60))

    def synthetic(self, timing):
        wh = np.array([1280, 720])
        center = wh / 2
        cov = np.array([[630., 10.], [10., 600.]])
        target = dict(center=center.tolist(), cov=cov.tolist(), diameter=100,
                      edge=[2, 2])
        passes = []
        for axis in "xy":
            i = "xy".index(axis)
            for rate in (.5, 1, 2, 4, 6, 8, 12):
                for sign in (-1, 1):
                    velocity = np.eye(2)[i] * wh[i] * rate * sign
                    warp = np.linalg.inv(np.eye(2) - np.outer(
                        velocity, np.array(timing) * .001 / wh))
                    samples = [dict(target, t=t, center=(
                        center + warp @ velocity * t).tolist(),
                                    cov=(warp @ cov @ warp.T).tolist())
                               for t in np.linspace(-.25/rate, .25/rate, 6)]
                    passes.append(dict(axis=axis, sign=sign, fovs=rate,
                                       duration=2., samples=samples))
        scope = dict(objective="5X", wh=wh.tolist(), pixel_format="RGB")
        params = dict(scope=scope, flip=None, exposure=3, x_view=1.6,
                      target=target, passes=passes, processed_wh=wh.tolist(),
                      preferred=dict(x=-1, y=-1))
        return SimpleNamespace(manifest=dict(params=params))

    def test_position_fit(self):
        samples = [[x / .172, x] for x in np.linspace(0, .8, 21)]
        self.assertAlmostEqual(cruise_velocity(samples, .8, .055, 15), .172)
        self.assertIsNone(cruise_velocity(samples[::7], .8, .055, 15))
        self.assertIsNone(cruise_velocity(samples[::-1], .8, .055, 15))
        # With a = 2 and v = 1, the first and last .25 mm are ramps.
        ramp = [[0., 0.], [.3, .09], [.4, .16]]
        ramp.extend([[x + .25, x] for x in np.linspace(.25, .75, 11)])
        ramp.extend([[1.1, .84], [1.2, .91], [1.5, 1.]])
        self.assertAlmostEqual(cruise_velocity(ramp, 1., 1., 2.), 1.)

    def test_shared_readout(self):
        rows = [dict(axis="y", velocity=[0., 500.], actual=.3),
                dict(axis="x", velocity=[-1000., 0.], actual=.9)]
        timing = dict(kind="rolling", axis="y", readout_ms=-20.)
        y, x = calibrated_rates(rows, timing, (1000, 1000))
        self.assertAlmostEqual(y["actual"], .5 / .99)
        self.assertEqual(x["actual"], 1.)
        self.assertEqual(rows[0]["actual"], .3)

    def test_speed_floor(self):
        ds = self.synthetic((0, 0))
        for row in ds.manifest["params"]["passes"]:
            row.update(velocity=.05, cruise_mm_s=.172)
        result = get("pushbroom").analyze(ds)
        self.assertFalse(result.ok)
        self.assertTrue(result.stats["runs"])
        self.assertEqual(result.stats["runs"][0]["mm_s"], .172)

    def test_sensor(self):
        cal = get("pushbroom")
        for timing in ((0, -16), (12, 0), (0, 0), (-9, 0), (0, 8)):
            result = cal.analyze(self.synthetic(timing))
            self.assertTrue(result.ok)
            json.dumps(result.stats)
            entry, = result.entries
            sensor = entry.value["sensor"]
            np.testing.assert_allclose(sensor["vector_ms"], timing, atol=.01)
            if any(timing):
                self.assertEqual(sensor["kind"], "rolling")
                self.assertEqual(sensor["axis"], "x" if timing[0] else "y")
            else:
                self.assertEqual(sensor["kind"], "global-like")
            modes = [settings(entry, i, (1280, 720)) for i in range(1, 6)]
            self.assertEqual(modes[0]["fovs"], 12)
            self.assertTrue(modes[0]["bidirectional"])
            self.assertTrue(modes[4]["long_swath"])
            self.assertFalse(modes[4]["bidirectional"])
            self.assertEqual(len({m["fovs"] for m in modes}), 5)
            for mode in modes:
                validate({"pushbroom": mode, "imager": {}})
                if any(timing):
                    self.assertEqual(mode["axis"], sensor["axis"])
        self.assertEqual(readout([], (100, 100))["kind"], "inconclusive")
        ds = self.synthetic((0, 0))
        ds.manifest["params"]["passes"] = []
        self.assertFalse(cal.analyze(ds).ok)

    def test_camera_choices(self):
        from uscope.cal.pushbroom import choose_profile, camera_mode
        from uscope.cal.store import CalEntry
        ns = SimpleNamespace
        sizes = [(1280, 720), (1920, 1080)]
        entries = []
        for wh, enc, speed in [(sizes[0], "mjpeg", 12),
                               (sizes[1], "mjpeg", 6),
                               (sizes[1], "raw", 1)]:
            profile = dict(version=1, flip=None, modes=[dict(fovs=speed)] * 5)
            entries.append(CalEntry("imager.pushbroom", profile, scope=dict(
                objective="5X", wh=list(wh), encoding=enc, pixel_format="RGB")))
        scope = ns(cal_store=ns(entries=lambda **kw: entries),
                   get_active_objective=lambda: "5X",
                   usc=ns(imager=ns(raw_wh=lambda: sizes[1],
                                    videoflip_method=lambda: None)))
        res = ns(can_select=lambda: True, resolutions=[
            dict(width=w, height=h) for w, h in sizes])
        offered = ["mjpeg", "raw"]
        session = ns(microscope=scope, imager=ns(get_capture_format=lambda: "RGB"),
                     resolution_selector=lambda: res,
                     encoding_selector=lambda: ns(available=lambda wh: offered))
        for level, expected in enumerate([0, 0, 0, 1, 2], 1):
            self.assertIs(choose_profile(session, level), entries[expected])
        offered.remove("raw")
        self.assertIs(choose_profile(session, 5), entries[1])
        entries[0].scope["objective"] = "2X"
        self.assertEqual(camera_mode(choose_profile(session, 1)),
                         dict(wh=list(sizes[1]), encoding="mjpeg"))

    def test_queued_camera(self):
        from uscope.scan_runner import ScanRunner
        from unittest.mock import Mock
        runner = object.__new__(ScanRunner)
        runner.session = Mock()
        previous = dict(wh=[1920, 1080], encoding="auto")
        target = dict(wh=[1280, 720], encoding="mjpeg")
        runner.session.camera_mode.return_value = previous
        events = []
        runner.session.apply_camera_mode.side_effect = (
            lambda mode, allow_busy: events.append(mode))
        def capture(job, dry):
            events.append("capture")
            return dict(result="stopped")
        runner._capture_hconfig = capture
        job = dict(pconfig=dict(pushbroom=dict(camera=target)))
        self.assertEqual(runner._run_hconfig(job, False)["result"], "stopped")
        self.assertEqual(events, [target, "capture", previous])
        events.clear()
        runner._run_hconfig(job, True)
        self.assertEqual(events, ["capture"])

    def test_frame_delay(self):
        ds = self.synthetic((0, -16))
        for row in ds.manifest["params"]["passes"]:
            row["crossing"] = -.13 + row["sign"] * .02
        entry, = get("pushbroom").analyze(ds).entries
        self.assertAlmostEqual(settings(entry, 3, (1280, 720))["latency_s"], .13)

    def test_speed_dependent_delay(self):
        ds = self.synthetic((0, -16))
        for row in ds.manifest["params"]["passes"]:
            row["crossing"] = -.02 - .025 / row["fovs"] + row["sign"] * .01
        entry, = get("pushbroom").analyze(ds).entries
        for level in range(1, 6):
            mode = settings(entry, level, (1280, 720))
            self.assertAlmostEqual(mode["latency_s"], .02 + .025 / mode["fovs"])

    def test_long_readout(self):
        # At five frames/s even a slow pass reveals substantial distortion.
        ds = self.synthetic((0., -190.))
        p = ds.manifest["params"]
        p["passes"] = [a for a in p["passes"] if a["fovs"] <= 1]
        entry, = get("pushbroom").analyze(ds).entries
        sensor = entry.value["sensor"]
        self.assertEqual(sensor["kind"], "rolling")
        self.assertAlmostEqual(sensor["readout_ms"], -190.)
        self.assertTrue(all(m["axis"] == "y" for m in entry.value["modes"]))

    def test_preferred_direction_misses(self):
        import copy
        ds = self.synthetic((0, -16))
        passes = ds.manifest["params"]["passes"]
        passes.extend(copy.deepcopy(passes) + copy.deepcopy(passes))
        failed = next(p for p in passes if p["axis"] == "y" and
                      p["sign"] == -1 and p["fovs"] == 12)
        failed["samples"] = []
        result = get("pushbroom").analyze(ds)
        self.assertEqual(result.entries[0].value["modes"][0]["fovs"], 8)
        failed["sign"] = 1
        # Restore the direction counts with a good primary pass.
        next(p for p in passes if p is not failed and p["axis"] == "y" and
             p["sign"] == 1 and p["fovs"] == 12)["sign"] = -1
        mode = get("pushbroom").analyze(ds).entries[0].value["modes"][0]
        self.assertEqual(mode["fovs"], 12)
        self.assertFalse(mode["bidirectional"])

    def test_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            store = CalStore(directory + "/calibration.j5")
            imager = SimpleNamespace(raw_wh=lambda: (1280, 720),
                                     videoflip_method=lambda: None)
            scope = SimpleNamespace(cal_store=store, usc=SimpleNamespace(
                imager=imager))
            cal = get("pushbroom")
            for name in ("5X", "2X"):
                ds = self.synthetic((0, -16))
                ds.manifest["params"]["scope"]["objective"] = name
                cal.apply(cal.analyze(ds), store, source="test")
            store.load()
            entry = lookup(scope, "5X", "RGB")
            self.assertEqual(entry.scope["objective"], "5X")
            self.assertAlmostEqual(settings(entry, 3, (640, 360))["readout_ms"], -8)
            self.assertIsNotNone(lookup(scope, "10X", "RGB"))
            self.assertIsNone(lookup(scope, "5X", "RAW"))
            for fmt in ("raw", "mjpeg"):
                ds = self.synthetic((0, -16))
                ds.manifest["params"]["encoding"] = fmt
                cal.apply(cal.analyze(ds), store, source="test")
            store.load()
            for fmt in ("raw", "mjpeg"):
                saved = lookup(scope, "5X", "RGB", fmt)
                self.assertEqual(saved.scope["encoding"], fmt)
            imager.videoflip_method = lambda: "vertical-flip"
            self.assertIsNone(lookup(scope, "5X", "RGB"))

    def test_collection(self):
        """Drive the actual continuous move callback and replay its dataset."""
        from PIL import Image
        from uscope.cal.context import CalContext
        from uscope.cal.dataset import Dataset

        ns = SimpleNamespace
        xy = dict(x=0., y=0.)
        moves = []
        camera = ns(t=0, move=None)

        def start(pos, velocity, callback, done, continuous_sweep):
            self.assertTrue(continuous_sweep)
            axis, = pos
            self.assertLessEqual(abs(pos[axis]), 5.)
            camera.move = (axis, pos[axis], velocity, callback, done)
            moves.append(pos)

        def capture(**kwargs):
            camera.t += 1/60
            if camera.move:
                axis, dest, velocity, callback, done = camera.move
                step = velocity / 60
                xy[axis] += np.clip(dest - xy[axis], -step, step)
                if abs(xy[axis] - dest) < 1e-6:
                    callback(None, None, xy.copy())
                    done.set()
                    camera.move = None
            image = np.zeros((180, 320), dtype=np.uint8)
            cv2.circle(image, (round(160 - xy["x"]*320),
                               round(90 + xy["y"]*320)), 24, 210, -1)
            return ns(image=Image.fromarray(image), t_arrival=camera.t)

        motion = ns(backlash_compensation=lambda: {},
                    register_status_cb=lambda cb: None,
                    unregister_status_cb=lambda cb: None,
                    check_valid_position=lambda pos: None,
                    get_max_velocities=lambda: dict(x=720, y=720),
                    get_max_accelerations=lambda: dict(x=100, y=100))
        imager = ns(raw_wh=lambda: (320, 180), j={}, videoflip_method=lambda: None)
        session = ns(microscope=ns(usc=ns(imager=imager)),
                     motion_thread=ns(motion=motion, move_absolute=start))
        plugin = ns(session=session, image_captured=capture,
                    image=lambda: capture().image, pos=xy.copy,
                    move_absolute=lambda pos, block: xy.update(pos),
                    sleep=lambda t: None, check_running=lambda: None,
                    imager_get_capture_format=lambda: "RGB",
                    get_objective_config=lambda: dict(x_view=1.),
                    get_active_objective=lambda: "5X")
        ctx = CalContext(plugin=plugin, log=lambda msg: None)
        cal = get("pushbroom")
        with tempfile.TemporaryDirectory() as directory:
            ds = Dataset.create(directory, cal.name, meta={"params": {}})
            cal.collect(ctx, ds)
            self.assertEqual(len(moves), 28)
            self.assertEqual(xy, dict(x=0., y=0.))
            result = cal.analyze(Dataset.load(ds.path))
            self.assertTrue(result.ok, result.message)
            entry, = result.entries
            self.assertEqual(entry.scope["objective"], "5X")
            self.assertEqual(entry.value["sensor"]["kind"], "global-like")
