#!/usr/bin/env -S uv run
"""
Qt free XY3P panorama setup (uscope/planner/xy3p.py) on a HeadlessSession
"""

import os
import shutil
import tempfile
import threading
import time

_TMP_ROOT = tempfile.mkdtemp(prefix="pyuscope-test-xy3p-")
os.environ["PYUSCOPE_DATA_DIR"] = _TMP_ROOT
os.environ["PYUSCOPE_MICROSCOPE"] = "mock-grbl"
os.environ.setdefault("PYUSCOPE_MOCK_LATENCY", "0")

import unittest

from uscope.microscope import MicroscopeStop
from uscope.planner import xy3p
from uscope.session import HeadlessSession

CORNERS = {
    "ll": {
        "x": 1.0,
        "y": 2.0,
        "z": 0.0
    },
    "ul": {
        "x": 1.0,
        "y": 3.0,
        "z": 0.0
    },
    "lr": {
        "x": 2.0,
        "y": 2.0,
        "z": 0.0
    },
}


def tearDownModule():
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


class TestCornerMath(unittest.TestCase):
    def test_planner_corner(self):
        pos = {"x": 1.0, "y": 2.0, "z": 3.0}
        self.assertEqual(xy3p.planner_corner("ll", pos, 0.4, 0.2), {
            "x": 0.8,
            "y": 1.9,
            "z": 3.0
        })
        self.assertEqual(xy3p.planner_corner("ul", pos, 0.4, 0.2), {
            "x": 0.8,
            "y": 2.1,
            "z": 3.0
        })
        self.assertEqual(xy3p.planner_corner("lr", pos, 0.4, 0.2), {
            "x": 1.2,
            "y": 1.9,
            "z": 3.0
        })
        # Input isn't modified
        self.assertEqual(pos, {"x": 1.0, "y": 2.0, "z": 3.0})

    def test_bad_corner(self):
        with self.assertRaises(ValueError):
            xy3p.planner_corner("ur", {"x": 0.0, "y": 0.0}, 1.0, 1.0)
        with self.assertRaises(AssertionError):
            xy3p.planner_corner("ll", {
                "x": 0.0,
                "y": 0.0
            },
                                1.0,
                                1.0,
                                origin="ul")

    def test_check_corners(self):
        xy3p.check_corners(CORNERS)
        no_z = {
            name: {
                "x": pos["x"],
                "y": pos["y"]
            }
            for name, pos in CORNERS.items()
        }
        xy3p.check_corners(no_z)
        for bad in (None, {}, dict(CORNERS, ll=None),
                    dict(CORNERS, ul={"x": 1.0}), dict(no_z,
                                                       lr=CORNERS["lr"])):
            with self.assertRaises(ValueError, msg=bad):
                xy3p.check_corners(bad)


class SessionTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = HeadlessSession(microscope_name="mock-grbl",
                                      imager="mock",
                                      argus_state=False)

    @classmethod
    def tearDownClass(cls):
        cls.session.shutdown()

    def setUp(self):
        self.planner = self.session.xy3p
        self.planner.clear()


class TestXY3PPlanner(SessionTestCase):
    def test_view(self):
        usc = self.session.usc
        w, h = usc.imager.cropped_wh()
        self.assertEqual(xy3p.view_wh(usc, 1.0), (1.0, h / w))

    def test_set_corner_current(self):
        self.session.motion_thread.move_absolute(
            {
                "x": 0.5,
                "y": 0.25,
                "z": 0.1
            }, block=True)
        pos = self.planner.set_corner("ll")
        self.assertAlmostEqual(pos["x"], 0.5)
        self.assertAlmostEqual(pos["y"], 0.25)
        self.assertAlmostEqual(pos["z"], 0.1)
        self.assertEqual(list(self.planner.get_corners()), ["ll"])
        with self.assertRaises(ValueError):
            self.planner.set_corner("ur")
        with self.assertRaises(ValueError):
            self.planner.set_corner("ul", {"x": 1.0})

    def test_get_corners_copy(self):
        self.planner.set_corners(CORNERS)
        self.planner.get_corners()["ll"]["x"] = 100.0
        self.assertEqual(self.planner.get_corners()["ll"]["x"], 1.0)

    def test_move_to_corner(self):
        self.planner.set_corners(CORNERS)
        self.planner.move_to_corner("ul")
        pos = self.session.motion_thread.get_pos_cache()
        self.assertAlmostEqual(pos["x"], 1.0)
        self.assertAlmostEqual(pos["y"], 3.0)
        self.planner.clear()
        with self.assertRaises(ValueError):
            self.planner.move_to_corner("ul")

    def test_session_set_corners(self):
        """ScriptingPlugin.planner_set_xy3p_corners() fills the planner"""
        self.session.set_planner_xy3p_corners(CORNERS)
        self.assertEqual(dict(self.planner.get_corners()), CORNERS)

    def test_make_hconfig(self):
        with self.assertRaises(ValueError):
            self.planner.make_hconfig()
        self.planner.set_corners(CORNERS)
        hconfig = self.planner.make_hconfig(user_basename="hc")
        self.assertEqual(hconfig["out_dir_config"], {
            "dt_prefix": True,
            "user_basename": "hc"
        })
        pconfig = hconfig["pconfig"]
        objective = self.session.objective_config()
        x_view, y_view = xy3p.view_wh(self.session.usc, objective["x_view"])
        self.assertEqual(pconfig["imager"]["x_view"], x_view)
        self.assertEqual(pconfig["app"]["app"], "headless")
        corners = pconfig["points-xy3p"]["corners"]
        self.assertEqual(list(corners), ["ll", "ul", "lr"])
        self.assertAlmostEqual(corners["ll"]["x"], 1.0 - x_view / 2)
        self.assertAlmostEqual(corners["ll"]["y"], 2.0 - y_view / 2)
        self.assertAlmostEqual(corners["ul"]["y"], 3.0 + y_view / 2)
        self.assertAlmostEqual(corners["lr"]["x"], 2.0 + x_view / 2)
        # No imager properties: scans leave the image controls alone
        self.assertNotIn("properties", pconfig["imager"])

        def update(pconfig):
            pconfig["imager"]["save_extension"] = ".tif"

        hconfig = self.planner.make_hconfig(update_pconfig=update)
        self.assertEqual(hconfig["pconfig"]["imager"]["save_extension"],
                         ".tif")


