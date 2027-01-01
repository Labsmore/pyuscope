"""Bounded, stationary through-focus sampling inside a fitted wafer."""

import math

import cv2
import numpy as np

from uscope.imagep.wafer import WaferError


def sites(wafer):
    """Sample the center first, then two rings, inside any measured flat."""
    cx, cy, radius = wafer["x"], wafer["y"], wafer["radius"]
    yield cx, cy
    for fraction in (.5, .94):
        for i in range(8):
            a = math.pi * i / 4
            x = cx + fraction * radius * math.cos(a)
            y = cy + fraction * radius * math.sin(a)
            pad = .05 * radius
            x = max(wafer.get("left", cx-radius)+pad,
                    min(wafer.get("right", cx+radius)-pad, x))
            y = max(wafer.get("bottom", cy-radius)+pad,
                    min(wafer.get("top", cy+radius)-pad, y))
            yield x, y


def score(image):
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    smooth = cv2.GaussianBlur(gray, (5, 5), 1)
    return float(cv2.Laplacian(smooth, cv2.CV_32F, ksize=3).var())


def peak(measure, seed, low, high, step):
    """Expand a short descending sweep to bracket a maximum in [low, high].

    Fit a parabola to log contrast using the strongest three adjacent
    samples. Never report a bound or a flat noise floor as focus.
    """
    if not all(math.isfinite(v) for v in (low, high, seed, step)):
        raise WaferError("Invalid focus limits")
    if step <= 0 or high-low < 4*step or (high-low)/step > 200:
        raise WaferError("Use 4 to 200 focus steps across the full Z range")
    levels = np.linspace(low, high, round((high-low)/step)+1)
    center = int(np.argmin(abs(levels-seed)))
    scores = {}
    span = 3
    while True:
        left, right = max(0, center-span), min(len(levels)-1, center+span)
        for i in range(right, left-1, -1):
            if i not in scores:
                value = measure(float(levels[i]))
                if not math.isfinite(value) or value < 0:
                    raise WaferError("Invalid focus score")
                scores[i] = value
        best = max(scores, key=scores.get)
        if left < best < right and scores[best] > 1.3 * max(
                1., scores[left], scores[right]):
            a, b, c = (math.log(max(1., scores[i]))
                       for i in (best-1, best, best+1))
            if b > max(a, c):
                offset = .5 * (a-c) / (a-2*b+c)
                return float(levels[best] + offset*(levels[1]-levels[0]))
        if left == 0 and right == len(levels)-1:
            return None
        span *= 2


def sample(wafer, start_z, radius, step, capture, log=print):
    """Return measured [x,y,z] triples. All coordinates are in stage mm."""
    measured = []
    for i, (x, y) in enumerate(sites(wafer)):
        # The plane predicts where to search, never the final focus.
        seed = start_z
        if len(measured) >= 4:
            xy = np.array(measured)[:, :2] - [x, y]
            design = np.column_stack((xy, np.ones(len(xy))))
            seed = np.linalg.lstsq(design, np.array(measured)[:, 2],
                                   rcond=None)[0][2]
        log("Focus site %d at X %.3f Y %.3f" % (i+1, x, y))
        z = peak(lambda zz: score(capture(x, y, zz)), seed,
                 start_z-radius, start_z+radius, step)
        if z is None:
            log("No bracketed focus peak")
        else:
            measured.append([x, y, z])
            log("Focus Z %.5f mm" % z)
    if len(measured) < 14:
        raise WaferError("Only %d/17 focus peaks bracketed. Check contrast, "
                         "initial focus and sweep limits." % len(measured))
    return measured
