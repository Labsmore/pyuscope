"""Offline diagnostics and publishing, including negative controls."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from uscope.objective_eval import diagnostics, sequence, suite, results
from uscope.objective_eval.publish import publish
from uscope.objective_eval.run import EvalRun, comparison_path, run_root


class TestSuite(unittest.TestCase):

    def test_output_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            microscope = Mock()
            microscope.bc.get_data_dir.return_value = tmp
            root = Path(tmp).resolve() / "objective_eval"
            runs = Path(run_root(microscope))
            self.assertTrue(runs.is_dir())
            self.assertEqual(runs.resolve(), root)
            with patch.dict("os.environ", PYUSCOPE_DATA_DIR=tmp):
                self.assertEqual(comparison_path("imported", "test").parent.resolve(),
                                 root)
            comparison = comparison_path(runs / "run", "Test 20x")
            self.assertEqual(comparison.parent, root)
            self.assertRegex(comparison.name,
                             r"^\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_objective-compare_test_20x$")

    def test_plan(self):
        cfg = sequence.comprehensive_preset(.42, 1.25)
        cfg["flat_grid"] = True
        counts = sequence.plan_counts(cfg)
        self.assertEqual(counts["crosshairs"], 76)
        self.assertEqual(counts["scale"], 84)
        self.assertEqual(counts["flat_grid"], 25)
        rect = [dict(x=1, y=2), dict(x=3, y=5)]
        pts = suite.flat_points(rect)
        self.assertEqual([pts[0], pts[-1]], rect)
        self.assertEqual(pts[12], dict(x=2, y=3.5))
        for change in (dict(grid_n=1), dict(autofocus=True),
                       dict(dot_mode=False), dict(steps=['clear'])):
            with self.assertRaises(ValueError):
                sequence.normalize_config(dict(cfg, **change))

    def test_safe_travel(self):
        positions = {
            suite.DOT: dict(x=96, y=112),
            suite.BIG: dict(x=80, y=112),
            suite.DIV: dict(x=65.56, y=112)
        }
        job = SimpleNamespace(target="MR400",
                              autofocus_enabled=False,
                              objective={'magnification': 20},
                              positions=positions,
                              session=Mock(),
                              config=sequence.comprehensive_preset(.42, 1.25))
        suite.validate(job)
        p = suite.locations(positions, dict(x=96.01, y=112.02))
        self.assertEqual(p["dot70"], dict(x=96.01, y=112.02))
        self.assertAlmostEqual(p["dot150"]["x"], 80.01)
        job.config['flat_grid'] = True
        with self.assertRaises(ValueError):
            suite.validate(job)
        job.config['flat_grid'] = False
        positions[suite.DIV]['x'] = 30
        with self.assertRaises(ValueError):
            suite.validate(job)
        with self.assertRaises(ValueError):
            suite.locations(positions, dict(x=94, y=112))

    def test_controls_restore(self):
        job = Mock()
        job._exposure.return_value = 30
        job._capture.side_effect = RuntimeError("stop")
        with self.assertRaises(RuntimeError):
            suite._exposures(job)
        job.imager_set_exposure.assert_called_with(30)

    def test_color_axis(self):

        def circle(dx, dy):
            a = np.zeros((256, 256), np.uint8)
            cv2.circle(a, (128 + dx, 128 + dy), 70, 200, -1)
            return cv2.GaussianBlur(a, (7, 7), 1)

        rgb = np.stack([circle(1, -3), circle(0, 0), circle(0, 1)], axis=2)
        d = dict(x=128, y=128, angle=0, diameter_px=140, axes=[140, 140])
        result = diagnostics.color_shift(rgb, d)
        self.assertAlmostEqual(result['dy_px'], -4, delta=.1)
        self.assertAlmostEqual(result['dx_px'], 1, delta=.1)
        self.assertIsNone(diagnostics.color_shift(rgb[:, :, 0], d))
        self.assertIsNone(diagnostics.color_shift(rgb, dict(d, x=73)))
        x = np.arange(400)
        waves = np.stack(
            [100 + 50 * np.cos(.05 * np.pi * (x - d)) for d in (2, 0, -1)],
            axis=-1)
        self.assertAlmostEqual(
            diagnostics.ruler_shift(np.tile(waves, (40, 1, 1)), 'x', 40), 3)

    def test_combined_crosshair(self):
        from uscope.objective_eval.compare import analyze_stationary
        with tempfile.TemporaryDirectory() as root:
            run = EvalRun.create(root, "combined")
            run.manifest.update(
                config=dict(dot_mode=True, z_range_um=15),
                stationary_config=dict(stationary=True, z_range_um=11.25,
                                       z_step_um=1.25, motion_limit_px=5),
                objective=dict(label="lens", serial="OBJ-041"),
                imported_measurements=dict(serial="OBJ-041", rated_na=.28,
                                           scale=dict(checked_um_per_pixel=.22, ruler_um_per_pixel=[.22, .22])))
            run.add_capture("original", step="superseded_stationary",
                            array=np.zeros((16, 16), np.uint8))
            run.add_capture("repeat", step="stationary", dz_um=0, attempt=0,
                            array=np.zeros((16, 16), np.uint8))
            with patch("uscope.objective_eval.compare.lattice") as lattice:
                analyze_stationary(run)
                lattice.measure.assert_called_once()
                self.assertEqual(lattice.summarize.call_args.args[1], 19)
            run.finish("ok")
            with patch.object(results, "analyze_run", return_value={}), \
                 patch.object(results, "cached", return_value=dict(crosshairs={})):
                item = results.load(run.path)
                self.assertEqual(item.row["rated_na"], .28)
                self.assertEqual(item.row["scale_um_px"], .22)
                run.manifest["imported_measurements"]["serial"] = "OBJ-021"
                run.save()
                with self.assertRaisesRegex(ValueError, "serial mismatch"):
                    results.load(run.path)

    def test_retry_limits(self):
        self.assertEqual(
            sequence.comprehensive_preset(.42, 1.25)["stationary_attempts"], 4)
        with self.assertRaises(ValueError):
            sequence.normalize_config(dict(stationary_attempts=0))

    def test_texture(self):
        self.assertIsNone(diagnostics.target_texture(None, {}))
        with tempfile.TemporaryDirectory() as root:
            run = EvalRun.create(root, 'test')
            sites = {}
            for i in range(5):
                g = np.zeros((400, 400), np.uint8)
                cv2.circle(g, (200 + i, 200), 150, 190, -1)
                cv2.circle(g, (166 + i, 202), 6, 110, -1)
                rec = run.add_capture(str(i), array=g)
                sites[i] = dict(file=rec['fn'])
            t = diagnostics.target_texture(run, sites)
            self.assertGreater(t['aligned'], .99)
            self.assertLess(abs(t['displaced'] or 0), .5)

    def test_no_failed_stack(self):
        self.assertEqual(diagnostics.grid_stats(dict(reason='gap')), {})
        arms = [
            dict(axis=k, residual_um=z)
            for k, z in zip("xyxy", (3, -3, 4, -2))
        ]
        self.assertEqual(
            diagnostics.grid_stats(dict(arms=arms))['split_um'], 6)

    def test_large_comparison(self):
        from uscope.objective_eval import plots
        from uscope.objective_eval.publish import Book
        group = []
        for i in range(13):
            peak = dict(field=[0, 0], sweep_scores=[1, 2, 1],
                        sweep_dz_um=[-1, 0, 1], best_dz_um=0)
            group.append(SimpleNamespace(
                code=f"{i+1:02}", short="same label",
                row=dict(label="same label", serial="", mtf50_cy_px=.1,
                         mtf50_lp_mm=400+i, width_um=5),
                a=dict(grid=dict(positions=dict(center=peak))),
                d=dict(crosshairs=dict(vertical=[1], horizontal=[2]),
                       sites=dict(center=dict(color=dict(dy_px=3)))),
                pairs=dict(center=(5, .1))))
        codes = [q.code for q in group]
        with patch.object(plots, "save", side_effect=lambda fig, path: fig):
            center, sites = plots.focus(group, None).axes
            self.assertEqual([line.get_label() for line in center.lines], codes)
            self.assertEqual(len(sites.collections), len(group))
            cross, color = plots.orientation(group, None).axes
            self.assertEqual(len(cross.collections), 2 * len(group))
            self.assertEqual(len(color.collections), len(group))
            for ax in plots.performance(group, None).axes:
                self.assertEqual(len(ax.patches), len(group))
            group[-1].pairs = {}
            group[-1].a = {}
            center, sites = plots.focus(group, None).axes
            self.assertEqual(center.lines[-1].get_label(), "13 N/A")
            self.assertEqual(sites.texts[-1].get_text(), "N/A")
        with tempfile.TemporaryDirectory() as tmp:
            book = Book(Path(tmp) / "test.pdf", Path(tmp))
            with patch.object(book, "chart") as charts, patch.object(
                    book, "table", wraps=book.table) as tables:
                book.compare(group)
                for call in tables.call_args_list:
                    self.assertEqual(call.args[1][1:], codes)
                for call in charts.call_args_list:
                    self.assertEqual(call.args[1], group)
            book.c.save()

    def test_publish(self):
        with tempfile.TemporaryDirectory() as root:
            for i in range(2):
                run = EvalRun.create(
                    root, 'Lens' + str(i),
                    dict(config=sequence.default_config(),
                         objective=dict(label='Lens' + str(i), na=.42),
                         imager=dict(width=64, height=64)))
                run.add_capture("clear",
                                array=np.full((64, 64), 120, np.uint8),
                                step="clear")
                run.finish("ok")
                if not i: first = run
            output = Path(root) / 'compare'
            pdf = publish([first.path, run.path], output)
            self.assertTrue(pdf.read_bytes().startswith(b'%PDF'))
            self.assertTrue(list((output / 'comparison-graphs').glob('*.png')))
            rows = json.loads((output / 'comparison.json').read_text())
            self.assertEqual(len(rows), 2)
            self.assertIsNone(rows[-1]['metrics']['na_width_proxy'])
            self.assertIn('withheld', rows[-1]['metrics']['warnings'])
            run.finish('failed')
            with self.assertRaises(ValueError):
                results.load(run.path)
