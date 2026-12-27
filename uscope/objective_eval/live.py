"""Read-only MR400 measurements for interactive setup, independent of Qt."""
import math

import numpy as np

from uscope.objective_eval import diagnostics, fiducial, lattice


def mtf_frame(image, *, meter=False):
    """Measure a complete bright disk at current focus, using report estimators."""
    dot = fiducial.locate(image)
    if not dot:
        raise ValueError("Center a bright dot with dark background on every side.")
    x, y = dot['x'], dot['y']
    h, w = image.shape[:2]
    r = max(dot['axes']) / 2
    if dot['diameter_px'] < 80:
        raise ValueError("Dot under 80 px. Use a larger fiducial or higher resolution.")
    if min(x, y, w-x, h-y) < r + 28:
        raise ValueError("Leave at least 28 px of background around the dot.")
    clip = diagnostics.clipped_fraction(image, dot)
    if meter and clip is not None:
        # Meter inside the disk. Leave headroom in the brightest RGB channel
        # and use a dead band so noise does not drive exposure oscillations.
        half = int(min(dot['axes']) * .25)
        core = image[round(y)-half:round(y)+half, round(x)-half:round(x)+half]
        if core.ndim == 3:
            core = core.max(axis=2)
        level = np.percentile(core, 99) / np.iinfo(image.dtype).max
        if clip > .001 or level > .97:
            return dict(factor=.70)
        if level < .62 or level > .91:
            return dict(factor=min(2., .78 / max(level, .01)))
    if clip is not None and clip > .001:
        raise ValueError(f"Dot clipped ({clip:.1%}). Use Auto setup or reduce gain.")
    # Avoid four full-frame copies on large sensors.
    pad = math.ceil(r + 32)
    tile = image[max(0, round(y)-pad):round(y)+pad,
                 max(0, round(x)-pad):round(x)+pad]
    channels = {'Combined': tile}
    if tile.ndim == 3:
        channels.update(zip(('Red', 'Green', 'Blue'), tile.transpose(2, 0, 1)))
    fits = {name: fiducial.circular_mtf(channel, response=True)
            for name, channel in channels.items()}
    if not fits['Combined']:
        raise ValueError("Insufficient clean edge sectors. Check contrast and focus.")
    return dict(dot=dot, fits=fits, size=(w, h))


def grid_frame(image, upp, roi=None):
    if roi:
        fit = lattice.measure(image, roi)
        if fit is not None:
            return dict(roi=roi, fit=fit)
    roi = lattice.find_roi(image, upp)
    fit = lattice.measure(image, roi) if roi else None
    if fit is None:
        raise ValueError("Center the MR400 fine-division crosshairs with four full lines per axis.")
    # The first usable window can leave an outer line right on its
    # boundary. Center it on the detected lattice before locking the ROI.
    _, _, w, h = roi
    x, y = fit["center"]
    centered = (round(x - w/2), round(y - h/2), w, h)
    x0, y0 = centered[:2]
    if 0 <= x0 <= image.shape[1] - w and 0 <= y0 <= image.shape[0] - h:
        refined = lattice.measure(image, centered)
        if refined is not None:
            return dict(roi=centered, fit=refined)
    return dict(roi=roi, fit=fit)
