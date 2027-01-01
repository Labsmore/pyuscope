import unittest
from unittest.mock import Mock, patch

import numpy as np

from uscope.objective_eval.compensation import (correct, fit, focus_offset,
                                               image_shift, processed_registration)


class TestRegistration(unittest.TestCase):
    def setUp(self):
        self.profile = dict(version=1, wh=[101, 81], dz_limit_um=20,
                            drift_px_per_um=[.5, -.25], channels=dict(
                                red=[[.1, 0, 1], [0, 0, 0]],
                                blue=[[0, 0, 0], [0, -.1, -1]]))

    def test_crop_and_stack(self):
        # Reference point (58, 32) drifts to (60, 31). At that point
        # red has a +2 px displacement and blue a -0.1 px displacement.
        rgb = np.zeros((81, 101, 3), np.uint16)
        rgb[31, 62, 0] = rgb[31, 60, 1:] = 50000
        out = correct(rgb, self.profile, dz_um=4.)
        self.assertEqual(out.dtype, rgb.dtype)
        for plane in out.transpose(2, 0, 1):
            self.assertEqual(np.unravel_index(plane.argmax(), plane.shape), (32, 58))
        roi = rgb[10:60, 30:90]
        crop = correct(roi, self.profile, origin=(30, 10), dz_um=4.)
        np.testing.assert_array_equal(crop, out[10:60, 30:90])
        np.testing.assert_array_equal(correct(rgb, self.profile)[:, :, 1], rgb[:, :, 1])
        np.testing.assert_array_equal(correct(rgb, self.profile, color=False), rgb)

    @patch("uscope.objective_eval.compensation.observations")
    def test_fit(self, observations):
        run = Mock(manifest=dict(
            status="ok", config=dict(dot_mode=True), run_id="test", microscope={},
            imager=dict(native_width=101, native_height=81, stored_wh=[101, 81],
                        capture_mode="raw", pixel_format="RGB")))
        observations.return_value = [
            dict(xy=[x, y], focus_um=12 + x / 20 - y / 10, red=[x, 2],
                 stage_mm=[x / 10, y / 10], middle_px=[-x, y],
                 blue=[0, y], drift=[.1, .2], span_um=30)
            for x in (10, 50, 90) for y in (10, 40, 70)]
        profile = fit(run)
        np.testing.assert_allclose(image_shift(profile, 1., -2.), [-10, -20])
        with self.assertRaises(ValueError):
            image_shift(profile, 9., 0.)
        self.assertAlmostEqual(focus_offset(profile, 70, 30), 2.)
        with self.assertRaises(ValueError):
            focus_offset(profile, 91, 40)
        np.testing.assert_allclose(profile["channels"]["red"],
                                   [[1, 0, 50], [0, 0, 2]], atol=1e-8)
        observations.return_value = observations.return_value[:4]
        with self.assertRaises(ValueError):
            fit(run)

    def test_bounded_registration(self):
        y, x = np.mgrid[:81, :101]
        a = np.repeat((200 * np.exp(-((x-50)**2 + (y-40)**2) / 120.))[
            :, :, None], 3, axis=2).astype(np.uint8)
        b = np.roll(a, 3, axis=1)
        out = correct(b, self.profile, reference=a, color=False)
        np.testing.assert_allclose(out, a, atol=1)
        with self.assertRaises(ValueError):
            correct(np.roll(a, 10, axis=1), self.profile, reference=a)
        with self.assertRaises(ValueError):
            correct(np.zeros_like(a), self.profile, reference=a)

    def test_geometry(self):
        rgb = np.zeros((40, 50, 3), np.uint8)
        for origin in (None, (-1, 1), (65, 0)):
            with self.assertRaises(ValueError):
                correct(rgb, self.profile, origin=origin)
        for dz in (-21., 21., float("nan")):
            with self.assertRaises(ValueError):
                correct(rgb, self.profile, origin=(0, 0), dz_um=dz)

    def test_processed_registration(self):
        imager = dict(raw_wh_hint=[101, 81], final_wh_hint=[48, 38],
                      crop_tblr_hint=dict(left=4, right=1, top=1, bottom=4),
                      scalar_hint=.5)
        reg = processed_registration(self.profile, imager)
        self.assertEqual(reg["wh"], [48, 38])
        self.assertEqual(reg["drift_px_per_um"], [.25, -.125])
        np.testing.assert_allclose(reg["channels"]["red"][0], [.1, 0, .575])
        np.testing.assert_allclose(reg["channels"]["blue"][1], [0, -.1, -.425])
        self.assertEqual(self.profile["channels"]["red"][0][-1], 1)
        for change in (dict(raw_wh_hint=[100, 80]), dict(scalar_hint=.25),
                       dict(final_wh_hint=[48, 39])):
            with self.assertRaises(ValueError):
                processed_registration(self.profile, dict(imager, **change))
