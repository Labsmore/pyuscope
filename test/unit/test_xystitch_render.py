from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from uscope.imagep.xystitch_render import bands, geometry


class TestRGBRenderer(unittest.TestCase):
    def test_rotate_and_crop(self):
        rng = np.random.default_rng(31)
        # The overlap and the crop both cross a 512-row band boundary.
        image = rng.integers(0, 256, (907, 170, 3), dtype=np.uint8)
        tiles = [(0, 0, "top.png", 0., 0.), (307, 0, "bottom.png", 0., 0.)]
        size = 170, 600
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for y, _, name, _, _ in tiles:
                cv2.imwrite(str(directory / name), image[y:y+600])
            for angle in (0, 90, 180, 270):
                expected = np.rot90(image, angle // 90)[:, :, ::-1]
                wh, extent, positions = geometry(size, tiles, angle)
                self.assertEqual(wh, expected.shape[1::-1])
                crop = (7, 12, wh[0] - 5, wh[1] - 1)
                stream = bands(directory, size, extent, positions, crop,
                               np.ones((600, 170), np.float32), lambda _: None)
                np.testing.assert_array_equal(np.vstack(list(stream)),
                                              expected[12:-1, 7:-5])

    def test_subpixel_sign(self):
        tiles = [(0, 0, "a", 0., 0.), (20, 35, "b", -.3, .2)]
        _, _, positions = geometry((50, 40), tiles)
        x, y, matrix = positions["b"]
        np.testing.assert_allclose(matrix[:, 2] + [x, y], [35.3, 19.8])
