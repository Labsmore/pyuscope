#!/usr/bin/env -S uv run
"""Exercise the postprocessing CLI in disposable scan directories."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np
import piexif
from PIL import Image


class TestPostprocess(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scan = Path(tmp.name) / "test scan"
        self.scan.mkdir()
        self.world = np.random.default_rng(123).integers(
            10, 240, (360, 480, 3), dtype=np.uint8)

    def process(self):
        return subprocess.run(
            [sys.executable, "-m", "uscope.pprocess", "--microscope",
             "mock-grbl", "--no-stitch", "--threads", "1", str(self.scan)],
            env=dict(os.environ, PYUSCOPE_DATA_DIR=str(self.scan.parent / "data"),
                     PYUSCOPE_CONFIG=str(self.scan.parent / "none.j5"),
                     QT_QPA_PLATFORM="offscreen", OMP_NUM_THREADS="1"),
            capture_output=True, text=True, timeout=60)

    @unittest.skipUnless(shutil.which("enfuse") and shutil.which("align_image_stack"),
                         "requires Enfuse and Hugin")
    def test_stack_images(self):
        from PIL import ImageFilter

        image = Image.fromarray(self.world)
        for i in range(3):
            image.filter(ImageFilter.GaussianBlur(i * .5)).save(
                self.scan / f"c000_r000_z{i:02d}.jpg")
        result = self.process()
        self.assertEqual(result.returncode, 0, result.stderr)
        with Image.open(self.scan / "stack/c000_r000.jpg") as merged:
            merged.load()
        self.assertTrue((self.scan / "processing.json").exists())

    @unittest.skipUnless(shutil.which("luminance-hdr-cli"), "requires Luminance HDR")
    def test_hdr_retry(self):
        for i in range(3):
            image = Image.fromarray(self.world // (2 ** (2 - i)))
            image.save(self.scan / f"c000_r000_h{i:02d}.jpg")
        failed = self.process()
        self.assertNotEqual(failed.returncode, 0)
        receipt = json.loads((self.scan / "stitch.json").read_text())
        status = receipt["engines"]["processing"]
        self.assertEqual(status["state"], "failed")
        self.assertIn("hdr-luminance", status["error"])
        self.assertIn("c000_r000.jpg", status["error"])
        self.assertFalse((self.scan / "processing.json").exists())

        # Same exposure, ISO and aperture tags as the capture pipeline.
        for i, path in enumerate(sorted(self.scan.glob("*.jpg"))):
            exif = {34850: 1, 33434: (1000 * 2**i, 1000000),
                    34855: 1, 33437: (1, 1)}
            piexif.insert(piexif.dump({"Exif": exif}), str(path))
        retry = self.process()
        self.assertEqual(retry.returncode, 0, retry.stderr)
        with Image.open(self.scan / "hdr/c000_r000.jpg") as image:
            image.load()
        self.assertTrue((self.scan / "processing.json").exists())


@unittest.skipUnless(os.path.isdir("test/stitch"),
                     "test/stitch data not present (run from repo root)")
class TestCommon(unittest.TestCase):
    def process_scan(self, directory):
        with tempfile.TemporaryDirectory() as tmp:
            scan = Path(tmp) / Path(directory).name
            shutil.copytree(directory, scan, ignore=shutil.ignore_patterns(
                "hdr", "stack", "correct", "processing.json", "stitch.json"))
            subprocess.check_call([sys.executable, "-m", "uscope.pprocess",
                                   "--no-stitch", str(scan)])

    def test_hdr(self):
        self.process_scan("test/stitch/test-hdr_img1-hdr3")
        self.process_scan("test/stitch/test-hdr_img4-hdr3")

    def test_stack(self):
        self.process_scan("test/stitch/test-stack_img1-stack2")
        self.process_scan("test/stitch/test-stack_img1-stack10")


if __name__ == "__main__":
    unittest.main()
