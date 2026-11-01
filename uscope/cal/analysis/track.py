"""
Image position tracking for the stage motion calibrations

fiducial: absolute centroid of the bright dot (find_centroid)
features: shift of the image content (stage texture, sample features) vs a
reference frame, by phase correlation. Only differences between positions
are meaningful, which is all imager scale / XY backlash / XY repeatability use
"""

import cv2
import numpy as np

from uscope.cal.analysis.centroid import _as_gray, find_centroid_fn

FIDUCIAL = "fiducial"
FEATURES = "features"
MODES = (FIDUCIAL, FEATURES)
LABELS = {
    FIDUCIAL: "Fiducial dot",
    FEATURES: "Stage features",
}
# Calibration option key
OPTION = "track"
# Phase correlation peak below this: no reliable match
MIN_RESPONSE = 0.05


def ctx_mode(ctx, cal_name):
    mode = ctx.option(cal_name, OPTION, FIDUCIAL) or FIDUCIAL
    if mode not in MODES:
        raise ValueError("Unknown tracking mode %s" % mode)
    return mode


def ds_mode(ds):
    """Datasets from before tracking modes used the fiducial"""
    return (ds.manifest.get("params") or {}).get(OPTION) or FIDUCIAL


def load_gray(fn):
    im = cv2.imread(fn, cv2.IMREAD_UNCHANGED)
    if im is None:
        raise ValueError("Failed to read image: %s" % fn)
    if im.ndim == 3:
        im = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    return im


def _to_float(gray):
    g = np.asarray(gray).astype(np.float32)
    if np.issubdtype(np.asarray(gray).dtype, np.integer):
        g *= 255.0 / np.iinfo(np.asarray(gray).dtype).max
    return g


def prepare(gray):
    """
    Float image with illumination / vignetting removed (high pass)
    Otherwise the static brightness pattern correlates at zero shift and
    pulls the result towards no motion
    """
    g = _to_float(gray)
    sigma = max(2.0, g.shape[1] / 50.0)
    hp = g - cv2.GaussianBlur(g, (0, 0), sigma)
    std = float(hp.std())
    if std > 0:
        hp /= std
    return hp


class FeatureTracker:
    """Shift of images vs a reference frame"""
    def __init__(self, ref_gray):
        self.ref = prepare(_as_gray(ref_gray))
        h, w = self.ref.shape
        self.window = cv2.createHanningWindow((w, h), cv2.CV_32F)

    def _correlate(self, im):
        # phaseCorrelate() modifies its inputs
        return cv2.phaseCorrelate(self.ref.copy(), im.copy(), self.window)

    def shift(self, gray, refine=2):
        """((dx, dy), response) of gray vs the reference, pixels"""
        im = prepare(_as_gray(gray))
        if im.shape != self.ref.shape:
            raise ValueError("Image size changed")
        (dx, dy), response = self._correlate(im)
        # The sub-pixel peak estimate is biased for fractional shifts:
        # undo the shift and measure what is left, which is accurate near 0
        h, w = im.shape
        for _i in range(refine):
            back = cv2.warpAffine(im,
                                  np.float32([[1, 0, -dx], [0, 1, -dy]]),
                                  (w, h),
                                  flags=cv2.INTER_CUBIC,
                                  borderMode=cv2.BORDER_REFLECT)
            (rx, ry), _r = self._correlate(back)
            dx += rx
            dy += ry
        return (float(dx), float(dy)), float(response)

    def position(self, gray, min_response=MIN_RESPONSE):
        """(x, y) vs the reference or None if no reliable match"""
        (dx, dy), response = self.shift(gray)
        if response < min_response:
            return None
        return dx, dy


def positions(fns, mode=FIDUCIAL, ref_fn=None):
    """
    (x, y) pixel position per file, None where tracking failed
    fiducial: absolute dot centroid
    features: shift vs ref_fn (default: first file)
    """
    if not fns:
        return []
    ret = []
    if mode == FIDUCIAL:
        for fn in fns:
            try:
                ret.append(find_centroid_fn(fn))
            except ValueError:
                ret.append(None)
        return ret
    if mode != FEATURES:
        raise ValueError("Unknown tracking mode %s" % mode)
    tracker = FeatureTracker(load_gray(ref_fn or fns[0]))
    for fn in fns:
        try:
            gray = load_gray(fn)
        except ValueError:
            ret.append(None)
            continue
        ret.append(tracker.position(gray))
    return ret
