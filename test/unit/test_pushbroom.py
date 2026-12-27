#!/usr/bin/env -S uv run
"""
pushbroom.Sweeper against a fake stage that moves in real time (with backlash
compensation overshoots) and a camera rendering a known sample there
"""

import queue
import threading
import time
import types
import unittest

import cv2
import numpy as np
from PIL import Image

from uscope import pushbroom
from uscope.microscope import MicroscopeStop
from uscope.minimap import Minimap

MM_PER_PIX = 0.01
# Frame size (map pixels)
W = 128
H = 72
# Sample size (map pixels), stage (0, 0) at its lower left
WORLD_W = 700
WORLD_H = 500


class FakeMotion:
    def __init__(self):
        self.status_cbs = []

    def register_status_cb(self, cb):
        self.status_cbs.append(cb)

    def unregister_status_cb(self, cb):
        self.status_cbs.remove(cb)

    def backlash_compensation(self):
        return {"x": -1, "y": -1}

    def get_max_velocities(self):
        return {"x": 3000.0, "y": 3000.0}

    def get_max_accelerations(self):
        return {"x": 15.0, "y": 30.0}


class FakeMotionThread:
    """
    Moves in real time as BacklashMM runs them (compensation -1: moves
    toward + overshoot by the backlash and come back)
    """
    VELOCITY = 20.0
    # Status report period
    DT = 0.01

    def __init__(self, backlash, pos):
        self.motion = FakeMotion()
        self.backlash = backlash
        self.lock = threading.Lock()
        self.motor = dict(pos)
        self.halting = False
        # (start time, src, dst, seconds) of the leg in progress
        self.current = None
        self.queue = queue.Queue()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while True:
            f, callback, done = self.queue.get()
            try:
                ret = f()
            except BaseException as e:
                ret = e
            if callback:
                callback(None, None, ret)
            if done:
                done.set()

    def update(self):
        """Position now (moving continuously along the current leg)"""
        with self.lock:
            leg = self.current
            if leg is not None:
                t0, src, dst, duration = leg
                f = min(1.0, (time.time() - t0) / duration)
                for k, v in dst.items():
                    self.motor[k] = src[k] + (v - src[k]) * f
            return dict(self.motor)

    def leg(self, pos, velocity):
        src = dict(self.motor)
        dist = max(abs(v - src[k]) for k, v in pos.items())
        with self.lock:
            self.current = (time.time(), src, dict(pos),
                            max(dist / velocity, 1e-3))
        try:
            while True:
                if self.halting:
                    raise MicroscopeStop("halted")
                time.sleep(self.DT)
                motor = self.update()
                for cb in list(self.motion.status_cbs):
                    cb({"pos": motor})
                if all(motor[k] == v for k, v in pos.items()):
                    return
        finally:
            with self.lock:
                self.current = None

    def move(self, pos, velocity):
        velocity = velocity or self.VELOCITY
        over = {
            k: v + self.backlash
            for k, v in pos.items() if v > self.motor[k]
        }
        if over:
            self.leg(dict(pos, **over), velocity)
        self.leg(pos, velocity)
        return dict(self.motor)

    def move_absolute(self,
                      pos,
                      block=False,
                      callback=None,
                      done=None,
                      velocity=None,
                      continuous_sweep=False):
        if continuous_sweep:
            self.queue.put((lambda: self.leg(pos, velocity), callback, done))
        else:
            self.queue.put((lambda: self.move(pos, velocity), callback, done))

    def halt_move(self, block=False, callback=None, done=None):
        self.halting = True

        def cancel():
            self.halting = False

        self.queue.put((cancel, callback, done))

    def pos(self):
        done = threading.Event()
        ret = []
        self.queue.put(
            (lambda: dict(self.motor), lambda _c, _a, r: ret.append(r), done))
        done.wait()
        return ret[0]

    def get_pos_cache(self):
        return dict(self.motor)


class FakeImager:
    def __init__(self, motion_thread, world):
        self.motion_thread = motion_thread
        self.world = world

    def get(self, **_kwargs):
        time.sleep(0.004)
        t = time.time()
        pos = self.motion_thread.update()
        return types.SimpleNamespace(image=Image.fromarray(
            frame(self.world, pos["x"], pos["y"])),
                                     t_arrival=t)


class FakeStopEvent:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def poll(self):
        pass


