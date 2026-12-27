"""Offline, quality-gated measurements from the recorded exposures."""
from collections import defaultdict
import math
from statistics import median

import cv2
import numpy as np

from uscope.cal.analysis.flat_check import check_grid
from uscope.cal.analysis.illumination import stack_median
from uscope.objective_eval import analysis, fiducial, scale, sequence


MTF_CHANNELS = ('red', 'green', 'blue')


def channel_mtf(image):
    """Fit each RGB edge independently on the same gray-selected Z frame."""
    if image.ndim != 3 or image.shape[2] != 3:
        return {}
    return {
        name + '_mtf50': (fiducial.circular_mtf(image[:, :, i]) or {}).get('mtf50')
        for i, name in enumerate(MTF_CHANNELS)
    }


def med(values):
    good = [float(v) for v in values if v is not None and math.isfinite(v)]
    return median(good) if good else None


def arc_scores(g, d):
    """Second-difference energy on opposed arcs along the image axes."""
    r = np.arange(-18, 19, dtype='f') + d["diameter_px"] / 2
    scores = []
    for angle in (0, 90):
        t = np.deg2rad(np.arange(angle - 18, angle + 19, dtype='f'))[:, None]
        profiles = np.vstack([
            cv2.remap(g, d['x'] + side * np.cos(t) * r,
                      d['y'] + side * np.sin(t) * r, cv2.INTER_LINEAR)
            for side in (-1, 1)
        ])
        smooth = cv2.GaussianBlur(profiles.astype('f'), (7, 1), 1.)
        scores.append(
            float(np.median((np.diff(smooth, n=2, axis=1)**2).sum(1))))
    return scores


def color_shift(rgb, d):
    """Fit the first angular harmonic of the R minus B half-height contours."""
    if rgb.ndim != 3 or rgb.shape[2] != 3 or d['diameter_px'] < 80:
        return None
    if min(d['x'], d['y'], rgb.shape[1] - d['x'],
           rgb.shape[0] - d['y']) < max(d['axes']) / 2 + 27:
        return None
    r = np.arange(-26, 26.01, .25, dtype='f')
    t = np.deg2rad((np.arange(16) * 22.5)[:, None] +
                   np.arange(-10, 11)).astype('f').reshape(-1, 1)
    theta = math.radians(d['angle'])
    a, b = d["axes"]
    radius = .5 / np.hypot(np.cos(t - theta) / a, np.sin(t - theta) / b)
    p = cv2.remap(rgb, d['x'] + np.cos(t) * (radius + r),
                  d['y'] + np.sin(t) * (radius + r), cv2.INTER_LINEAR)
    p = p.reshape(16, 21, len(r), 3).mean(axis=1)
    base = p[:, -16:].mean(1, keepdims=True)
    amp = p[:, :16].mean(1, keepdims=True) - base
    p = (p - base) / np.maximum(amp, 1.e-6)
    valid = (p[:, :-1] >= .5) & (p[:, 1:] < .5)
    idx = np.argmin(np.where(valid, abs(r[:-1, None]), 1e4), axis=1)

    def at(off):
        return np.take_along_axis(p, idx[:, None] + off, 1)[:, 0]

    edges = r[idx] + .25 * (at(0) - .5) / np.maximum(at(0) - at(1), 1.e-6)
    ok = (valid.any(1) & (amp[:, 0] > 0)).all(1)
    if ok.sum() < 12: return None
    angles = t[10::21, 0]
    design = np.column_stack((np.cos(angles), np.sin(angles), np.ones(16)))
    rb = edges[:, 0] - edges[:, 2]
    fit = np.linalg.lstsq(design[ok], rb[ok], rcond=None)[0]
    return dict(dx_px=float(fit[0]),
                dy_px=float(fit[1]),
                sectors=int(ok.sum()),
                rms_px=float(np.sqrt(np.mean((design[ok] @ fit - rb[ok])**2))))


def sweep_image(run, rec):
    """Use the same local window for full-sensor and stored ROI sweeps."""
    image = analysis.load_image(run.abspath(rec))
    if rec.get("crop_origin") is None and rec.get("roi"):
        return analysis.crop(image, rec["roi"]).copy()
    return image


