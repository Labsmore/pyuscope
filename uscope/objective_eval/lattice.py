"""Measure the MR400 crosshairs in a single stationary field.

The 20x view contains four bright lines in each direction with finer ruler
marks beyond the last line. Measure spacing in pixels. A physical pitch is
deliberately not assumed.
"""
import cv2
import numpy as np


def gray(image):
    if image.ndim == 3:
        image = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    return image.astype(np.float32)


def runs(v, cutoff=.30):
    threshold = v.min() + cutoff * np.ptp(v)
    return np.flatnonzero(np.diff(np.r_[False, v > threshold,
                                        False])).reshape(-1, 2)


def lines(g):
    projection = g.mean(axis=0)
    peaks = runs(projection)
    x = peaks.mean(axis=1) - .5
    candidates = []
    for i in range(len(x) - 3):
        group = x[i:i + 4]
        spacing = np.diff(group)
        pitch = spacing.mean()
        if pitch < len(projection) * .14 or np.ptp(spacing) > .08 * pitch:
            continue
        if group[0] < .16 * pitch or group[-1] > len(projection) - .16 * pitch:
            continue
        candidates.append((pitch, group))
    if len(candidates) != 1: return None
    pitch, group = candidates[0]
    fit = []
    for p in group:
        half = int(.15 * pitch)
        start = round(p) - half
        roi = g[:, start:start + 2 * half + 1]
        lo = roi.min(1)
        hi = roi.max(1)
        strong = hi - lo
        ok = (strong > .4 * np.ptp(projection)) & (lo < projection.min() +
                                                   .25 * np.ptp(projection))
        weight = np.maximum(roi - (lo + .22 * strong)[:, None], 0.)
        center = (weight @ np.arange(-half, half + 1)) / np.maximum(
            weight.sum(1), 1.e-8) + round(p)
        y = np.arange(len(center))
        for _ in range(2):
            if ok.sum() < .40 * len(y): return None
            slope, offset = np.polyfit(y[ok], center[ok], 1)
            ok &= abs(center - slope * y - offset) < .02 * pitch
        if abs(slope) > .065: return None
        fit.append([slope, offset])
    return np.array(fit)


def geometry(g):
    v, h = lines(g), lines(g.T)
    if v is None or h is None: return None
    s, x = v.T
    t, y = h.T[:, :, None]
    u = (x + s * y) / (1 - s * t)
    points = np.stack([u, y + t * u], axis=2)
    j, i = np.indices((4, 4))
    design = np.stack([i, j, np.ones_like(i)], axis=2).reshape(-1, 3)
    a, b, c = np.linalg.lstsq(design, points.reshape(-1, 2), rcond=None)[0]
    pitch = np.linalg.norm([a, b], axis=1)
    error = np.linalg.norm(points.reshape(-1, 2) - design @ [a, b, c], axis=1)
    if max(pitch) > 1.1 * min(pitch) or max(error) > .035 * min(pitch):
        return None
    return dict(points=points,
                pitch=pitch,
                center=points.mean((0, 1)),
                angle=float(np.degrees(np.arccos(a @ b / np.prod(pitch)))),
                rotation=float(np.degrees(np.arctan2(a[1], a[0]))),
                residual=float(np.sqrt(np.mean(error**2))))


def scores(g, geom):
    """Sample arms between crossings, avoiding ticks and ends."""
    result = []
    for im, pts in ((g, geom['points']),
                    (g.T, geom['points'].transpose(1, 0, 2)[:, :, ::-1])):
        pitch = np.mean(geom['pitch'])
        half = int(.14 * pitch)
        u = np.arange(-half, half + 1)
        # Two inward-facing segments along each line between neighbors.
        f = np.arange(int(.16 * pitch), int(.44 * pitch))
        f = np.array([f, pitch - f]) / pitch
        xy = pts[:-1, :, None, None, :] + np.diff(
            pts, axis=0)[:, :, None, None, :] * f[None, None, :, :, None]
        xx, yy = np.rint(xy).astype(int).transpose(4, 0, 1, 2, 3)
        if xx.min() < half or xx.max() + half >= im.shape[1] or yy.min(
        ) < 0 or yy.max() >= len(im):
            return None
        strips = im[yy[..., None], xx[..., None] + u]
        profiles = strips.mean(axis=3)
        sm = cv2.GaussianBlur(profiles.reshape(-1, len(u)), (7, 1),
                              1.).reshape(profiles.shape)
        energy = (np.diff(sm, axis=-1)**2).sum(-1)
        lap = (np.diff(sm, n=2, axis=-1)**2).sum(-1)
        contrast = np.ptp(sm, axis=-1)
        result.append(
            np.stack([
                energy, lap, contrast, energy / np.maximum(contrast**2, 1e-8)
            ],
                     axis=-1))
    return np.array(result)


