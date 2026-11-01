#!/usr/bin/env -S uv run
"""Calibration target selection and feature positions"""

import os
import tempfile
import unittest

from uscope.cal import target as cal_target
from uscope.cal.store import CalStore


class TestCalTarget(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="pyuscope-cal-")
        self.path = os.path.join(self.tmpdir, "calibration.j5")
        self.store = CalStore(self.path)

    def test_default_mr400(self):
        self.assertEqual(cal_target.selected(self.store), "MR400")
        self.assertEqual(cal_target.positions(self.store), {})
        labels = [label for _p, label in cal_target.MR400.points]
        self.assertEqual(labels, [
            "DIV (0.1 mm)", "DIV (0.01 mm)", "Fiducial (0.15 mm)",
            "Fiducial (0.07 mm)"
        ])

    def test_select_none(self):
        cal_target.set_selected(self.store, None)
        self.assertIsNone(cal_target.selected(self.store))
        self.assertEqual(cal_target.positions(self.store), {})
        with self.assertRaises(ValueError):
            cal_target.set_selected(self.store, "nope")

    def test_positions_persist(self):
        cal_target.set_position(self.store, "MR400", "div_0p1mm", {
            "x": 1.0,
            "y": 2.0,
            "z": 3.0
        })
        cal_target.set_position(self.store, "MR400", "div_0p1mm", {"z": None})
        cal_target.set_position(self.store, "MR400", "fiducial_0p07mm",
                                {"x": 4.5})
        # Kept while another target is selected
        cal_target.set_selected(self.store, None)
        other = CalStore(self.path)
        other.load()
        self.assertEqual(
            cal_target.positions(other, "MR400"), {
                "div_0p1mm": {
                    "x": 1.0,
                    "y": 2.0
                },
                "fiducial_0p07mm": {
                    "x": 4.5
                },
            })
        self.assertIsNone(cal_target.selected(other))

    def test_extrapolate(self):
        # Slide rotated 90 degrees, Z rising 0.01 mm / mm along it
        positions = {
            "fiducial_0p15mm": {
                "x": 1.0,
                "y": 2.0,
                "z": 3.0
            },
            "fiducial_0p07mm": {
                "x": 1.0,
                "y": 2.0 + 16.010,
                "z": 3.0 + 0.1601
            },
        }
        new = cal_target.extrapolate("MR400", positions)
        self.assertEqual(set(new), {"div_0p1mm", "div_0p01mm"})
        div = new["div_0p1mm"]
        self.assertAlmostEqual(div["x"], 1.0)
        self.assertAlmostEqual(div["y"], 2.0 - 32.546)
        self.assertAlmostEqual(div["z"], 3.0 - 0.32546)
        self.assertAlmostEqual(new["div_0p01mm"]["y"], 2.0 - 14.462)

    def test_extrapolate_errors(self):
        with self.assertRaises(ValueError):
            cal_target.extrapolate("MR400", {})
        with self.assertRaises(ValueError):
            # Anchors much closer than the layout: wrong point set
            cal_target.extrapolate(
                "MR400", {
                    "fiducial_0p15mm": {
                        "x": 0.0,
                        "y": 0.0
                    },
                    "fiducial_0p07mm": {
                        "x": 5.0,
                        "y": 0.0
                    },
                })
        new = cal_target.extrapolate(
            "MR400", {
                "fiducial_0p15mm": {
                    "x": 0.0,
                    "y": 0.0
                },
                "fiducial_0p07mm": {
                    "x": 16.010,
                    "y": 0.0,
                    "z": 1.0
                },
            })
        self.assertNotIn("z", new["div_0p1mm"])

    def test_set_positions(self):
        cal_target.set_positions(self.store, "MR400", {
            "div_0p1mm": {
                "x": 1.0,
                "y": 2.0,
                "z": None
            },
            "div_0p01mm": {
                "x": 3.0
            },
        })
        self.assertEqual(cal_target.positions(self.store), {
            "div_0p1mm": {
                "x": 1.0,
                "y": 2.0
            },
            "div_0p01mm": {
                "x": 3.0
            },
        })

    def test_fiducial_site(self):
        cal_target.set_positions(
            self.store, "MR400", {
                "fiducial_0p15mm": {
                    "x": 10.0,
                    "y": 5.0
                },
                "fiducial_0p07mm": {
                    "x": 26.0,
                    "y": 5.0
                },
                "div_0p1mm": {
                    "x": -22.0,
                    "y": 5.0
                },
            })
        site = cal_target.fiducial_site(self.store, {"x": 26.1, "y": 5.0}, 0.5)
        self.assertEqual(site["point"], "fiducial_0p07mm")
        self.assertEqual(site["diameter_mm"], 0.07)
        self.assertAlmostEqual(site["distance_mm"], 0.1)
        # DIV isn't a dot; outside the radius isn't a site
        self.assertIsNone(
            cal_target.fiducial_site(self.store, {"x": -22.0, "y": 5.0}, 0.5))
        self.assertIsNone(
            cal_target.fiducial_site(self.store, {"x": 11.0, "y": 5.0}, 0.5))
        cal_target.set_selected(self.store, None)
        self.assertIsNone(
            cal_target.fiducial_site(self.store, {"x": 10.0, "y": 5.0}, 0.5))

    def test_unknown_point(self):
        with self.assertRaises(ValueError):
            cal_target.set_position(self.store, "MR400", "nope", {"x": 1.0})
        with self.assertRaises(ValueError):
            cal_target.set_position(self.store, None, "div_0p1mm", {"x": 1.0})


if __name__ == "__main__":
    unittest.main()