def directional(run, recs):
    cfg = run.manifest["config"]
    n = len(sequence.z_list(0, cfg['z_range_um'], cfg['z_step_um']))
    series = []
    mtf = []
    for rec in sorted(recs, key=lambda r: r['sweep_i']):
        a = sweep_image(run, rec)
        g = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY) if a.ndim == 3 else a
        dot = fiducial.locate(g)
        if not dot or min(dot['x'], dot['y'], g.shape[1] - dot['x'],
                          g.shape[0] - dot['y']) < dot['diameter_px'] / 2 + 19:
            continue
        row = [rec['dz'] * 1000, rec['sweep_i'], *arc_scores(g, dot)]
        if a.ndim == 3: row.extend(arc_scores(a[:, :, 1], dot))
        series.append(row)
        edge = fiducial.circular_mtf(a)
        mtf.append(edge['mtf50'] if edge else None)
    result = {}
    if not series: return result
    z, indices, *scores = np.array(series).T
    result['z'] = z.tolist()
    result['mtf50_by_z'] = mtf
    result['peak_mtf50'] = max((v for v in mtf if v is not None), default=None)
    for label, (x, y) in zip(('gray', 'green'), zip(scores[::2],
                                                    scores[1::2])):
        curves = [analysis.focus_curve(z, v) for v in (x, y)]
        issues = [
            fiducial.sweep_issue(c, z, v, indices, n)
            for c, v in zip(curves, (x, y))
        ]
        result[label] = dict(
            x=x.tolist(),
            y=y.tolist(),
            issues=issues,
            missing_width=[c['width'] is None for c in curves],
            split_um=None if any(issues) else curves[0]['best_z'] -
            curves[1]['best_z'])
    return result


def ruler_shift(a, axis, pitch):
    """R minus B phase of 10 µm divisions, projected on the measured axis."""
    if a.ndim != 3: return None
    if axis == 'y': a = a.transpose(1, 0, 2)
    h, w = a.shape[:2]
    a = a[int(h * .34):int(h * .66)].astype(float)
    a -= a.mean(axis=1, keepdims=True)
    spec = (a * np.exp(-2j * np.pi * np.arange(w) / pitch)[None, :, None]).sum(
        axis=1)
    return float(
        np.median(np.angle(spec[:, 2] * np.conj(spec[:, 0]))) * pitch /
        (2 * np.pi))


def scale_check(run, stack):
    groups = defaultdict(lambda: defaultdict(list))
    for r in run.captures(step='scale'):
        groups[r['target']][r['level']].append(r)
    if not groups: return None
    fits = {}
    samples = {}
    for name, levels in groups.items():
        best = max(levels,
                   key=lambda i: median(q['focus_score_norm']
                                        for q in levels[i]))
        fits[name] = []
        shifts = []
        for r in levels[best]:
            a = analysis.load_image(run.abspath(r))
            a = analysis.crop(a, r.get("roi"))
            fit = scale.estimate(a, name)
            fits[name].append(fit)
            if fit and name.startswith('ruler_'):
                shifts.append(ruler_shift(a, name[-1], fit['pitch_px']))
        samples[name] = dict(files=[q['fn'] for q in levels[best]],
                             level=best,
                             endpoint=best in (min(levels), max(levels)),
                             rb_px=med(shifts))
    if stack and not stack.get("reason"):
        fits["grid"] = [dict(pitch_px=stack['pitch'])]
    out = scale.combine(fits)
    out.update(fits=fits, samples=samples)
    return out


def clipped_fraction(arr, dot):
    """Fraction of disk pixels saturated in at least one channel."""
    if not dot or not np.issubdtype(arr.dtype, np.integer):
        return None
    x, y = dot['x'], dot['y']
    r = dot['diameter_px'] / 2
    yy, xx = np.ogrid[max(0, int(y-r)):min(arr.shape[0], int(y+r)+1),
                      max(0, int(x-r)):min(arr.shape[1], int(x+r)+1)]
    pixels = arr[yy, xx][(xx-x)**2 + (yy-y)**2 <= r*r]
    if not pixels.size:
        return None
    clipped = pixels == np.iinfo(arr.dtype).max
    return float(np.mean(clipped.any(axis=1) if clipped.ndim == 2 else clipped))


def controls(run):
    groups = defaultdict(list)
    for r in run.captures(step="control"):
        groups[r['group']].append(r)
    result = []
    for recs in groups.values():
        frames = [analysis.load_image(run.abspath(r)) for r in recs]
        dots = [fiducial.locate(f) for f in frames]
        check = fiducial.motion_check(
            dots, run.manifest['config']['motion_limit_px'])
        clipped = med(np.mean(f == np.iinfo(f.dtype).max) for f in frames)
        disk = med(clipped_fraction(f, d) for f, d in zip(frames, dots))
        reason = check['reason'] or (
            'clipping' if max(clipped, disk or 0) > .001 else None)
        row = dict(exposure=recs[0]['exposure'],
                   span_px=check['span_px'],
                   clipped=clipped, clipped_dot_fraction=disk,
                   reason=reason)
        if not reason:
            row['mtf50'] = med((fiducial.circular_mtf(f, d) or {}).get('mtf50')
                               for f, d in zip(frames, dots))
            row['dy_px'] = med((color_shift(f, d) or {}).get('dy_px')
                               for f, d in zip(frames, dots))
        result.append(row)
    return result


