"""Single-frame alignment cues. Vectors use image coordinates, not stage axes."""
import cv2
import numpy as np

from uscope.objective_eval import fiducial, lattice, live


def _sample(gray, x, y):
    return cv2.remap(gray, x.astype(np.float32), y.astype(np.float32),
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def local_intersections(gray, points, pitch):
    """Refine each crossing locally. Global straight lines hide local bowing."""
    # Sample the shoulders of each crossing along the available grid arms.
    # Estimate the line center perpendicular to each arm, excluding crossings.
    width = np.arange(-int(.12*pitch), int(.12*pitch)+1)
    along = np.linspace(.13, .29, 12)
    refined = points.copy()
    for axis in (0, 1):
        lines = points if axis == 0 else points.transpose(1, 0, 2)
        offsets = []
        for direction in (-1, 1):
            delta = np.roll(lines, -direction, axis=0) - lines
            locations = lines[:, :, None, :] + delta[:, :, None, :] * along[:, None]
            x, y = np.moveaxis(locations, -1, 0)
            xx, yy = np.broadcast_arrays(x[..., None] + (width if axis == 0 else 0),
                                         y[..., None] + (width if axis == 1 else 0))
            profiles = _sample(gray, xx.reshape(-1, len(width)), yy.reshape(-1, len(width)))
            profiles = profiles.reshape(xx.shape).mean(axis=2)
            weight = np.maximum(profiles - profiles.min(axis=2, keepdims=True)
                                - .2 * np.ptp(profiles, axis=2)[..., None], 0)
            shift = (weight @ width) / np.maximum(weight.sum(axis=2), 1e-8)
            shift[0 if direction == -1 else -1] = 0
            offsets.append(shift)
        shift = sum(offsets)
        shift[1:-1] *= .5
        refined[..., axis] += shift if axis == 0 else shift.T
    return refined


def grid_error(points):
    """Remove translation, rotation and uniform scale. Preserve shear and unequal pitches."""
    row, col = np.indices((4, 4))
    square = (col - 1.5) + 1j*(row - 1.5)
    observed = points[..., 0] + 1j*points[..., 1]
    factor = np.vdot(square, observed) / np.vdot(square, square)
    fitted = observed.mean() + factor*square
    ideal = np.stack((fitted.real, fitted.imag), axis=-1)
    errors = np.abs(observed - fitted)
    # Positive X: columns get longer toward the right. Positive Y: rows
    # get wider toward the bottom. Fit all four spans rather than two.
    heights = np.abs(observed[-1] - observed[0])
    widths = np.abs(observed[:, -1] - observed[:, 0])
    spans = np.stack([heights, widths])
    taper = 300 * (spans @ np.array([-.3, -.1, .1, .3])) / spans.mean(axis=1)
    return dict(kind="grid", vector=taper, ideal=ideal, points=points,
                rms=np.sqrt(np.mean(errors**2)), peak=errors.max())


def halo(image, dot):
    """First angular harmonic of the halo width, relative to the local half-height edge."""
    x, y = dot["x"], dot["y"]
    radius = dot["diameter_px"] / 2
    pad = int(radius*1.1 + 25)
    h, w = image.shape[:2]
    if radius < 40 or min(x, y, w-x, h-y) < pad:
        raise ValueError("Keep the entire bright dot and its halo inside the frame.")
    left, top = round(x)-pad, round(y)-pad
    gray = lattice.gray(image[top:top+2*pad, left:left+2*pad])
    center = np.array([x-left, y-top])
    angles = np.arange(144) * (2*np.pi/144)
    rays = np.stack([np.cos(angles), np.sin(angles)], axis=1)
    distances = np.arange(max(1, .9*radius-17), 1.1*radius+22, .25)
    xx, yy = (center + rays[:, None] * distances[:, None]).transpose(2, 0, 1)
    samples = _sample(gray, xx, yy)
    inside = np.median(samples[:, :32], axis=1)
    outside = np.median(samples[:, -32:], axis=1)
    contrast = inside - outside
    profiles = (samples - outside[:, None]) / np.maximum(contrast[:, None], 1e-6)
    profiles = cv2.GaussianBlur(profiles, (9, 1), 2)

    def crossing(value):
        idx = np.argmax(profiles < value, axis=1)
        i = np.arange(len(idx))
        a, b = profiles[i, idx-1], profiles[i, idx]
        pos = distances[idx] - .25 * (value-b) / np.maximum(a-b, 1e-6)
        return np.where((idx > 32) & (idx < len(distances)-32), pos, np.nan)

    edge, outer = crossing(.5), crossing(.1)
    widths = outer - edge
    valid = (contrast > np.maximum(inside*.12, 1)) & np.isfinite(widths) & (widths > 0)
    if valid.sum() < 108:
        raise ValueError("Insufficient clear halo. Check dot focus, exposure and contrast.")
    # Reject dust and isolated marks, keeping measurements around the disk.
    design = np.column_stack([np.ones(len(rays)), rays])
    for _ in range(2):
        if any(part.sum() < 20 for part in np.split(valid, 4)):
            raise ValueError("Halo obscured. Check the background around the dot.")
        fit = np.linalg.lstsq(design[valid], widths[valid], rcond=None)[0]
        residual = np.abs(widths - design @ fit)
        valid &= residual < max(.35, 5 * np.median(residual[valid]))
    full = np.iinfo(image.dtype).max if np.issubdtype(image.dtype, np.integer) else np.inf
    # Edge energy normalized by local contrast gives a focus score that
    # follows the dot instead of the center of the frame.
    sharpness = np.median(np.sum(np.diff(profiles[valid], axis=1)**2, axis=1))
    return dict(kind="halo", vector=fit[1:], width=fit[0], center=center, radius=radius,
                offset=np.array([x - w/2, y - h/2]), sharpness=float(sharpness),
                clipped=bool(np.median(inside) >= .98*full), gray=gray)


def measure(image, upp, roi=None, mode="Auto"):
    """Keep a stable grid window. Only Auto can fall back to another target."""
    if mode == "Fiducial":
        dot = fiducial.locate(image)
        if not dot:
            raise ValueError("Bring a complete bright fiducial into view.")
        return halo(image, dot)
    if mode == "Auto" and not roi:
        dot = fiducial.locate(image)
        if dot:
            return halo(image, dot)
    try:
        data = live.grid_frame(image, upp, roi)
    except ValueError:
        if mode == "Grid":
            raise
        dot = fiducial.locate(image) if roi else None
        if dot:
            return halo(image, dot)
        raise ValueError("Bring the fine MR400 grid or a bright fiducial into focus.") from None
    x, y, w, h = data["roi"]
    gray = lattice.gray(image[y:y+h, x:x+w])
    fit = data["fit"]
    points = local_intersections(gray, fit["points"] - [x, y], np.mean(fit["pitch"]))
    return dict(grid_error(points), roi=data["roi"], gray=gray, rotation=fit["rotation"])
