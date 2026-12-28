"""Repeatable IR texture scores and bounded focus surfaces (mm)."""
import cv2
import numpy as np


def cells(a):
    h, w = a.shape
    h, w = h // 64, w // 64
    return a[:h * 64, :w * 64].reshape(h, 64, w, 64).mean((1, 3))


def texture(a, b):
    """Suppress uncorrelated noise with a cross product of independent frames."""
    gray = (a + b) * .5
    med = np.median(gray[::4, ::4])
    broad = cv2.GaussianBlur(gray, (0, 0), 3)
    valid = cells(((broad < max(5, med * .55)) |
                   (broad > min(225, med * 1.55))).astype('f')) < .01

    def band(frame):
        return (cv2.GaussianBlur(frame, (0, 0), 1.1) -
                cv2.GaussianBlur(frame, (0, 0), 2.64))

    return valid, cells(band(a) * band(b)) / (cells(gray) + 1)**2


def peak(zs, scores):
    """Keep the same cells at every height. Reject unbracketed peaks."""
    valid = np.logical_and.reduce([ok for ok, _ in scores])
    if valid.sum() < 8:
        return None
    peaks = []
    curves = np.array([np.percentile(s[valid], [50, 70, 85]) for _, s in scores])
    for v in curves.T:
        i = v.argmax()
        if i == 0 or i == len(v) - 1 or v[i] <= 0:
            continue
        left, mid, right = v[i - 1:i + 2]
        if mid <= max(left, right):
            continue
        shift = .5 * (left - right) / (left + right - 2 * mid)
        peaks.append(zs[i] + shift * (zs[i + 1] - zs[i]))
    if len(peaks) < 2 or np.ptp(peaks) > 2 * abs(zs[1] - zs[0]):
        return None
    return float(np.median(peaks))


def sample_grid(points):
    """Select real sites. Avoid outside background on whole-die scans."""
    cols, rows = zip(*points)
    large = min(len(set(cols)), len(set(rows))) >= 9
    pad = int(large)
    x = np.linspace(min(cols) + pad, max(cols) - pad, 5)
    y = np.linspace(min(rows) + pad, max(rows) - pad, 5)
    sites = []
    for i, r in enumerate(y):
        # Four additional interior sites constrain the curvature of large dies.
        if i % 2 and not large:
            continue
        line = x[i % 2::2]
        for c in (line[::-1] if i in (1, 2) else line):
            sites.append(min(points, key=lambda p: (p[0] - c)**2 + (p[1] - r)**2))
    return list(dict.fromkeys(sites))


def fit(points, measured, radius):
    """Fit focus offsets relative to the user's nominal plane, in grid space."""
    keys = list(points)
    xy = np.asarray(keys, float)
    xy = (xy - xy.mean(axis=0)) / np.maximum(np.ptp(xy, axis=0), 1.)
    x, y = xy.T
    terms = [np.ones(len(keys))]
    if np.ptp(x):
        terms.append(x)
    if np.ptp(y):
        terms.append(y)
    if len(set(x)) >= 3 and len(set(y)) >= 3 and len(measured) >= 8:
        terms.extend([x * y, x * x, y * y])
    basis = np.array(terms).T
    use = [i for i, key in enumerate(keys) if key in measured]
    if len(use) < len(terms) or len(use) < len(sample_grid(keys)) * .7:
        raise ValueError("Insufficient bracketed IR focus sites. Check focus and Z range.")
    a = basis[use]
    z = np.array([measured[keys[i]] for i in use])
    coef, _, rank, _ = np.linalg.lstsq(a, z, rcond=None)
    if rank != len(terms) or np.max(abs(a @ coef - z)) > radius / 3:
        raise ValueError("Inconsistent IR focus surface")
    dz = basis @ coef
    if not np.all(np.isfinite(dz)) or np.max(abs(dz)) > radius:
        raise ValueError("IR focus prediction outside selected range")
    return {key: float(offset) for key, offset in zip(keys, dz)}
