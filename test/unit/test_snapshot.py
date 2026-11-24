#!/usr/bin/env -S uv run
"""
Qt free snapshot naming and capture (uscope/snapshot.py)
"""

import os
import shutil
import tempfile

_TMP_ROOT = tempfile.mkdtemp(prefix="pyuscope-test-snapshot-")
os.environ["PYUSCOPE_DATA_DIR"] = _TMP_ROOT
os.environ["PYUSCOPE_MICROSCOPE"] = "mock-grbl"
os.environ.setdefault("PYUSCOPE_MOCK_LATENCY", "0")

import re
import unittest

from PIL import Image

from uscope import snapshot
from uscope.config import get_usc
from uscope.session import HeadlessSession


def tearDownModule():
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


class TestNaming(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=_TMP_ROOT)

    def test_snapshot_fn(self):
        fn = snapshot.snapshot_fn(user="die",
                                  extension=".jpg",
                                  parent=self.dir)
        self.assertEqual(os.path.dirname(fn), self.dir)
        self.assertRegex(os.path.basename(fn),
                         r"^\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_die\.jpg$")

    def test_unique(self):
        fns = []
        for _i in range(3):
            fn = snapshot.snapshot_fn(user="die",
                                      extension=".tif",
                                      parent=self.dir)
            open(fn, "w").close()
            fns.append(fn)
        # Same second (almost always): numbered
        prefix = re.sub(r"\.tif$", "", fns[0])
        if fns[1].startswith(prefix):
            self.assertEqual(fns[1], prefix + "_1.tif")
            self.assertEqual(fns[2], prefix + "_2.tif")
        self.assertEqual(len(set(fns)), 3)

    def test_check_user_basename(self):
        snapshot.check_user_basename("die_1 top")
        for bad in ("", "../x", "a/b", "a\\b", ".hidden"):
            with self.assertRaises(ValueError, msg=bad):
                snapshot.check_user_basename(bad)


class TestOptions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.usc = get_usc()

    def test_jpg(self):
        options = snapshot.snapshot_processing_options(self.usc, "/x/a.jpg")
        self.assertEqual(
            options, {
                "save_filename": "/x/a.jpg",
                "save_quality": self.usc.imager.save_quality(),
                "scale_factor": self.usc.imager.scalar(),
                "plugins": {},
            })

    def test_tif_scalebar_qr(self):
        options = snapshot.snapshot_processing_options(self.usc,
                                                       "/x/a.tif",
                                                       add_scalebar=True,
                                                       qr_regex="ABC.*")
        self.assertNotIn("save_quality", options)
        self.assertEqual(options["plugins"], {"annotate-scalebar": {}})
        self.assertEqual(options["qr_regex"], "ABC.*")


class SessionSnapshotTests:
    imager = None

    @classmethod
    def setUpClass(cls):
        cls.session = HeadlessSession(microscope_name="mock-grbl",
                                      imager=cls.imager,
                                      argus_state=False)

    @classmethod
    def tearDownClass(cls):
        cls.session.shutdown()

    def check_snapshot(self, extension):
        capim = self.session.take_snapshot(user="snap", extension=extension)
        fn = capim.meta["save_filename"]
        self.assertEqual(os.path.dirname(fn), self.session.snapshot_dir())
        # Numbered when taken within the same second
        self.assertRegex(os.path.basename(fn),
                         r"_snap(_\d+)?" + re.escape(extension) + "$")
        with Image.open(fn) as im:
            self.assertEqual(im.size, self.session.usc.imager.final_wh())
        return capim

    def test_jpg(self):
        self.check_snapshot(".jpg")

    def test_tif(self):
        self.check_snapshot(".tif")

    def test_default_extension(self):
        capim = self.session.take_snapshot()
        self.assertRegex(
            os.path.basename(capim.meta["save_filename"]),
            r"_snapshot(_\d+)?" +
            re.escape(self.session.image_save_extension()) + "$")

    def test_status(self):
        status = self.session.microscope.system_status_ts()
        self.assertFalse(status["taking_snapshot"])
        seen = []
        get_by_mode = self.session.imager.get_by_mode

        def spy(**kwargs):
            seen.append(
                self.session.microscope.system_status_ts()["taking_snapshot"])
            return get_by_mode(**kwargs)

        self.session.imager.get_by_mode = spy
        try:
            self.session.take_snapshot()
        finally:
            del self.session.imager.get_by_mode
        self.assertEqual(seen, [True])
        self.assertFalse(self.session.is_taking_snapshot())

    def test_bad_args(self):
        with self.assertRaises(ValueError):
            self.session.take_snapshot(extension=".exe")
        with self.assertRaises(ValueError):
            self.session.take_snapshot(user="../escape")


class TestMockImager(SessionSnapshotTests, unittest.TestCase):
    imager = "mock"


class TestGstImager(SessionSnapshotTests, unittest.TestCase):
    """gst-videotestsrc pipeline: saved by the image processing thread"""
    imager = None

    def test_pipeline(self):
        self.assertIsNotNone(self.session.vidpip)
        capim = self.check_snapshot(".jpg")
        self.assertIn("objective_config", capim.meta)


if __name__ == "__main__":
    unittest.main()
