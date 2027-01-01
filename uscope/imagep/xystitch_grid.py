"""Stage-guided xystitch registration with the streaming pyuscope BigTIFF writer."""

from pathlib import Path

import cv2
import numpy as np

from uscope.imagep.pushbroom_stitch import (matches, patch_matches, read_image,
                                           read_tiles, render_grid)


def estimate_basis(tiles, size):
    """Measure both scan directions before narrowing the patch search.

    Restrict calibration to overlapping pairs, sampled throughout the scan.
    Medians tolerate occasional jumps by a period on repeating die arrays.
    """
    basis = np.eye(2)
    for axis, delta in enumerate(((1, 0), (0, 1))):
        pairs = []
        for key in sorted(tiles):
            other = key[0] + delta[0], key[1] + delta[1]
            if other in tiles:
                pairs.append((key, other))
        if not pairs:
            continue
        steps = []
        for i in np.linspace(0, len(pairs)-1, min(32, len(pairs)), dtype=int):
            a, b = (tiles[key] for key in pairs[i])
            step = b[1] - a[1]
            if step[axis] <= 0:
                raise ValueError("Stage coordinates disagree with the grid")
            images = [read_image(t[0], size, cv2.IMREAD_GRAYSCALE)
                      for t in (a, b)]
            hits = list(patch_matches(*images, step))
            if hits:
                steps.append(np.median(hits, axis=0)[:2] / step[axis])
        if len(steps) >= 3:
            basis[:, axis] = np.median(steps, axis=0)
    return basis


def register(tiles, size, log, max_residual=3.):
    from xystitch.solver import solve_grid

    basis = estimate_basis(tiles, size)
    log(f"Measured stage basis in nominal pixel units: {basis.tolist()}")
    keys = sorted(tiles, key=lambda key: key[::-1])
    indices = {k: i for i, k in enumerate(keys)}
    names = [tiles[k][0].name for k in keys]
    adjusted = {k: (path, basis @ pos) for k, (path, pos) in tiles.items()}

    def measure(a, b, step):
        hits = patch_matches(a, b, step, parts=6, subpixel=True,
                             search_limit=24)
        return [(x, y) for x, y, _ in hits]

    cps = {}
    for a, b, hits in matches(adjusted, size, log, measure):
        if len(hits) >= 2:
            cps[indices[a], indices[b]] = hits
    stage = np.array([adjusted[k][1] for k in keys])
    result = solve_grid(names, keys, cps, stage_xy=stage-stage.min(axis=0),
                        min_inliers=2, cp_tol=2., max_step_dev=16.,
                        max_residual=max_residual)
    report = result.to_json()
    report["link_residual_limit"] = max_residual
    report["basis"] = basis.tolist()
    report["engine"] = "xystitch.solver.solve_grid"
    log("xystitch used %d/%d adjacent pairs, %d tiles rely on predictions" %
        (report["pairs_used"], report["pairs_adjacent"],
         len(report["tiles_predicted_only"])))
    xy = result.positions
    if not np.isfinite(xy).all():
        raise ValueError("Invalid xystitch positions")
    if len(keys) > 1 and (not report["pairs_used"]
                          or report["residual_rms"] > 2.
                          or len(report["pairs_rejected"]) > .15 * len(cps)):
        raise ValueError("Insufficient consistent xystitch matches")
    positions = np.rint(xy - xy.min(axis=0)).astype(int)
    return dict(zip(keys, positions)), report


def stitch(scan, directory, out, log=print, jxl=False):
    tiles, size, scale = read_tiles(scan, directory)
    # Local motion in the rolling shutter can make consistent links
    # disagree by a few pixels. On the 960-high VM2 wafer a 3 px limit
    # disconnected textured tiles. Keep the global RMS gate unchanged.
    wafer = scan["pconfig"].get("points-xy3p", {}).get("wafer")
    limit = min(5., max(3., min(size)/192)) if wafer else 3.
    positions, report = register(tiles, size, log, max_residual=limit)
    gain = illumination(tiles, positions, size, report)
    log(f"Illumination: {report['illumination']}")
    return render_grid(tiles, size, scale, Path(out), positions, report, log,
                       gain=gain, jxl=jxl)


def _terms(x, y):
    return np.stack([x, y, x*x, y*y, x*y], axis=-1)


def _overlap_samples(a, b, offset):
    """Compare means of corresponding blocks, excluding the dark stage."""
    h, w = a.shape[:2]
    dx, dy = offset
    block = 32
    cols, rows = (w - abs(dx)) // block, (h - abs(dy)) // block
    if min(cols, rows) < 2:
        return None
    y, x = np.mgrid[:rows, :cols]

    def sample(im, x0, y0):
        area = im[y0:y0+block*rows, x0:x0+block*cols]
        mean = cv2.resize(area, (cols, rows), interpolation=cv2.INTER_AREA)
        terms = _terms((x0 + (x+.5)*block) * 2/w - 1,
                       (y0 + (y+.5)*block) * 2/h - 1)
        return mean, terms

    left, u = sample(a, max(dx, 0), max(dy, 0))
    right, v = sample(b, max(-dx, 0), max(-dy, 0))
    ok = ((np.minimum(left, right) >= 35) &
          (np.maximum(left, right) <= 240)).all(axis=-1)
    if ok.sum() < 10:
        return None
    return (u-v)[ok], np.log(right[ok] / left[ok])


def illumination(tiles, positions, size, report):
    """Fit one smooth gain field to all tiles. Test on separate tile pairs."""
    from xystitch.solver import grid_pairs

    keys = sorted(tiles)
    excluded = {tuple(pair) for pair in report["pairs_predicted_only"]}
    pairs = [(keys[i], keys[j]) for i, j, _ in grid_pairs(keys)
             if (tiles[keys[i]][0].name, tiles[keys[j]][0].name) not in excluded]
    rng = np.random.default_rng(42)
    rng.shuffle(pairs)
    samples = []
    for a, b in pairs[:180]:
        data = _overlap_samples(read_image(tiles[a][0], size),
                                read_image(tiles[b][0], size),
                                positions[b] - positions[a])
        if data is not None:
            samples.append(data)
    info = report["illumination"] = dict(pairs=len(samples), applied=False)
    if len(samples) < 12:
        return None
    split = len(samples) // 4
    x, y = [np.vstack(v) for v in zip(*samples[split:])]
    u, v = [np.vstack(v) for v in zip(*samples[:split])]
    if np.linalg.matrix_rank(x) < 5:
        return None
    keep = np.ones(len(x), dtype=bool)
    for _ in range(4):
        coef, _, rank, _ = np.linalg.lstsq(x[keep], y[keep], rcond=None)
        if rank < 5:
            return None
        error = np.max(abs(x @ coef - y), axis=1)
        keep = error <= max(.025, 2.5 * np.median(error))
    before = np.median(abs(v), axis=0)
    after = np.median(abs(u @ coef - v), axis=0)
    info.update(validation_pairs=split, median_log_error_bgr=before.tolist(),
                corrected_log_error_bgr=after.tolist(), coefficients=coef.tolist())
    if after.mean() > .8 * before.mean() or np.any(after > before + .002):
        return None
    w, h = size
    y, x = np.mgrid[:h, :w].astype('f')
    log_gain = _terms((x+.5)*2/w - 1, (y+.5)*2/h - 1) @ coef.astype('f')
    gain = np.exp(log_gain - log_gain.mean(axis=(0, 1), dtype=float)).astype('f')
    if not (gain.min() >= .8 and gain.max() <= 1.2):
        return None
    info.update(applied=True, gain_range=[float(gain.min()), float(gain.max())])
    return gain
