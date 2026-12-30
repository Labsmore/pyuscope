"""IR scan processing and local xystitch handoff without hardware."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from uscope import fiji_stitch, xystitch
from uscope.imagep import ir_die
from uscope.imagep.streams import DirCSIP
from utils.ir_die_views import render_view


class TestIRDie(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scan = {"ir_die": {"flip_x": True}, "status": "complete",
                     "files": {}}
        self.a = np.full((64, 80), 31.5, np.float32)
        self.b = self.a.copy()
        self.b[:, 3:11] += 40
        for col in range(2):
            name = f"c{col:03d}_r000"
            self.scan["files"][name + ".tif"] = dict(
                col=col, row=0, position=dict(x=col * .06, y=0))
            src = self.root / "ir_pairs" / name
            src.mkdir(parents=True)
            (src / "capture.json").write_text(json.dumps(
                dict(pairs=ir_die.led_pairs())))
            for i, a in enumerate((self.a, self.b), 1):
                self.assertTrue(cv2.imwrite(str(src / f"pair_{i}.png"),
                                            np.rint(a * 257).astype(np.uint16)))
        (self.root / "uscan.json").write_text(json.dumps(self.scan))

    def test_texture_preserves_opposite_contrast(self):
        detail = np.full((17, 24), 128, np.uint8)
        detail[::2, :8] = 88
        detail[1::2, :8] = 168
        ir_die.save_texture(self.root, detail)
        thumb = cv2.imread(str(self.root / "texture.jpg"), 0)
        self.assertEqual(thumb.shape, (3, 3))
        self.assertAlmostEqual(int(thumb[0, 0]), 90, delta=3)
        self.assertLess(int(thumb[0, 2]), 4)

    def test_pipeline(self):
        ip = DirCSIP(Mock(), str(self.root), engines=["xystitch-local"],
                     configj=dict(keep_intermediates=False, write_html_viewer=False))
        with patch("uscope.imagep.streams.config.bc") as bc, \
                patch.object(ip, "stitch") as run:
            bc.qr_regex.return_value = None
            ip.run()
        detail = str(self.root / "ir_detail")
        run.assert_called_once_with("xystitch-local", detail)
        self.assertEqual(fiji_stitch.find_image_dir(str(self.root)), detail)
        self.assertEqual({k for k, _ in xystitch.scan_inputs(detail)},
                         set(self.scan["files"]) | {"uscan.json"})
        self.assertTrue((self.root / "ir_pairs/c000_r000/pair_1.png").exists())
        a, b = (np.rint(im * 257) / 257 for im in (self.a, self.b))
        expected = ir_die.fuse(a, b, include_sum=True)
        for folder, data in zip(("ir_detail", "ir_views/mask",
                                 "ir_views/reference", "ir_views/common"), expected):
            actual = cv2.imread(str(self.root / folder / "c000_r000.tif"), -1)
            np.testing.assert_array_equal(actual, data[:, ::-1])

        report = json.loads((self.root / "ir_views/processing.json").read_text())
        self.assertIsNone(report["baseline"])
        self.assertEqual(set(report["tiles"]), set(self.scan["files"]))
        tile = report["tiles"]["c000_r000.tif"]
        self.assertEqual(tile["masked_fraction"], np.mean(expected[1] >= 128))
        np.testing.assert_allclose(tile["pair_means"], [a.mean(), b.mean()])

    def test_misplaced_pair(self):
        path = self.root / "ir_pairs/c000_r000/capture.json"
        path.write_text(json.dumps(dict(pairs=ir_die.led_pairs(),
                                        position=dict(x=.06, y=0))))
        with self.assertRaisesRegex(ValueError, "position"):
            ir_die.process_scan(self.root, self.scan)

    def test_incomplete_grid(self):
        self.scan["points-xy2p"] = dict(points_to_generate=3, points_generated=2)
        with self.assertRaisesRegex(ValueError, "tile count"):
            ir_die.process_scan(self.root, self.scan)

    def test_recipe_matches(self):
        for key, value in (("die_axis", 2), ("die_frames", 4), ("brightness", 99)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Inconsistent IR"):
                ir_die.process_scan(self.root, dict(self.scan, ir_die={key: value}))

    def test_wrong_count(self):
        self.scan["image-capture"] = {"captured": 3}
        with self.assertRaisesRegex(ValueError, "count"):
            ir_die.process_scan(self.root, self.scan)

    def test_missing_plane(self):
        (self.root / "ir_pairs/c001_r000/pair_2.png").unlink()
        with self.assertRaises(FileNotFoundError):
            ir_die.process_scan(self.root, self.scan)
        self.assertFalse((self.root / "ir_detail").exists())

    def test_mixed_axes(self):
        (self.root / "ir_pairs/c001_r000/capture.json").write_text(
            json.dumps(dict(pairs=ir_die.led_pairs(3))))
        with self.assertRaisesRegex(ValueError, "axes"):
            ir_die.process_scan(self.root, self.scan)

    def test_wrong_depth(self):
        path = self.root / "ir_pairs/c000_r000/pair_2.png"
        cv2.imwrite(str(path), self.a.astype(np.uint8))
        with self.assertRaisesRegex(ValueError, "16-bit"):
            ir_die.process_scan(self.root, self.scan)

    def test_replay_geometry(self):
        detail = ir_die.process_scan(self.root, self.scan)
        job = self.root / "xystitch"
        xystitch.init_job(str(job), xystitch.scan_inputs(detail), "test", {})
        (job / "out").mkdir()
        (job / "out/out.pto").write_text("solved")
        (job / "status.json").write_text('{"state": "done"}')

        def run(cmd, cwd, check):
            self.assertEqual(cmd, ["xy-ts", *args, "out.pto"])
            self.assertEqual((cwd / "out.pto").read_text(), "solved")
            for name in self.scan["files"]:
                self.assertTrue((cwd / name).samefile(
                    self.root / "ir_views/common" / name))
            (cwd / "single").mkdir()
            (cwd / "single/out.jpg").write_bytes(b"output")

        with patch("utils.ir_die_views.subprocess.run", side_effect=run):
            for args in ([], ["--blend", "feather"]):
                if args:
                    (job / "status.json").write_text('{"state":"done","blend":"feather"}')
                self.assertEqual(render_view(self.root, "common").read_bytes(), b"output")


class TestIRFocus(unittest.TestCase):
    def test_common_cells_and_peak(self):
        from uscope.imagep import ir_focus
        z = np.linspace(.04, -.04, 9)
        scores = []
        for height in z:
            val = np.full(12, 1 - 100 * (height - .004)**2)
            valid = np.ones(12, dtype=bool)
            valid[0] = False
            val[0] = 1e6
            scores.append((valid, val))
        self.assertAlmostEqual(ir_focus.peak(z, scores), .004)
        self.assertIsNone(ir_focus.peak(z[:3], scores[:3]))
        a = np.full((256, 256), 80., np.float32)
        self.assertIsNone(ir_focus.peak(z, [ir_focus.texture(a, a)] * len(z)))

    def test_fit(self):
        from uscope.imagep import ir_focus
        points = {(x, y): .001 * x - .0005 * y**2
                  for x in range(11) for y in range(7)}
        measured = {k: points[k] for k in ir_focus.sample_grid(points)}
        self.assertEqual(len(measured), 9)
        pred = ir_focus.fit(points, measured, .03)
        np.testing.assert_allclose(list(pred.values()), list(points.values()), atol=1e-9)
        with self.assertRaisesRegex(ValueError, "outside"):
            ir_focus.fit(points, measured, .01)
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            ir_focus.fit(points, {}, .03)

    def test_large_grid_avoids_background(self):
        from uscope.imagep import ir_focus
        points = {(x, y): 0 for x in range(12) for y in range(19)}
        sites = ir_focus.sample_grid(points)
        self.assertEqual(len(sites), 13)
        self.assertTrue(all(0 < x < 11 and 0 < y < 18 for x, y in sites))
        z = ir_focus.fit(points, {k: .01 for k in sites}, .1)
        np.testing.assert_allclose(list(z.values()), .01)

    def test_axis_detail(self):
        a = np.full((256, 512), 30., np.float32)
        a[:, 256:] = 180.
        a[:, ::12] += 20
        raw = ir_die.axis_detail(a)
        masked = ir_die.axis_detail(a, baseline=40.)
        self.assertGreater(raw[:, 350:].std(), 1)
        self.assertEqual(masked[:, 350:].std(), 0)
        self.assertGreater(masked[:, :120].std(), 1)

    def test_bright_perimeter(self):
        samples = [np.full(60, 19.), np.full(30, 40.), np.full(10, 210.)]
        baseline = ir_die._scan_baseline(samples)
        self.assertEqual(baseline, 38.)
        a = np.full((512, 512), 65., np.float32)
        a[:, 256:] = 180.
        _, mask, _ = ir_die.fuse(a, a, strong_mask=True, baseline=baseline)
        self.assertEqual(mask[256, 128], 0)
        self.assertEqual(mask[256, 384], 255)
        self.assertEqual(ir_die._scan_baseline([np.full(100, 19.)]), 19.)

    def test_strong_mask(self):
        a = np.full((640, 640), 30., np.float32)
        a[140:500, 140:500] = 135.
        b = a.copy()
        b[::6, :] += 10
        default, mask, ref = ir_die.fuse(a, b)
        strong, more, ref2 = ir_die.fuse(a, b, strong_mask=True)
        self.assertGreater(more[320, 320], mask[320, 320])
        np.testing.assert_array_equal(ref, ref2)
        self.assertLess(np.std(strong[280:360, 280:360]), np.std(default[280:360, 280:360]))
        np.testing.assert_array_equal(default[:30], strong[:30])


class TestIRGuard(unittest.TestCase):
    def test_exit_without_cleanup(self):
        """Terminate a simulated owner without running Python finally blocks."""
        import os
        import subprocess
        import sys
        import time
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / 'events'
            (Path(folder) / "lmled.py").write_text(f"""
class ILR:
    def __init__(self, serial_number):
        self.ident = dict(serial=serial_number)
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def off(self):
        with open({str(log)!r}, 'a') as f: print(self.ident['serial'], 'off', file=f)
    def set_iref(self, v):
        with open({str(log)!r}, 'a') as f: print(v, file=f)
""")
            env = dict(os.environ, PYTHONPATH=os.pathsep.join(
                [folder, str(Path(__file__).resolve().parents[2])]))
            code = """
from types import SimpleNamespace
from uscope.imager.ir_guard import guard
import os
with guard(SimpleNamespace(PRODUCT='ILR-USB', ident={'serial': 'test'}), 0):
    %s
"""
            for action in ("pass", "os._exit(0)"):
                subprocess.run([sys.executable, '-c', code % action],
                               check=True, cwd=folder, env=env, timeout=10)
                if action == "pass":
                    self.assertFalse(log.exists())
            for _ in range(100):
                if log.exists() and log.read_text().endswith('0\n'):
                    break
                time.sleep(.02)
            self.assertEqual(log.read_text(), "test off\n0\n")
