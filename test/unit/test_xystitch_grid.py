import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np
import tifffile

from uscope import stitch
from uscope.imagep import xystitch_grid


class TestGrid(unittest.TestCase):
    def test_overlap(self):
        a = np.full((400, 600, 3), 200, np.uint8)
        b = np.full_like(a, 100)
        self.assertIsNone(xystitch_grid._overlap_samples(a, b, (599, 0)))
        x, y = xystitch_grid._overlap_samples(a, b, (480, -10))
        np.testing.assert_allclose(x[:, 0], 1.6)
        np.testing.assert_allclose(y, np.log(.5))

    @unittest.skipUnless(importlib.util.find_spec("xystitch"), "requires xystitch")
    def test_sparse(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            rng = np.random.default_rng(36)
            world = rng.integers(70, 190, (1650, 2150), dtype=np.uint8)
            gain = np.linspace(.94, 1.06, 608)
            files, xy = {}, {}
            for r in range(4):
                for c in range(4):
                    if c == 0 and r == 0:
                        continue
                    x, y = 461*c + 9*r, 357*r - 12*c + 36
                    name = f"c{c:03d}_r{r:03d}.png"
                    files[name] = dict(col=c, row=r, position=dict(
                        x=.46*c, y=-.36*r))
                    xy[name] = [x, y]
                    cv2.imwrite(str(d/name), np.uint8(
                        world[y:y+480, x:x+608]*gain))
            pc = dict(imager=dict(final_wh_hint=[608, 480], x_view=.608))
            scan = dict(files=files, status="complete", pconfig=pc)
            scan["points-xy3p"] = dict(points_to_generate=len(xy))
            (d/"uscan.json").write_text(json.dumps(scan))
            engine = stitch.get_engine("xystitch-grid")
            out = stitch.run(engine, tmp, tmp, log=lambda msg: None)
            self.assertEqual(engine.status(tmp)["state"], "done")
            stats = json.loads((Path(out).parent/"registration.json").read_text())
            self.assertTrue(stats["illumination"]["applied"])
            self.assertEqual(stats["pairs_used"], stats["pairs_adjacent"])
            origin = np.min(list(xy.values()), axis=0)
            for name, pos in xy.items():
                np.testing.assert_allclose(stats["positions"][name], pos - origin, atol=1)
            with tifffile.TiffFile(out) as tif:
                self.assertTrue(tif.is_bigtiff)
                self.assertTrue(tif.pages[0].is_tiled)
            jxl_engine = stitch.get_engine("xystitch-grid-jxl")
            if not jxl_engine.unavailable():
                import imagecodecs
                jxl = Path(stitch.run(jxl_engine, tmp, tmp, log=lambda _: None))
                self.assertEqual(jxl.suffix, ".jxl")
                decoded = imagecodecs.jpegxl_decode(jxl.read_bytes())
                self.assertEqual(decoded.shape, (stats["height"], stats["width"], 3))
                self.assertTrue((jxl.parent/"overview.jpg").is_file())
                self.assertTrue(Path(out).is_file())