def frame(world, x, y, w=W, h=H):
    """Frame (as taken: image up is +Y) centered at stage x, y"""
    u0 = int(round(x / MM_PER_PIX - w / 2))
    v0 = int(round((WORLD_H * MM_PER_PIX - y) / MM_PER_PIX - h / 2))
    return np.ascontiguousarray(world[v0:v0 + h, u0:u0 + w])


class TestSweeper(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(4)
        noise = rng.normal(128, 60, (WORLD_H, WORLD_W, 3))
        self.world = np.clip(cv2.GaussianBlur(noise, (0, 0), 1.5), 0,
                             255).astype(np.uint8)

    def sweeper(self, rows, backlash, start):
        mt = FakeMotionThread(backlash, start)
        session = types.SimpleNamespace(
            motion_thread=mt,
            imager=FakeImager(mt, self.world),
            resolution_selector=lambda: None,
        )
        args = {
            "rows": rows,
            "direction": -1,
            "velocity": 2.0,
            "mm_per_pix": MM_PER_PIX,
            "downscaler": Minimap(MM_PER_PIX),
            "x_view": W * MM_PER_PIX,
            "latency": 0.0,
        }
        return pushbroom.Sweeper(session, args, log=lambda _s: None), mt

    def check_pastes(self, pastes):
        """
        Each strip is about where the sample has it: frame shifts run a bit
        short (phase correlation bias), 2 pixels
        """
        self.assertTrue(pastes)
        for strip, x, y in pastes:
            h, w = strip.shape[:2]
            best = None
            for du in range(-5, 6):
                for dv in range(-5, 6):
                    want = frame(self.world, x + du * MM_PER_PIX,
                                 y - dv * MM_PER_PIX, w, h)
                    err = np.abs(want.astype(int) - strip).mean()
                    if best is None or err < best[0]:
                        best = (err, du, dv)
            self.assertLessEqual(abs(best[1]), 2, (x, y, best))
            self.assertLessEqual(abs(best[2]), 2, (x, y, best))

    def run_sweep(self, row, backlash, start, stop_at=None):
        """Return (row result, frames passed to on_frame)"""
        sweeper, mt = self.sweeper([row], backlash, start)
        results = []
        seen = []

        def on_frame(i, row, small, along):
            seen.append(along)
            d = 1 if row["end"] > row["start"] else -1
            return (stop_at is not None and along is not None
                    and d * (along - stop_at) > 0)

        sweeper.run(FakeStopEvent(), results.append, on_frame)
        self.assertEqual(len(results), 1)
        return results[0], seen, mt

    def test_halt_x(self):
        """+X (against the compensation) stopped early"""
        row = {"y": 2.5, "start": 1.0, "end": 6.0}
        start = {"x": 0.6, "y": 2.5}
        result, seen, mt = self.run_sweep(row, 0.05, start, stop_at=3.0)
        # Start frame first, at the row start
        self.assertEqual(seen[0], 1.0)
        self.assertTrue(row["halted"])
        # End where it stopped, a bit past the request: halted in the
        # backlash overshoot leg
        self.assertEqual(row["end"], mt.motor["x"])
        self.assertGreater(row["end"], 3.0)
        self.assertLess(row["end"], 3.3)
        self.check_pastes(result["pastes"])
        self.assertIn("stopped early", result["log"])

    def test_halt_y(self):
        """+Y sweep stopped early: frames placed along Y"""
        row = {"axis": "y", "x": 3.0, "start": 1.0, "end": 4.5}
        start = {"x": 3.0, "y": 0.6}
        result, _seen, mt = self.run_sweep(row, 0.05, start, stop_at=3.0)
        self.assertTrue(row["halted"])
        self.assertEqual(row["end"], mt.motor["y"])
        self.assertGreater(row["end"], 3.0)
        self.assertLess(row["end"], 3.3)
        for _strip, x, _y in result["pastes"]:
            self.assertEqual(x, 3.0)
        self.check_pastes(result["pastes"])

    def test_full_x(self):
        """-X (with the compensation) to the end"""
        row = {"y": 2.0, "start": 4.0, "end": 1.0}
        result, _seen, mt = self.run_sweep(row, 0.05, {"x": 4.5, "y": 2.0})
        self.assertNotIn("halted", row)
        self.assertEqual(row["end"], 1.0)
        self.check_pastes(result["pastes"])

    def test_on_frame_raises(self):
        """The sweep is halted, not left running"""
        row = {"y": 2.5, "start": 1.0, "end": 6.0}
        sweeper, mt = self.sweeper([row], 0.0, {"x": 1.0, "y": 2.5})

        def on_frame(i, row, small, along):
            if along is not None and along > 2.0:
                raise ValueError("boom")

        with self.assertRaises(ValueError):
            sweeper.run(FakeStopEvent(), lambda _r: None, on_frame)
        mt.pos()
        self.assertLess(mt.motor["x"], 3.0)

    def test_camera(self):
        """
        Lowest resolution still filling map frames (128 pixels), put back
        after, also when the sweep fails
        """
        from test_camera_hold import FakeSelector, LIP_VM2
        row = {"y": 2.5, "start": 1.0, "end": 6.0}
        sweeper, mt = self.sweeper([row], 0.0, {"x": 1.0, "y": 2.5})
        session = sweeper.session
        selector = FakeSelector(session, LIP_VM2, (3840, 2160))
        sets = []

        def set_camera_resolution(wh, persist=True, allow_busy=()):
            sets.append((wh, persist))
            selector.override = wh

        session.resolution_selector = lambda: selector
        session.set_camera_resolution = set_camera_resolution
        session.usc = types.SimpleNamespace(imager=types.SimpleNamespace(
            cropped_wh=lambda: (selector.selected_wh()[0] * 3 // 4,
                                selector.selected_wh()[1])))

        def on_frame(i, row, small, along):
            self.assertEqual(selector.selected_wh(), (640, 360))
            if along is not None and along > 2.0:
                raise ValueError("boom")

        with self.assertRaises(ValueError):
            sweeper.run(FakeStopEvent(), lambda _r: None, on_frame)
        self.assertEqual(sets, [((640, 360), False), (None, False)])


class TestHelpers(unittest.TestCase):
    def test_stopping_distance(self):
        motion = FakeMotion()
        # lip-vm2: halted at 4.664 mm/s stopped 0.97 mm on
        self.assertAlmostEqual(pushbroom.stopping_distance(motion, 4.664, "x"),
                               0.97,
                               delta=0.03)
        self.assertAlmostEqual(pushbroom.stopping_distance(motion, 2.0, "y"),
                               2.0 * pushbroom.HALT_LATENCY + 4.0 / 60.0)

    def test_sweep_velocity(self):
        motion = FakeMotion()
        motion.get_max_velocities = lambda: {"x": 600.0, "y": 120.0}
        self.assertEqual(pushbroom.sweep_velocity(motion, 1.0, 4.0), 4.0)
        # mm / min: the slowest axis swept
        self.assertEqual(
            pushbroom.sweep_velocity(motion, 1.0, 4.0, ("x", "y")), 2.0)
        self.assertEqual(pushbroom.sweep_velocity(motion, 1.0, None), 10.0)


class TestPanorama(unittest.TestCase):
    def test_sweep_backlash(self):
        from uscope.motion.hal import BacklashMM
        modifier = BacklashMM.__new__(BacklashMM)
        modifier.recursing = False
        modifier.compensated = dict(x=True, y=True)
        modifier.move_absolute_pre({"y": 1}, {"continuous_sweep": True})
        modifier.move_absolute_post(True)
        self.assertEqual(modifier.compensated, dict(x=True, y=False))

    def test_seam_motion(self):
        from uscope.planner.pushbroom import refine_positions, seam_shift
        world = np.random.default_rng(53).integers(0, 256, (310, 620, 3),
                                                   dtype=np.uint8)
        a, b = world[:300, :512], world[3:303, 50:562]
        for sign, first, second in [(1, a, b), (-1, b, a)]:
            shift = seam_shift(first[:, :, 0], second[:, :, 0], 47 * sign)
            np.testing.assert_allclose(shift, [50 * sign, 3 * sign], atol=.1)
        xs = [0., 50.]
        proxy = [(0, a), (1, b)]
        centers, offsets = refine_positions(proxy, dict(start=0, end=50), 512, xs)
        np.testing.assert_allclose(centers, xs)
        np.testing.assert_allclose(offsets, [-1.5, 1.5], atol=.1)
        # Reject a convincing match that disagrees with the stage.
        self.assertEqual(refine_positions(proxy, dict(start=0, end=40), 512,
                                          [0., 40.]), ([0., 40.], []))
        for gray in (np.zeros((300, 512), np.uint8),
                     np.tile(a[:300, :8, 0], (1, 64))):
            self.assertIsNone(seam_shift(gray, gray, 48))

    def test_retile(self):
        from uscope.planner.pushbroom import render
        from uscope.imager.image_sequence import CapturedImage
        world = np.random.default_rng(42).integers(0, 256, (32, 210, 3),
                                                  dtype=np.uint8)
        for direction in (1, -1):
            offsets = list(range(0, 111, 10))[::direction]
            frames = [(i, CapturedImage(Image.fromarray(world[:, i:i+100])))
                      for i in offsets]
            xs = [i / 100 for i in offsets]
            row = dict(start=xs[0], end=xs[-1])
            tiles = [(dict(x=i / 100), None, None) for i in (0, 55, 110)]
            images = list(render(frames, xs, row, tiles, 1))
            self.assertEqual(len(images), 3)
            for n, cap in enumerate(images):
                np.testing.assert_array_equal(np.asarray(cap.image),
                                              world[:, n*55:n*55+100])
        with self.assertRaisesRegex(ValueError, "Gap"):
            list(render(frames[::11], xs[::11], row, tiles, 1))

    def test_vertical_retile(self):
        from uscope.planner.pushbroom import render
        from uscope.imager.image_sequence import CapturedImage
        world = np.random.default_rng(33).integers(0, 256, (192, 128, 3),
                                                   dtype=np.uint8)
        for direction in (1, -1):
            ys = list(range(0, 121, 12))[::direction]
            frames = [(t, CapturedImage(Image.fromarray(world[120-y:192-y])))
                      for t, y in enumerate(ys)]
            row = dict(start=ys[0], end=ys[-1], axis="y", x=2)
            tiles = [(dict(x=2, y=y), None, None) for y in (120, 60, 0)]
            fitted = [ys[0] - direction * 2.2, *ys[1:-1],
                      ys[-1] - direction * 1.7]
            images = list(render(frames, fitted, row, tiles, 72))
            for i, cap in enumerate(images):
                np.testing.assert_array_equal(np.asarray(cap.image),
                                              world[i*60:i*60+72])

    def test_readout(self):
        from uscope.planner.pushbroom import corrected_strip
        # A ramp encodes the actual world X coordinate of each raw pixel
        # in sweep coordinates. Undo shear for rows, stretch for columns.
        y, x = np.mgrid[:120, :200]
        for travel in (-12., 12.):
            for axis in ("x", "y"):
                phase = y / 120 - .5 if axis == "x" else .5 - x / 200
                raw = np.clip(np.rint(x + travel * phase), 0, 255)
                im = Image.fromarray(raw.astype(np.uint8)).convert("RGB")
                fixed = corrected_strip(im, 50, 150, 0., 0., travel, axis)
                np.testing.assert_allclose(np.asarray(fixed)[:, :, 0],
                                           x[:, 50:150], atol=1)

    def test_rectify_moving_previews(self):
        from uscope.planner.pushbroom import readout_fractions, rectify_preview
        times = [.5, 1., 1.5]
        y = np.arange(200, dtype=np.float32)[:, None]
        rgb = np.broadcast_to(y[:, :, None], (200, 30, 3))
        for sign in [-1, 1]:
            timeline = types.SimpleNamespace(ts=[0., 2.],
                                             xys=[(0, 0), (0, 20*sign)])
            fractions = readout_fractions([(t, None) for t in times],
                                          timeline, .026, -.016, 1.)
            np.testing.assert_allclose(fractions, [0, -.16*sign, 0])
            raw = (rgb - 100) * (1 - fractions[1]) + 100
            corrected = rectify_preview(raw, fractions[1])
            np.testing.assert_allclose(corrected[24:-24], rgb[24:-24], atol=.05)

            timeline.xys = [(0, 0), (20*sign, 0)]
            fractions = readout_fractions([(t, None) for t in times],
                                          timeline, .026, .016, 1., "x")
            horizontal = rgb.transpose(1, 0, 2)
            raw = (horizontal - 100) * (1 + fractions[1]) + 100
            corrected = rectify_preview(raw, fractions[1], "x")
            np.testing.assert_allclose(corrected[:, 24:-24],
                                       horizontal[:, 24:-24], atol=.05)

    def test_sensor_timing(self):
        from uscope.config import USCImager
        imager = types.SimpleNamespace(
            j={}, raw_wh=lambda: (1280, 720), cropped_wh=lambda: (960, 540),
            videoflip_method=lambda: "rotate-180")
        read = USCImager.pushbroom_readout_ms
        self.assertEqual(read(imager), 0.)
        imager.j["rolling_shutter_ms"] = {"1280x720": 16}
        self.assertEqual(read(imager), -12.)
        imager.videoflip_method = lambda: None
        self.assertEqual(read(imager), 12.)
        imager.raw_wh = lambda: (1920, 1080)
        self.assertEqual(read(imager), 0.)

    def test_column_constraints(self):
        from uscope.planner.pushbroom import validate
        points = dict(ll=dict(x=1, y=1), ul=dict(x=1, y=5), lr=dict(x=4, y=1))
        cfg = {"points-xy3p": {"corners": points}, "imager": {},
               "pushbroom": {"axis": "y"}}
        validate(cfg)
        points["ul"]["z"] = 1
        with self.assertRaisesRegex(ValueError, "LL and UL"):
            validate(cfg)
        del points["ul"]["z"]
        points["ul"]["x"] = 2
        with self.assertRaises(ValueError):
            validate(cfg)
        points["ul"]["x"] = 1
        cfg["pushbroom"].update(fovs=12, bidirectional=True)
        validate(cfg)
        cfg["pushbroom"]["axis"] = "x"
        with self.assertRaisesRegex(ValueError, "Y columns"):
            validate(cfg)
        cfg["pushbroom"]["axis"] = "z"
        with self.assertRaisesRegex(ValueError, "axis"):
            validate(cfg)

    def test_optical_check(self):
        from uscope.planner.pushbroom import optical_positions
        world = np.random.default_rng(12).integers(0, 256, (80, 300, 3),
                                                   dtype=np.uint8)
        for start, end in ((0., 1.), (1., 0.)):
            row = dict(start=start, end=end)
            xs = np.linspace(start, end, 6)
            frames = [(x, world[:, int(round(x*100)):int(round(x*100))+100])
                      for x in xs]
            np.testing.assert_allclose(optical_positions(frames, row, 1),
                                       xs, atol=.01)
            self.assertIsNone(optical_positions(frames[:-1], row, 1))
            self.assertIsNone(optical_positions([(0, world[:, :100] * 0)] * 3,
                                                 row, 1))

    def test_conflicts(self):
        from uscope.planner.pushbroom import validate
        pc = {"imager": {}, "pushbroom": {}}
        validate(pc)
        for fmt in ("ARGB64", "GRAY8", "GRAY16_LE"):
            camera = types.SimpleNamespace(remote=lambda: False,
                                           get_capture_format=lambda: fmt)
            with self.assertRaisesRegex(ValueError, "8-bit"):
                validate(pc, camera)
        for bad in [{"imager": {"hdr": {}}}, {"points-stacker": {}},
                    {"image-stabilization": {}}, {"stacker-drift": {}},
                    {"pushbroom": {"fovs": 0}},
                    {"points-xy3p": {"refocus": True}},
                    {"points-xy3p": {"corners": {"ll": {"z": 2},
                                                 "lr": {"z": 1}}}}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate({**pc, **bad})

    def test_retry(self):
        from uscope.planner.pushbroom import PanoramaSweeper, PlacementError
        sweeper = PanoramaSweeper.__new__(PanoramaSweeper)
        sweeper.log = lambda msg: None
        sweeper.args = {"velocity": 2}
        sweeper.interval = .1
        calls = []

        def fail(tiles):
            calls.append((sweeper.args["velocity"], sweeper.interval))
            raise PlacementError("gap")

        sweeper.capture_once = fail
        with self.assertRaises(PlacementError):
            list(sweeper.capture([]))
        self.assertEqual(calls, [(2, .1), (1, .2)])
        self.assertEqual(sweeper.args["velocity"], 2)
        self.assertEqual(sweeper.interval, .1)

        sweeper.planner = types.SimpleNamespace(pc=types.SimpleNamespace(
            j={"points-xy3p": {"wafer": {"radius": 50}}}))

        def section(tiles):
            if len(tiles) > 1:
                raise PlacementError("gap")
            yield tiles[0]

        sweeper.capture_once = section
        self.assertEqual(list(sweeper.capture([1, 2, 3])), [1, 2, 3])
        self.assertEqual(sweeper.args["velocity"], 2)

    def test_masked_columns_and_long_rows(self):
        from uscope.planner.pushbroom import PanoramaSweeper
        sweep = PanoramaSweeper.__new__(PanoramaSweeper)
        obj = types.SimpleNamespace
        sweep.planner = obj(motion=obj(pos=lambda: {}))
        sweep.size = (1280, 720)
        sweep.readout = -.0156
        sweep.limit = 100
        sweep.extended = False
        sweep.direction = -1
        sweep.args = dict(x_view=1.)
        chunks = []

        def capture(tiles):
            chunks.append([tile[2] for tile in tiles])
            return [None] * len(tiles)

        sweep.capture = capture
        points = obj(gen_pos_ll_ul=lambda: iter(grid), itered_xy_points=0,
                     filename_part=lambda c, r: str((c, r)))
        sweep.axis = "y"
        grid = [(dict(x=c, y=-r), None, (c, r)) for c, r in
                [(1, 1), (2, 1), (3, 0), (2, 0), (1, 0), (0, 0)]]
        list(sweep.iterate(points))
        self.assertEqual(chunks, [[(0, 0)], [(1, 0), (1, 1)],
                                  [(2, 0), (2, 1)], [(3, 0)]])
        chunks.clear()
        sweep.args["bidirectional"] = True
        list(sweep.iterate(points))
        self.assertEqual(chunks, [[(0, 0)], [(1, 1), (1, 0)],
                                  [(2, 0), (2, 1)], [(3, 0)]])
        chunks.clear()
        sweep.axis = "x"
        grid = [(dict(x=.75*c, y=0), None, (c, 0)) for c in range(13)]
        list(sweep.iterate(points))
        self.assertEqual([len(chunk) for chunk in chunks], [5, 5, 3])
        self.assertEqual([c for chunk in chunks for c, _ in chunk],
                         list(reversed(range(13))))

        chunks.clear()
        sweep.extended = True
        list(sweep.iterate(points))
        self.assertEqual([len(chunk) for chunk in chunks], [9, 4])

    def test_continuous(self):
        from uscope.planner.pushbroom import PanoramaSweeper
        from uscope.imager.image_sequence import CapturedImage
        obj = types.SimpleNamespace
        world = np.random.default_rng(2).integers(0, 256, (500, 700, 3),
                                                  dtype=np.uint8)
        mt = FakeMotionThread(.1, dict(x=3., y=2.))
        raw = FakeImager(mt, world)

        def grab(**kwargs):
            cap = raw.get()
            return CapturedImage(cap.image, t_arrival=cap.t_arrival)

        imager = obj(wh=lambda: (W, H), get_processed=grab)
        imager.session = obj(motion_thread=mt, imager=imager,
                             usc=obj(imager=obj(frame_latency=lambda: 0)))
        planner = obj(imager=imager, microscope=imager.session, log=lambda msg: None,
                      pc=obj(j={"imager": {"x_view": 1.28},
                                "pushbroom": {"fovs": 2}}),
                      motion=obj(move_absolute=lambda p: mt.move(p, None), pos=mt.pos),
                      se=FakeStopEvent(), check_yield=lambda: None,
                      check_running=lambda: None)
        tiles = [(dict(x=x, y=2.), None, (i, 0))
                 for i, x in enumerate((1.4, 2.2, 3.))]
        points = obj(gen_pos_ll_ul=lambda: iter(tiles), itered_xy_points=0,
                     filename_part=lambda c, r: str(c))
        out = list(PanoramaSweeper(planner).iterate(points))
        self.assertEqual([s["col"] for _, s in out], [2, 1, 0])
        np.testing.assert_array_equal(
            np.asarray(out[0][1]["sweep_image"].image)[:, :48],
            np.asarray(out[1][1]["sweep_image"].image)[:, -48:])
        self.assertEqual(mt.motion.status_cbs, [])

        planner.pc.j["pushbroom"].update(axis="y", bidirectional=True)
        original = tiles
        tiles = [(dict(x=2., y=y), None, (0, i))
                 for i, y in enumerate((1.4, 1.9, 2.4))]
        out = list(PanoramaSweeper(planner).iterate(points))
        self.assertEqual([s["row"] for _, s in out], [2, 1, 0])
        np.testing.assert_array_equal(
            np.asarray(out[0][1]["sweep_image"].image)[-22:],
            np.asarray(out[1][1]["sweep_image"].image)[:22])
        self.assertEqual(mt.motion.status_cbs, [])
        planner.pc.j["pushbroom"]["axis"] = "x"
        tiles = original

        # Stop during motion, before the next tile can be produced.
        def cancel():
            if mt.current is not None:
                raise MicroscopeStop()

        planner.se.poll = cancel
        with self.assertRaises(MicroscopeStop):
            list(PanoramaSweeper(planner).iterate(points))
        self.assertGreater(mt.pos()["x"], 1.4)
        self.assertEqual(mt.motion.status_cbs, [])


if __name__ == "__main__":
    unittest.main()