class TestXY3PScan(SessionTestCase):
    def small_corners(self):
        # One field of view apart: a couple of images
        x_view = self.session.objective_config()["x_view"]
        return {
            "ll": {
                "x": 0.0,
                "y": 0.0,
                "z": 0.0
            },
            "ul": {
                "x": 0.0,
                "y": x_view / 2,
                "z": 0.0
            },
            "lr": {
                "x": x_view / 2,
                "y": 0.0,
                "z": 0.0
            },
        }

    def go(self, **kwargs):
        results = []
        done = threading.Event()

        def callback_done(result):
            results.append(result)
            done.set()

        ret = self.planner.go(callback_done=callback_done, **kwargs)
        if ret:
            self.assertTrue(done.wait(60), "scan did not finish")
            self.session.scan_runner.join(timeout=5)
        return ret, results

    def test_go(self):
        self.planner.set_corners(self.small_corners())
        ret, results = self.go(user_basename="go")
        self.assertTrue(ret)
        self.assertEqual(results[0]["result"], "ok", results)
        scan_dirs = [
            fn for fn in os.listdir(self.session.scan_dir())
            if fn.endswith("_go")
        ]
        self.assertEqual(len(scan_dirs), 1)
        images = os.listdir(os.path.join(self.session.scan_dir(),
                                         scan_dirs[0]))
        self.assertTrue([fn for fn in images if fn.endswith(".jpg")], images)

    def test_pushbroom_scan(self):
        self.planner.set_corners(self.small_corners())
        ret, results = self.go(user_basename="sweep",
                               update_pconfig=lambda pc: pc.update(pushbroom={}))
        self.assertTrue(ret)
        self.assertEqual(results[0]["result"], "ok", results)
        meta = results[0]["meta"]
        self.assertEqual(meta["status"], "complete")
        self.assertEqual(len(meta["files"]), 4)
        for name, entry in meta["files"].items():
            self.assertEqual(name, "c%03d_r%03d.jpg" %
                             (entry["col"], entry["row"]))
            self.assertAlmostEqual(entry["position"]["x"],
                                   entry["col"] * self.session.objective_config()["x_view"] / 2)

    def test_go_not_ready(self):
        with self.assertRaises(ValueError):
            self.planner.go(autofocus=True)

    def test_autofocus_go(self):
        self.planner.set_corners(self.small_corners())
        visited = []
        motion_thread = self.session.motion_thread

        def autofocus():
            pos = motion_thread.get_pos_cache()
            visited.append((pos["x"], pos["y"]))
            # Pretend focus moved z
            motion_thread.move_absolute({"z": 0.01 * len(visited)}, block=True)

        self.planner.autofocus = autofocus
        try:
            ret, results = self.go(user_basename="afgo", autofocus=True)
        finally:
            del self.planner.autofocus
        self.assertTrue(ret)
        self.assertEqual(results[0]["result"], "ok", results)
        corners = self.small_corners()
        self.assertEqual(visited, [(corners[name]["x"], corners[name]["y"])
                                   for name in xy3p.AF_CORNER_NAMES])
        # Focused z recorded per corner
        got = self.planner.get_corners()
        for i, name in enumerate(xy3p.AF_CORNER_NAMES):
            self.assertAlmostEqual(got[name]["z"], 0.01 * (i + 1))

    def test_autofocus_cancel(self):
        self.planner.set_corners(self.small_corners())
        self.planner.autofocus = self.session.microscope.stop
        try:
            ret, results = self.go(user_basename="afcancel", autofocus=True)
        finally:
            del self.planner.autofocus
        self.assertFalse(ret)
        self.assertFalse(self.session.is_planner_running())
        self.assertEqual(results, [])
        # The worker clears _stop_requested before draining its queue.
        # Wait for a read to succeed before the next scan uses this session.
        deadline = time.monotonic() + 5
        while True:
            try:
                self.session.motion_thread.pos()
                break
            except MicroscopeStop:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
