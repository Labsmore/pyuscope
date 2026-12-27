import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np
import tifffile

from uscope.imagep import pushbroom_stitch
from uscope import stitch


class TestSweepStitch(unittest.TestCase):
    def test_pyramid(self):
        # Uneven row lengths, imperfect stage calibration and partial edge
        # blocks at all resolutions. A circle mask need not fill its corners.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rng = np.random.default_rng(32)
            world = rng.integers(20, 245, (1203, 1621), dtype=np.uint8)
            files = {}
            for col, row in ((1, 0), (2, 0), (0, 1), (1, 1), (2, 1)):
                x, y = col * 477, row * 469
                name = f'c{col:03d}_r{row:03d}.png'
                cv2.imwrite(str(root / name), world[y:y+700, x:x+650])
                files[name] = dict(col=col, row=row,
                                   position=dict(x=col * .48, y=-row * .47))
            scan = dict(status="complete", files=files,
                        pconfig=dict(imager=dict(final_wh_hint=[650, 700],
                                                 x_view=.65),
                                     pushbroom=dict(fovs=1)))
            scan["points-xy3p"] = dict(points_to_generate=5)
            (root / "uscan.json").write_text(json.dumps(scan))
            engine = stitch.get_engine("pushbroom")
            self.assertIsNone(engine.can_stitch(tmp))
            out = stitch.run(engine, tmp, tmp, log=lambda msg: None)
            self.assertEqual(engine.status(tmp)["state"], "done")
            with tifffile.TiffFile(out) as tif:
                self.assertTrue(tif.is_bigtiff)
                self.assertTrue(tif.pages[0].is_tiled)
                levels = tif.series[0].levels
                self.assertEqual(len(levels), 3)
                im = levels[0].asarray()
                self.assertEqual(im.shape, (1169, 1604, 3))
                self.assertLess(im[:350, :350].mean(), 1)
                self.assertGreater(np.corrcoef(
                    im[500:, :, 0].ravel(), world[500:1169, :1604].ravel()
                )[0, 1], .99)
                self.assertEqual(levels[2].asarray().shape, (293, 401, 3))
            scan["status"] = "aborted"
            with self.assertRaises(ValueError):
                pushbroom_stitch.read_grid(scan, root)
            scan["status"] = "complete"
            (root / name).unlink()
            with self.assertRaises(FileNotFoundError):
                pushbroom_stitch.read_grid(scan, root)

    def test_single_tile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "c000_r000.png"
            for w, h in ((251, 255), (701, 543)):
                with self.subTest(size=(w, h)):
                    cv2.imwrite(str(path), np.full((h, w, 3), (30, 90, 180),
                                                   dtype=np.uint8))
                    out = pushbroom_stitch.stitch_grid(
                        {(0, 0): (path, np.array([123., 456.]))},
                        (w, h), 1000, root, log=lambda msg: None)
                    image = tifffile.imread(out)
                    self.assertEqual(image.shape, (h, w, 3))
                    np.testing.assert_allclose(image.mean(axis=(0, 1)),
                                               [180, 90, 30], atol=2)
                    self.assertTrue((root / "overview.jpg").is_file())

    def test_blank(self):
        im = np.zeros((400, 600), np.uint8)
        self.assertIsNone(pushbroom_stitch.displacement(im, im, (450, 0)))
        self.assertIsNone(pushbroom_stitch.displacement(im, im, (600, 0)))