def find_roi(image, um_per_pixel):
    """Frame four adjacent lines of the MR400 at native sampling."""
    h, w = image.shape[:2]
    if um_per_pixel and um_per_pixel > 0:
        side = round(200 / um_per_pixel)
        if 64 < side < min(w, h):
            # The complete pattern has five lines. Try adjacent quadrants
            # when a large sensor sees the grid centered on its middle line.
            for dx, dy in [(0, 0), (-1, -1), (1, 1), (-1, 1), (1, -1),
                           (0, -1), (0, 1), (-1, 0), (1, 0)]:
                x = (w - side) // 2 + dx * (side // 8)
                y = (h - side) // 2 + dy * (side // 8)
                roi = (x, y, side, side)
                if min(x, y, w - side - x, h - side - y) >= 0 and measure(image, roi):
                    return roi
    return (0, 0, w, h) if measure(image) else None


def measure(image, roi=None):
    x, y, w, h = roi or (0, 0, image.shape[1], image.shape[0])
    g = gray(image[y:y+h, x:x+w])
    geom = geometry(g)
    if geom is None: return None
    value = scores(g, geom)
    if value is None: return None
    geom["points"] += [x, y]
    geom["center"] += [x, y]
    return dict(**geom, energy=value[..., 0])


def burst(frames, limit):
    """Reject unstable triplets, including shape changes from rolling readout."""
    if len(frames) != 3 or any(f is None for f in frames):
        return dict(reason="grid lost")
    pts = np.array([f['points'] for f in frames])
    span = float(np.linalg.norm(pts[:, None] - pts, axis=-1).max())
    energy = np.array([f['energy'] for f in frames])
    med = np.median(energy, axis=0)
    strength = np.median(energy, axis=(1, 2, 3, 4))
    spread = float(np.ptp(strength) / max(np.median(strength), 1.e-12))
    reason = None
    if span > limit: reason = "motion"
    elif spread > .5 or med.min() <= 0: reason = "unstable contrast"
    return dict(reason=reason,
                span_px=span,
                relative_span=spread,
                **{
                    key: np.median([f[key] for f in frames], axis=0).tolist()
                    for key in frames[0]
                })


def arm_centers(points):
    """Centers of the two sampled strips on each segment, in sensor pixels."""
    p = np.asarray(points)
    return np.array([
        a[:-1, :, None, :] + np.diff(a, axis=0)[:, :, None, :] *
        np.array([.3, .7])[None, None, :, None]
        for a in [p, p.transpose(1, 0, 2)]
    ])


def summarize(samples, planned):
    """Use the same fit for all arms and retain the raw surface alongside a plane."""
    good = sorted((z, f) for z, f in samples.items() if not f['reason'])
    out = dict(planned=planned, accepted=len(good))
    if len(good) < max(5, .75 * planned):
        return dict(out, reason="insufficient Z coverage")
    z = np.array([k for k, f in good])
    energy = np.array([f['energy'] for k, f in good])
    peaks = energy.argmax(axis=0)
    m = np.median(energy, axis=(1, 2, 3, 4))
    mid = int(m.argmax())
    out.update(z_um=z.tolist(), strength=m.tolist())
    if mid == 0 or mid == len(z) - 1 or max(m[0], m[-1]) > .8 * m[mid]:
        return dict(out, reason="unbracketed focus peak")
    step = np.min(np.diff(z))
    if np.max(np.diff(z[mid - 1:mid + 2])) > 1.1 * step:
        return dict(out, reason="gap beside focus peak")
    best = good[mid][1]
    out.update({
        k: best[k]
        for k in ['pitch', 'angle', 'rotation', 'residual', 'center']
    })
    xy = arm_centers(best['points'])
    arms = []
    for idx in np.ndindex(peaks.shape):
        i = peaks[idx]
        if i == 0 or i == len(z) - 1: continue
        if np.max(np.diff(z[i - 1:i + 2])) > 1.1 * step: continue
        v = energy[(slice(None), ) + idx]
        a, b, c = v[i - 1:i + 2]
        if max(v[0], v[-1]) > .8 * b or b <= max(a, c): continue
        dz = z[i] + .5 * (a - c) / (a + c - 2 * b) * step
        arms.append(
            dict(axis='xy'[idx[0]],
                 x=float(xy[idx][0]),
                 y=float(xy[idx][1]),
                 z_um=float(dz)))
    out['arms'] = arms
    if len(arms) < 36: return dict(out, reason="insufficient local peaks")
    coords = np.array([[a['x'], a['y']] for a in arms])
    delta = coords - best['center']
    heights = np.array([a['z_um'] for a in arms])
    design = np.c_[delta / np.asarray(best['pitch']), np.ones(len(arms))]
    dx, dy, z0 = np.linalg.lstsq(design, heights, rcond=None)[0]
    residual = heights - design @ [dx, dy, z0]
    for arm, err in zip(arms, residual):
        arm['residual_um'] = float(err)
    return dict(out,
                reason=None,
                focus_um=float(z0),
                plane_um_per_pitch=[float(dx), float(dy)],
                range_um=float(np.ptp(heights)),
                residual_rms_um=float(np.sqrt(np.mean(residual**2))),
                residual_range_um=float(np.ptp(residual)))
