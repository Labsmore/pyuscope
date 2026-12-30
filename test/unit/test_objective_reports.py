"""Offline diagnostics and publishing, including negative controls."""
import csv
import json
from pathlib import Path
from types import SimpleNamespace
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from uscope.objective_eval import diagnostics, sequence, suite, results
from uscope.objective_eval.publish import publish
from uscope.objective_eval.archive import ArchiveError, archive_directory
from uscope.objective_eval.run import EvalRun, comparison_path, run_root


class TestSuite(unittest.TestCase):

    def assert_archive(self, directory):
        root = Path(directory)
        with tarfile.open(str(root) + '.tar.xz', 'r:xz') as tar:
            expected = {p.relative_to(root.parent).as_posix()
                        for p in root.rglob('*')} | {root.name}
            self.assertEqual(set(tar.getnames()), expected)
            for member in tar:
                if member.isfile():
                    self.assertEqual(tar.extractfile(member).read(),
                                     (root.parent / member.name).read_bytes())

    def test_archive_refresh_and_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'run.20x'
            root.mkdir()
            pdf = root / 'report.pdf'
            pdf.write_bytes(b'first')
            archive = archive_directory(root)
            before = archive.read_bytes()
            pdf.write_bytes(b'new')
            with patch.object(tarfile.TarFile, 'add', side_effect=OSError('disk full')):
                with self.assertRaises(ArchiveError):
                    archive_directory(root)
            self.assertEqual(archive.read_bytes(), before)
            self.assertEqual(set(Path(folder).iterdir()), {root, archive})
            with patch("shutil.which", return_value=None):
                archive_directory(root)
            self.assert_archive(root)

    def test_archive_failure_preserves_successful_report(self):
        from uscope.objective_eval.report import finish_report
        with tempfile.TemporaryDirectory() as folder:
            run = EvalRun.create(folder, 'Lens', dict(config=sequence.default_config()))
            run.finish('ok')
            log = Mock()
            with patch('uscope.objective_eval.publish.archive_directory',
                       side_effect=ArchiveError('archive failed')), patch(
                           'uscope.objective_eval.report.status_page') as fallback:
                finish_report(run, log)
            fallback.assert_not_called()
            self.assertTrue(Path(run.path, 'report.pdf').is_file())
            log.assert_called_with('WARNING: archive failed')

    def test_low_space_preserves_report_and_previous_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'run'
            root.mkdir()
            (root / 'report.pdf').write_bytes(b'pdf')
            archive = archive_directory(root)
            before = archive.read_bytes()
            (root / 'images').mkdir()
            (root / 'images/frame.png').write_bytes(b'png')
            with patch('shutil.disk_usage', return_value=SimpleNamespace(free=1024**3)), \
                    patch('uscope.objective_eval.archive._package') as package:
                with self.assertRaisesRegex(ArchiveError, 'Insufficient space'):
                    archive_directory(root)
                package.assert_not_called()
            self.assertEqual(archive.read_bytes(), before)
            self.assertEqual((root / 'report.pdf').read_bytes(), b'pdf')
            self.assertEqual((root / 'images/frame.png').read_bytes(), b'png')

    def test_status_archive(self):
        from uscope.objective_eval.report import finish_report
        with tempfile.TemporaryDirectory() as folder:
            run = EvalRun.create(folder, 'stopped')
            run.finish('aborted')
            finish_report(run, Mock())
            self.assertTrue(Path(run.path, 'report.pdf').exists())
            self.assert_archive(run.path)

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

    def test_relative_z(self):
        positions = {suite.DOT: dict(z=-43), suite.BIG: dict(z=-43.2),
                     suite.DIV: dict(z=-43.41)}
        offsets = suite.focus_offsets(positions)
        self.assertAlmostEqual(offsets['ruler_x'], -.41)
        self.assertAlmostEqual(offsets['crosshairs'], -.41)
        self.assertAlmostEqual(offsets['dot150'], -.2)
        self.assertEqual(offsets['dot70'], 0)
        positions[suite.DIV].clear()
        with self.assertRaises(ValueError):
            suite.focus_offsets(positions)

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

    def test_channel_mtf(self):
        disk = np.zeros((256, 256), np.uint8)
        cv2.circle(disk, (128, 128), 70, 200, -1)
        rgb = np.stack([cv2.GaussianBlur(disk, (0, 0), sigma)
                        for sigma in (1, 1.5, 2)], axis=2)
        fit = diagnostics.fiducial.circular_mtf(rgb, response=True)
        self.assertEqual(len(fit['response']), 129)
        self.assertAlmostEqual(fit['response'][0], 1)
        self.assertEqual(fit['mtf50'], diagnostics.fiducial.circular_mtf(rgb)['mtf50'])
        values = diagnostics.channel_mtf(rgb)
        self.assertGreater(values['red_mtf50'], values['green_mtf50'])
        self.assertGreater(values['green_mtf50'], values['blue_mtf50'])
        self.assertEqual(diagnostics.channel_mtf(disk), {})
        rgb[:, :, 2] = 0
        self.assertEqual(diagnostics.channel_mtf(rgb),
                         dict(values, blue_mtf50=None))

    def test_channel_summary(self):
        with tempfile.TemporaryDirectory() as root:
            run = EvalRun.create(root, "RGB", dict(config=dict(grid_n=3)))
            run.finish('ok')
            d = dict(crosshairs={}, sites={
                'x1y1': dict(direction={}, red_mtf50=.2, green_mtf50=.15,
                             blue_mtf50=None),
                'x0y0': dict(direction={}, red_mtf50=.1, green_mtf50=.13,
                             blue_mtf50=.12)})
            with patch.object(results, 'analyze_run', return_value={}), patch.object(
                    results, 'cached', return_value=d):
                row = results.load(run.path).row
                self.assertAlmostEqual(row['red_mtf50'], .15)
                self.assertEqual(row['center_red_mtf50'], .2)
                self.assertIsNone(row['center_blue_mtf50'])
                self.assertEqual(row['blue_mtf50'], .12)
                self.assertIsNone(row['green_mtf50_lp_mm'])
                d['scale'] = dict(checked_um_per_pixel=.25,
                                  ruler_um_per_pixel=[.25, .25])
                self.assertAlmostEqual(
                    results.load(run.path).row['green_mtf50_lp_mm'], 560)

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

    def test_shifted_registration(self):
        def run(x):
            config = sequence.comprehensive_preset(.42)
            m = dict(microscope=dict(serial="M"), motion=dict(step=1),
                     imager=dict(auto_exposure=False), slide=dict(target='MR400'),
                     start=dict(x=x, y=1), config=config,
                     results=dict(dot_check=dict(expected_px=300, measured_px=310)),
                     field=dict(center=dict(x=x, y=1),
                                probe_um_per_pixel=dict(x=.22, y=.22)))
            pairs = {f"x{i}y{j}": (6, .16) for i in range(3) for j in range(3)}
            return SimpleNamespace(m=m, cfg=config, a=dict(grid_extent=.55),
                                   row=dict(scale_um_px=.22, rated_na=.42,
                                            nominal_mag=20, center_z_mm=3),
                                   pairs=pairs, notes=[])

        from uscope.objective_eval.publish import missing_code
        ref = run(1)
        ref.code = '01'
        results.match(ref, ref)
        self.assertAlmostEqual(ref.row['estimated_na'], .42)
        for key in ('na_error', 'na_error_pct'):
            self.assertIsNone(ref.row[key])
            self.assertEqual(missing_code(ref, key), 'N/A')
        shifted = run(1.175)
        results.match(ref, shifted)
        self.assertAlmostEqual(shifted.row['estimated_na'], .42)
        self.assertAlmostEqual(shifted.row['na_error'], 0)
        self.assertIsNone(shifted.row['parfocal_um'])
        self.assertFalse(shifted.row['registration_match'])
        shifted.m['field'].pop('probe_um_per_pixel')
        results.match(ref, shifted)
        self.assertIsNone(shifted.row['estimated_na'])
        for change in ('grid_extent', 'camera', 'target'):
            item = run(2)
            if change == 'grid_extent':
                item.a['grid_extent'] = .6
            elif change == 'camera':
                item.m['imager']['exposure'] = 12
            else:
                item.cfg['primary'] = 'fiducial_0p15mm'
            results.match(ref, item)
            self.assertIsNone(item.row['estimated_na'])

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
                muted = set()
                for call in tables.call_args_list:
                    self.assertEqual(call.args[1][1:], codes)
                    for row, column in call.kwargs['muted']:
                        self.assertEqual(column, 1)
                        muted.add(call.args[2][row - 1][0])
                self.assertEqual(muted, {
                    'Reference-scaled mag. (×)', 'MTF-equivalent NA',
                    'Focus-width-equivalent NA', 'Combined estimated NA',
                    'NA error', 'NA error (%)', 'Parfocal offset* (µm)'
                })
                for call in charts.call_args_list:
                    self.assertEqual(call.args[1], group)
            book.c.save()

    def test_run_notes(self):
        from uscope.objective_eval.publish import Book
        notes = "Setup A, <test>\n" + "a" * 250 + "\nrepeat\n" * 50 + "Final line"
        with tempfile.TemporaryDirectory() as root:
            run = EvalRun.create(root, 'Lens',
                                 dict(config=sequence.default_config(),
                                      objective=dict(label='Lens', notes=notes)))
            run.finish('ok')
            item = results.load(run.path)
            book = Book(Path(root) / 'notes.pdf', Path(root))
            with patch.object(book, 'text', wraps=book.text) as output:
                book.overview(item)
            book.c.save()
            self.assertGreater(book.page, 2)
            self.assertIn('Final line', [call.args[2] for call in output.call_args_list])
            pdf = publish([run.path], individual=True)
            self.assert_archive(run.path)
            with pdf.with_suffix('.csv').open(newline='') as f:
                self.assertEqual(next(csv.DictReader(f))['run_notes'], notes)
            data = json.loads(pdf.with_suffix('.json').read_text())
            self.assertEqual(data[0]['metrics']['run_notes'], notes)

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
            self.assert_archive(output)
            self.assertTrue(pdf.read_bytes().startswith(b'%PDF'))
            self.assertTrue(list((output / 'comparison-graphs').glob('*.png')))
            rows = json.loads((output / 'comparison.json').read_text())
            self.assertEqual(len(rows), 2)
            self.assertIsNone(rows[-1]['metrics']['na_width_proxy'])
            self.assertIn('withheld', rows[-1]['metrics']['warnings'])
            run.finish('failed')
            with self.assertRaises(ValueError):
                results.load(run.path)