def grid_stats(stack):
    if not stack or stack.get("reason"): return {}
    arms = stack.get('arms', [])
    groups = [[a["residual_um"] for a in arms if a['axis'] == k] for k in "xy"]
    if not all(groups): return {}
    return dict(vertical=groups[0],
                horizontal=groups[1],
                split_um=med(groups[0]) - med(groups[1]))


def target_texture(run, sites):
    """Follow marks across the sensor using the interior of the bright dot."""
    patches = []
    positions = []
    for key, site in sites.items():
        im = analysis.to_gray(analysis.load_image(run.abspath(site['file'])))
        d = fiducial.locate(im)
        if not d or d['diameter_px'] < 270: continue
        patch = cv2.getRectSubPix(im, (181, 181), (d['x'], d['y']))
        patch = patch - cv2.GaussianBlur(patch, (0, 0), 9)
        patches.append(patch)
        positions.append(key)
    if len(patches) < 4: return None

    def corr(x, y):
        if not x.std() or not y.std(): return None
        return float(np.corrcoef(x.ravel(), y.ravel())[0, 1])

    scores = []
    displaced = []
    for i, p in enumerate(patches):
        others = np.median(patches[:i] + patches[i + 1:], axis=0)
        scores.append(corr(p[66:116, 25:155], others[66:116, 25:155]))
        displaced.append(corr(p[66:116, 25:155], others[26:76, 25:155]))
    return dict(sites=positions, aligned=med(scores), displaced=med(displaced))


def measure(run, a):
    cfg = run.manifest.get('config') or {}
    stack = a.get('stationary')
    extra = dict(scale=scale_check(run, stack),
                 controls=controls(run),
                 crosshairs=grid_stats(stack),
                 sites={})
    flat = run.captures(step='flat_grid')
    if flat:
        # Adapter for the calibration checker, limited to this run's flat samples.
        class Grid:
            captures = lambda self: flat
            capture_abspath = staticmethod(run.abspath)

        extra['flat'] = check_grid(Grid(),
                                   stack_median(run.abspath(r) for r in flat))
    if not cfg.get('dot_mode'): return extra
    grid = a.get('grid') or {}
    for key, p in grid.get('positions', {}).items():
        if p.get('best_dz_um') is None: continue
        recs = run.captures(step='grid', grid=p['grid'], sweep=True)
        if not recs: continue
        best = max(recs, key=lambda r: r['focus_score_norm'])
        im = sweep_image(run, best)
        dot = fiducial.locate(im)
        row = dict(file=best['fn'], direction=directional(run, recs))
        if dot:
            row['color'] = color_shift(im, dot)
            row.update(channel_mtf(im))
            if p.get('field') == [0, 0]:
                signals = {'combined': im}
                if im.ndim == 3:
                    signals.update({ch: im[:, :, i] for i, ch in enumerate(MTF_CHANNELS)})
                row['responses'] = {
                    name: fiducial.circular_mtf(signal, response=True)
                    for name, signal in signals.items()
                }
        extra['sites'][key] = row
    extra['texture'] = target_texture(run, extra['sites'])
    if grid.get("drift_um") is not None:
        extra['return'] = directional(
            run, run.captures(step="center_repeat", sweep=True))
    return extra


def cached(run, a, force=False):
    """Keep expensive frame-level results independent of comparison choices."""
    from pathlib import Path
    from uscope.objective_eval.run import read_run_json
    from uscope.util import writej
    path = Path(run.path) / 'diagnostics.json'
    stamp = dict(version=6,
                 analysis=a['analysis_version'],
                 frames=len(run.captures()),
                 run=run.manifest['run_id'],
                 finished=run.manifest.get("finished_at"))
    if not force and path.is_file():
        try:
            old = read_run_json(path)
            if old['stamp'] == stamp: return old
        except (ValueError, KeyError):
            pass
    result = measure(run, a)
    result['stamp'] = stamp
    writej(path, result)
    return result


def center_plane(positions, sites):
    """Replay all valid dots at the sampled Z selected for center MTF."""
    def valid(p):
        return (not p.get("issue") and p.get("best_dz_um") is not None
                and (p.get("circular_mtf") or {}).get("mtf50"))

    center = next((p for p in positions.values()
                   if p.get('field') == [0, 0] and valid(p)), None)
    if not center or not center.get("sweep_scores"):
        return {}
    z = center["sweep_dz_um"][int(np.argmax(center["sweep_scores"]))]
    values = {}
    for key, p in positions.items():
        if not valid(p):
            continue
        series = sites.get(key, {}).get('direction', {})
        for dz, value in zip(series.get("z", []), series.get("mtf50_by_z", [])):
            if value and abs(dz - z) < 1.e-5:
                values[key] = value
                break
    return values
