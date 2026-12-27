"""MR400 bright-dot tracking, frame selection and radial edge analysis."""

import math

import cv2
import numpy as np

from uscope.objective_eval import analysis


def locate(arr):
    """Fit the full dot, ignoring small specks and marks inside the disk."""
    g = analysis.to_gray(arr)
    h, w = g.shape
    lo, hi = float(g.min()), float(g.max())
    if hi <= lo:
        return None
    u8 = cv2.convertScaleAbs(g,
                             alpha=255 / (hi - lo),
                             beta=-lo * 255 / (hi - lo))
    threshold, mask = cv2.threshold(u8, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    # With a dark image-circle border, Otsu may separate the background
    # from black instead of the much smaller bright target from background.
    if threshold < 96 and cv2.countNonZero(mask) > .1 * mask.size:
        level = cv2.mean(u8, mask=mask)[0]
        if level < 128:
            split, bright = cv2.threshold(u8[mask != 0], 0, 255,
                                          cv2.THRESH_BINARY | cv2.THRESH_OTSU)
            if split > threshold and 0 < cv2.countNonZero(bright) < .25 * bright.size:
                _, candidate = cv2.threshold(u8, split, 255, cv2.THRESH_BINARY)
                if cv2.mean(u8, mask=candidate)[0] > level + 48:
                    mask = candidate
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    c = max(contours, key=cv2.contourArea)
    x, y, cw, ch = cv2.boundingRect(c)
    if min(cw, ch) < 24 or min(x, y, w - x - cw, h - y - ch) < 2:
        return None
    (cx, cy), (a, b), angle = cv2.fitEllipse(c)
    if a <= 0 or b > 1.15 * a:
        return None
    if abs(cv2.contourArea(c) / (math.pi * a * b / 4) - 1) > .08:
        return None
    return dict(x=cx, y=cy, diameter_px=(a + b) / 2, axes=[a, b], angle=angle)


def motion_check(dots, limit):
    """Measure maximum pairwise displacement within a burst."""
    if any(dot is None for dot in dots):
        return dict(reason="dot lost", span_px=None, index=None)
    xy = np.array([[d["x"], d["y"]] for d in dots])
    span = float(np.linalg.norm(xy[:, None] - xy, axis=2).max())
    if span > limit:
        return dict(reason="motion", span_px=span, index=None)
    return dict(reason=None, span_px=span, index=None)


def select(dots, scores, limit):
    """Reject a moving burst as a unit. Never select the sharpest outlier."""
    quality = motion_check(dots, limit)
    if not quality["reason"]:
        index = int(np.argsort(scores)[len(scores) // 2])
        # A moving image may return to its starting point during exposure.
        # Compare frames at the same Z so normal defocus is not penalized.
        median = scores[index]
        spread = float(np.ptp(scores) / median) if median > 0 else None
        quality["relative_focus_span"] = spread
        if spread is None or spread > .5:
            quality["reason"] = "unstable focus"
        else:
            quality["index"] = index
    return quality


def circular_mtf(arr, dot=None, *, response=False):
    """MTF50 from local arcs. Bin native samples by signed radial distance.

    Correct small ellipticity before pooling. Separate sectors limit the
    influence of scratches, directional blur and imperfect circle fits.
    """
    dot = dot or locate(arr)
    if not dot or dot["diameter_px"] < 80:
        return None
    g = analysis.to_gray(arr)
    r = dot["diameter_px"] / 2
    cx, cy = dot["x"], dot["y"]
    pad = int(r * 1.1 + 16)
    x0, y0 = max(0, int(cx) - pad), max(0, int(cy) - pad)
    tile = g[y0:int(cy) + pad, x0:int(cx) + pad]
    y, x = np.ogrid[:tile.shape[0], :tile.shape[1]]
    x, y = x + x0 - cx, y + y0 - cy
    theta = math.radians(dot["angle"])
    s, c = math.sin(theta), math.cos(theta)
    a, b = dot["axes"]
    dist = r * (np.hypot((x * c + y * s) * 2 / a, (y * c - x * s) * 2 / b) - 1)
    band = np.abs(dist) < 12
    bins = np.floor((dist[band] + 12) * 4).astype(int)
    yy, xx = np.nonzero(band)
    sectors = (np.arctan2(yy + y0 - cy, xx + x0 - cx) * 8 / math.pi +
               8).astype(int) % 16
    samples = tile[band]
    values = []
    curves = []
    for i in range(16):
        use = sectors == i
        counts = np.bincount(bins[use], minlength=96)
        valid = np.flatnonzero(counts)
        if len(valid) < 80:
            continue
        sums = np.bincount(bins[use], weights=samples[use], minlength=96)
        esf = np.interp(np.arange(96), valid, sums[valid] / counts[valid])
        contrast = esf[:12].mean() - esf[-12:].mean()
        if contrast <= 0 or max(esf[:12].std(),
                                esf[-12:].std()) > .15 * contrast:
            continue
        mtf = np.abs(np.fft.rfft(np.gradient(esf) * np.hamming(96), 1024))
        if mtf[0] <= 0:
            continue
        mtf /= mtf[0]
        cross = np.flatnonzero(mtf[:129] <= .5)
        if len(cross):
            if response:
                curves.append(mtf[:129])
            j = cross[0]
            values.append(
                float((j - (.5 - mtf[j]) / (mtf[j - 1] - mtf[j])) / 256))
    if len(values) < 8:
        return None
    result = dict(mtf50=float(np.median(values)),
                  sectors=len(values),
                  diameter_px=dot["diameter_px"])
    if response:
        # Four bins/pixel and a 1024-point FFT give 1/256 cycle/pixel.
        result['response'] = np.median(curves, axis=0).tolist()
    return result


def sweep_issue(curve, dzs, scores, indices, planned):
    """Check location of the peak independently of half-height coverage."""
    if len(set(dzs)) < max(5, math.ceil(.75 * planned)):
        return "insufficient Z coverage"
    if curve["clipped"]:
        return "peak at Z limit"
    i = int(np.argmax(scores))
    if (indices[i] - 1 not in indices or indices[i] + 1 not in indices):
        return "gap beside focus peak"
    if curve["width"] is None:
        # For a partial curve require a strict local maximum and keep the
        # fitted vertex inside the two supporting samples.
        if not (scores[i] > max(scores[i - 1], scores[i + 1])
                and dzs[i - 1] < curve["best_z"] < dzs[i + 1]):
            return "uncertain focus peak"
    return None


def check_sweep(curve, dzs, scores, indices, planned):
    """Share the same acceptance rules between acquisition and replay."""
    issue = sweep_issue(curve, dzs, scores, indices, planned)
    if issue:
        curve.update(issue=issue, best_z=None, width=None)
    elif curve["width"] is None:
        curve["width_issue"] = "missing half-height crossing"
    return curve
