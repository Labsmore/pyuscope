"""Spatial repeatability checks on uncorrected flat-field captures."""
import cv2
import numpy as np

from uscope.cal.analysis.illumination import load_frame


def tiles(frame):
    """Mean signal in roughly 16 px cells, equal weight for each channel."""
    h, w = frame.shape[:2]
    small = cv2.resize(frame.astype(np.float32),
                       (max(1, w // 16), max(1, h // 16)),
                       interpolation=cv2.INTER_AREA)
    return small.mean(axis=2) if small.ndim == 3 else small


def spread_pct(a):
    """Robust spatial range as a percentage of median brightness."""
    low, mid, high = np.percentile(a, [10, 50, 90])
    if mid <= 0:
        raise ValueError("No signal in flat")
    return float(100 * (high - low) / mid)


def check_tiles(samples):
    """Test an approximate shading correction on the opposite checkerboard.

    Each sample is (row, col, tile means). No dark, tone curve or pixel
    correction here. This measures how well broad shading repeats.
    """
    groups = [[], []]
    levels = []
    for row, col, field in samples:
        level = float(np.median(field))
        if level <= 0 or not np.isfinite(field).all():
            return dict(warning="Invalid or black flat frame")
        groups[(row + col) % 2].append(field / level)
        levels.append(level)
    if min(map(len, groups)) < 3:
        return None
    before, after = [], []
    for i, group in enumerate(groups):
        model = np.median(groups[1 - i], axis=0)
        if (model <= 0).any():
            return dict(warning="Unlit regions in flat")
        for field in group:
            before.append(spread_pct(field))
            after.append(spread_pct(field / model))
    result = dict(before_pct=float(np.median(before)),
                  after_pct=float(np.median(after)),
                  level_span_pct=float(100 * np.ptp(levels) /
                                       np.median(levels)))
    if result['after_pct'] >= result['before_pct']:
        result["warning"] = "Shading did not improve at withheld sites"
    return result


def dim_site(flat):
    """Screen the interior for a small dip, excluding edge roll-off."""
    if min(flat.shape[:2]) < 128:
        return None
    mono = flat.mean(axis=2) if flat.ndim == 3 else flat
    smooth = cv2.GaussianBlur(mono.astype(np.float32), (0, 0), 2)
    bg = cv2.GaussianBlur(smooth, (0, 0), 35)
    dip = 1 - smooth / np.maximum(bg, 1e-6)
    interior = dip[60:-60, 60:-60]
    y, x = np.unravel_index(interior.argmax(), interior.shape)
    return int(x + 60), int(y + 60)


def local_drop_pct(frame, xy):
    """Compare a disk and a concentric annulus in the same capture."""
    x, y = xy
    patch = frame[y - 25:y + 26, x - 25:x + 26]
    j, i = np.ogrid[-25:26, -25:26]
    r2 = i * i + j * j
    ring = patch[(r2 >= 15**2) & (r2 <= 25**2)].mean()
    if ring <= 0:
        return None
    return float(100 * (1 - patch[r2 <= 7**2].mean() / ring))


def dirty_sites(fields):
    """Compare each site with the median sensor pattern, preserving vignetting.

    Ignore the dark rim. Reject a 20% brightness shift, or a 15% local
    discrepancy across at least 0.5% of the illuminated tiles. Smaller
    specks are removed by the per-pixel median during stacking.
    """
    levels = np.array([np.median(f) for f in fields])
    normalized = [f / max(level, 1e-6) for f, level in zip(fields, levels)]
    model = np.median(normalized, axis=0)
    lit = model > .25
    typical = np.median(levels)
    if not lit.any() or typical <= 0:
        return list(range(len(fields)))
    return [
        i for i, field in enumerate(normalized)
        if not .8 <= levels[i] / typical <= 1.2 or
        np.mean(np.abs(field[lit] / model[lit] - 1) > .15) >= .005
    ]


def check_grid(ds, flat=None, recs=None):
    if recs is None:
        recs = ds.captures()
    if len(recs) < 6 or any("row" not in r or "col" not in r for r in recs):
        return None
    site = dim_site(flat) if flat is not None else None
    samples, drops = [], []
    for rec in recs:
        frame = load_frame(ds.capture_abspath(rec))
        samples.append((rec["row"], rec["col"], tiles(frame)))
        if site:
            drop = local_drop_pct(frame, site)
            if drop is not None:
                drops.append(drop)
    result = check_tiles(samples)
    if result and drops and len(drops) == len(recs):
        result.update(candidate_xy_px=list(site),
                      local_drop_pct=float(np.median(drops)),
                      dim_fraction=float(np.mean(np.array(drops) > 0)))
    return result
