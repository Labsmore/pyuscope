import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from uscope.cal.analysis import flat_check as fc
from uscope.objective_eval import campaign as c
from uscope.objective_eval.job import ObjectiveEvalJob
from uscope.objective_eval.run import read_run_json


class Checks(unittest.TestCase):

    def test_json(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "manifest.json"
            for text in ('{"a":1}', '{a:1,}'):
                path.write_text(text)
                self.assertEqual(read_run_json(path), {"a": 1})

    def test_pair(self):
        a = {f"x{i}y{j}": (6, .16) for i in range(3) for j in range(3)}
        b = dict.fromkeys(a, (12, .08))
        del b["x0y0"]
        result = c.paired(a, b, .2, .25, .42)
        self.assertEqual(result["paired_sites"], 8)
        self.assertAlmostEqual(result["na_mtf_proxy"], .168)
        self.assertAlmostEqual(result["na_width_proxy"], .42 / 2**.5)
        del b["x1y1"]
        self.assertIsNone(c.paired(a, b, .2, .25, .42)["na_width_proxy"])

    def test_separate_proxy_coverage(self):
        ref = {f"x{i}y{j}": (6, .16) for i in range(3) for j in range(3)}
        test = dict(ref, x1y1=(None, .14), x0y0=(5, None))
        row = c.paired(ref, test, .2, .2, .4)
        self.assertEqual(row['paired_sites'], 7)
        self.assertEqual(row['paired_mtf_sites'], 8)
        self.assertEqual(row['paired_width_sites'], 8)
        self.assertIsNone(row['na_width_proxy'])
        self.assertAlmostEqual(row['na_mtf_proxy'], .4)
        self.assertIsNone(row['estimated_na'])
        test['x1y1'] = (6, None)
        row = c.paired(ref, test, .2, .2, .4)
        self.assertIsNone(row['na_mtf_proxy'])
        self.assertAlmostEqual(row['na_width_proxy'], .4)

    def test_estimated_na(self):
        ref = {f"x{i}y{j}": (6, .16) for i in range(3) for j in range(3)}
        test = dict.fromkeys(ref, (24, .16))
        for rated, error, pct in ((.4, -.1, -25), (.25, .05, 20)):
            row = c.paired(ref, test, .2, .2, .4, rated)
            self.assertAlmostEqual(row["estimated_na"], .3)
            self.assertAlmostEqual(row["na_error"], error)
            self.assertAlmostEqual(row["na_error_pct"], pct)
        self.assertIsNone(c.paired(ref, test, .2, .2, .4)["na_error"])
        for scale in (None, .2):
            if scale:
                del test["x1y1"]
            row = c.paired(ref, test, .2, scale, .4, .4)
            for k in ("estimated_na", "na_error", "na_error_pct"):
                self.assertIsNone(row[k])

    def test_drift(self):
        m = {"z0": -43}
        g = dict(center_dz_um=1, drift_um=-4)
        self.assertAlmostEqual(c._delta(c._midpoint(m, g), -43), -1)
        g["drift_um"] = None
        self.assertIsNone(c._delta(c._midpoint(m, g), -43))

    def test_comparison(self):
        m = dict(run_id="test",
                 microscope=dict(serial="1"),
                 motion=dict(step=1),
                 imager=dict(width=960, height=960),
                 slide=dict(positions={}),
                 start=dict(x=1, y=2),
                 z0=-43,
                 objective=dict(na=.42, magnification=20),
                 field=dict(grid_extent=.5),
                 config=dict(grid_n=3,
                             grid_extent=.5,
                             primary="fiducial_0p07mm",
                             z_step_um=1,
                             motion_limit_px=5,
                             z_range_um=10))
        sites = {
            f"x{i}y{j}":
            dict(best_dz_um=0, width_um=6, circular_mtf=dict(mtf50=.16))
            for i in range(3)
            for j in range(3)
        }
        g = dict(center_dz_um=2, drift_um=-1, positions=sites)
        entries = [dict(serial=s, dot=s) for s in ('a', 'b')]
        data = [(m, dict(grid=g)), (dict(m, z0=-43.004), dict(grid=g))]
        with patch.object(c, '_load', side_effect=data):
            row = c.compare(entries)[1]
        self.assertAlmostEqual(row['provisional_parfocal_um'], -4)
        self.assertIsNone(row['median_mtf50_lp_mm'])
        self.assertEqual(row['paired_sites'], 9)
        with patch.object(c,
                          '_load',
                          side_effect=[
                              data[0],
                              (dict(m,
                                    field=dict(grid_extent=.3)), dict(grid=g))
                          ]):
            with self.assertRaisesRegex(ValueError, "matching"):
                c.compare(entries)

    def test_camera(self):
        a = dict(microscope=dict(serial="a"),
                 motion=dict(step=1),
                 imager=dict(exposure=10),
                 run_id="abc")
        with self.assertRaisesRegex(ValueError, "imager"):
            c._compatible(a, dict(a, imager=dict(exposure=20)))

    def test_flat(self):
        field = np.linspace(.6, 1, 100).reshape(10, 10)
        samples = [(i, j, (20 + i) * field) for i in range(5)
                   for j in range(5)]
        result = fc.check_tiles(samples)
        self.assertGreater(result["before_pct"], 30)
        self.assertLess(result["after_pct"], 1e-5)
        bad = [(r, k, v if (r + k) % 2 else v[::-1]) for r, k, v in samples]
        self.assertIn("warning", fc.check_tiles(bad))
        self.assertIsNone(fc.check_tiles(samples[:4]))
        self.assertIn("warning", fc.check_tiles([(0, 0, field * 0)]))

    def test_spot(self):
        field = np.full((240, 320, 3), 100, np.uint8)
        field[112:129, 152:169] = 90
        site = fc.dim_site(field)
        self.assertLessEqual(np.linalg.norm(np.subtract(site, (160, 120))), 1)
        self.assertAlmostEqual(fc.local_drop_pct(field, site), 10)
        self.assertIsNone(fc.dim_site(field[:30]))

    def probe(self, xs):

        def fail(msg):
            raise ValueError(msg)

        job = SimpleNamespace(config=dict(motion_limit_px=5),
                              sleep=lambda t: None,
                              check_running=lambda: None,
                              log=lambda msg: None,
                              _frame=lambda: (None, None),
                              _fail=fail)
        with patch('uscope.objective_eval.job.fiducial.locate',
                   side_effect=[dict(x=x, y=10, diameter_px=20)
                                for x in xs]) as detector:
            result = ObjectiveEvalJob._stable_probe(job)
            self.assertEqual(detector.call_count, len(xs))
            return result

    def test_motion(self):
        self.assertEqual(self.probe([1, 1, 2])['x'], 1)
        self.assertEqual(
            self.probe([1, 21, 1] * 2 + [1] * 3 + [21] * 6)['x'], 21)
        with self.assertRaisesRegex(ValueError, "stable"):
            self.probe([1, 21, 1] * 5)
