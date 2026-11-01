"""
Stage feature (texture) tracking quality metrics

Scores an image against what track.FeatureTracker needs: enough fine detail
across the frame, not clipped, and no repeating pattern that could match at
the wrong offset
"""

import cv2
import numpy as np

from uscope.cal.analysis import track
from uscope.cal.analysis.fiducial import Issue, _to_u8
from uscope.cal.analysis.centroid import _as_gray

# Exposure: keep detail out of the clipped range
LEVEL_TARGET = 200
LEVEL_SATURATED = 254
SATURATED_WARN = 0.005
SATURATED_MAX = 0.05
DARK_P99 = 40
# Standard deviation (8 bit levels) of the high passed image
TEXTURE_MIN = 1.5
TEXTURE_WARN = 4.0
# Fraction of the frame tiles that must have texture
COVERAGE_MIN = 0.3
COVERAGE_WARN = 0.7
TILES = 8
# Autocorrelation secondary peak / main peak
PERIODIC_WARN = 0.5
PERIODIC_MAX = 0.8
# Analysis size for the autocorrelation
AC_WIDTH = 512


def levels(im):
    """(p99, saturated fraction) 8 bit, for exposure adjustment"""
    gray = _to_u8(_as_gray(im))
    return (float(np.percentile(gray, 99)),
            float(np.mean(gray >= LEVEL_SATURATED)))


def _hp_u8(gray):
    """High pass in 8 bit level units"""
    g = gray.astype(np.float32)
    sigma = max(2.0, g.shape[1] / 50.0)
    return g - cv2.GaussianBlur(g, (0, 0), sigma)


def _coverage(hp, threshold):
    h, w = hp.shape
    th, tw = h // TILES, w // TILES
    if th < 4 or tw < 4:
        return 1.0
    good = 0
    for y in range(TILES):
        for x in range(TILES):
            tile = hp[y * th:(y + 1) * th, x * tw:(x + 1) * tw]
            good += float(tile.std()) >= threshold
    return good / (TILES * TILES)


def periodicity(gray):
    """
    Highest autocorrelation peak away from zero shift, relative to the zero
    shift peak. Near 1: the image matches itself at another offset
    """
    h, w = gray.shape
    scale = min(1.0, AC_WIDTH / w)
    small = cv2.resize(gray, (max(8, int(w * scale)), max(8, int(h * scale))),
                       interpolation=cv2.INTER_AREA)
    hp = track.prepare(small)
    sh, sw = hp.shape
    hp = hp * cv2.createHanningWindow((sw, sh), cv2.CV_32F)
    f = np.fft.fft2(hp)
    ac = np.fft.fftshift(np.real(np.fft.ifft2(f * np.conj(f))))
    peak = float(ac[sh // 2, sw // 2])
    if peak <= 0:
        return 0.0
    ac /= peak
    # The main peak's width is the feature size: exclude it
    _n, labels = cv2.connectedComponents((ac > 0.3).astype(np.uint8))
    main = labels == labels[sh // 2, sw // 2]
    main = cv2.dilate(main.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    # Only shifts that still overlap well are relevant
    yy, xx = np.ogrid[:sh, :sw]
    near = (np.abs(xx - sw // 2) < sw // 3) & (np.abs(yy - sh // 2) < sh // 3)
    rest = ac[near & ~main]
    if rest.size == 0:
        return 0.0
    return float(max(0.0, rest.max()))


def analyze_image(im):
    """
    Score one image
    Returns dict with metrics, "issues" (list of Issue), "ok" (no fatal issues)
    """
    gray = _to_u8(_as_gray(im))
    h, w = gray.shape
    p99, sat = float(np.percentile(gray, 99)), float(
        np.mean(gray >= LEVEL_SATURATED))
    hp = _hp_u8(gray)
    texture = float(hp.std())
    coverage = _coverage(hp, TEXTURE_MIN)
    period = periodicity(gray)
    ret = {
        "width": w,
        "height": h,
        "mean_level": float(gray.mean()),
        "p99_level": p99,
        "saturated_fraction": sat,
        "texture": texture,
        "coverage": coverage,
        "periodicity": period,
        "issues": [],
    }
    issues = ret["issues"]

    if p99 < DARK_P99:
        issues.append(
            Issue("level", True, "Image too dark (99th percentile %0.0f)" % p99,
                  "Increase exposure / illumination"))
    if sat > SATURATED_MAX:
        issues.append(
            Issue("saturated", True,
                  "%0.0f%% of the image is saturated" % (sat * 100),
                  "Lower exposure / illumination: clipped areas have no "
                  "detail to track"))
    elif sat > SATURATED_WARN:
        issues.append(
            Issue("saturated", False,
                  "%0.1f%% of the image is saturated" % (sat * 100),
                  "Slightly less exposure keeps detail in bright areas"))

    if texture < TEXTURE_MIN:
        issues.append(
            Issue("texture", True, "No trackable detail (%0.1f)" % texture,
                  "Focus, move to a textured area or increase exposure"))
    elif texture < TEXTURE_WARN:
        issues.append(
            Issue("texture", False, "Little detail (%0.1f)" % texture,
                  "Focus, or move to an area with more texture"))
    if texture >= TEXTURE_MIN:
        if coverage < COVERAGE_MIN:
            issues.append(
                Issue("coverage", True,
                      "Detail in only %0.0f%% of the frame" % (coverage * 100),
                      "Move to an area textured across the field of view: "
                      "the scale moves shift the image 15% of its width"))
        elif coverage < COVERAGE_WARN:
            issues.append(
                Issue("coverage", False,
                      "Detail in %0.0f%% of the frame" % (coverage * 100),
                      "An area textured across the whole view tracks better"))

    if period > PERIODIC_MAX:
        issues.append(
            Issue("periodic", True,
                  "Repeating pattern (self match %0.2f)" % period,
                  "Move to an area without a regular grid / pattern: it can "
                  "match at the wrong offset"))
    elif period > PERIODIC_WARN:
        issues.append(
            Issue("periodic", False,
                  "Partly repeating pattern (self match %0.2f)" % period,
                  "An irregular area is safer"))
    ret["ok"] = not any(i.fatal for i in issues)
    return ret


def annotate(im, metrics):
    """BGR image with saturated pixels red and a ready / not ready border"""
    gray = _to_u8(_as_gray(im))
    out = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    out[gray >= LEVEL_SATURATED] = (0, 0, 255)
    h, w = gray.shape
    thick = max(2, w // 200)
    color = (0, 200, 0) if metrics.get("ok") else (0, 0, 255)
    cv2.rectangle(out, (0, 0), (w - 1, h - 1), color, thick)
    return out
