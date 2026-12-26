"""Independent MR400 scale checks in object space. No calibration writes."""
import math

import numpy as np

from uscope.objective_eval import fiducial, lattice


def ruler(image, axis):
    """Measure perpendicular spacing from repeated fine ticks across strips.

    Use narrow profiles to avoid smearing tilted lines. Reject gaps, labels
    and non-periodic material instead of estimating a pitch from one pair.
    """
    if axis not in ("x", "y"):
        raise ValueError("Specify the ruler pitch axis, x or y")
    g = lattice.gray(image)
    if axis == "y": g = g.T
    h, w = g.shape
    rows = []
    for u in np.linspace(.34, .66, 17):
        y = round(h * u)
        profile = g[y - 3:y + 4].mean(0)
        if not np.ptp(profile): continue
        intervals = lattice.runs(profile, .45)
        xs = []
        for i, j in intervals:
            if i == 0 or j == w or j - i < 3: continue
            weight = profile[i:j] - profile.min()
            xs.append(float(np.average(np.arange(i, j), weights=weight)))
        if len(xs) < 10: continue
        d = np.diff(xs)
        ok = abs(d - np.median(d)) < .10 * np.median(d)
        if not np.any(ok): continue
        starts, ends = np.flatnonzero(np.diff(np.r_[False, ok,
                                                    False])).reshape(-1, 2).T
        n = np.argmax(ends - starts)
        ticks = np.asarray(xs[starts[n]:ends[n] + 1])
        if len(ticks) < 10: continue
        idx = np.arange(len(ticks))
        pitch, x0 = np.polyfit(idx, ticks, 1)
        rms = np.sqrt(np.mean((ticks - x0 - idx * pitch)**2))
        if rms > .035 * pitch: continue
        rows.append((y, pitch, x0, len(ticks), rms))
    if len(rows) < 9: return None
    y, pitches, x0, count, rms = np.array(rows).T
    pitch = float(np.median(pitches))
    # Align intercepts modulo a pitch when a tick enters or leaves the ROI.
    phase = np.unwrap(x0 * (2 * np.pi / pitch)) * pitch / (2 * np.pi)
    slope, offset = np.polyfit(y, phase, 1)
    if abs(slope) > .1 or np.std(phase - offset - y * slope) > .06 * pitch:
        return None
    if np.ptp(pitches) > .02 * pitch: return None
    return dict(axis=axis,
                pitch_px=pitch / math.hypot(1, slope),
                tilt_deg=float(np.degrees(np.arctan(slope))),
                profiles=len(rows),
                min_ticks=int(min(count)),
                median_residual_px=float(np.median(rms)))


def estimate(image, feature):
    """Return the per-image nominal scale in µm/px, with the underlying fit."""
    if feature in ("ruler_x", "ruler_y"):
        axis = feature[-1]
        fit = ruler(image, axis)
        if fit: return dict(fit, um_per_pixel=10 / fit["pitch_px"])
    elif feature in ("dot70", "dot150"):
        fit = fiducial.locate(image)
        if fit:
            return dict(fit,
                        um_per_pixel=int(feature[3:]) / fit["diameter_px"])
    elif feature == "grid":
        fit = lattice.geometry(lattice.gray(image))
        if fit: return dict(pitch_px=fit["pitch"].tolist(), angle=fit["angle"])
    else: raise ValueError("Unknown target " + feature)
    return None


def combine(groups, tolerance=.01):
    """Use one median per target. Grid spacing is inferred, not a vote.

    The fine rulers provide the two axes. Treat apparent dot diameters
    as independent consistency checks, never a way to override disagreement.
    """
    result = {}
    for feature, values in groups.items():
        usable = [v for v in values if v is not None]
        row = dict(n=len(usable), total=len(values))
        if usable:
            if feature == "grid":
                row["pitch_px"] = np.median([v["pitch_px"] for v in usable],
                                            axis=0).tolist()
            else:
                scales = np.array([v["um_per_pixel"] for v in usable])
                row.update(um_per_pixel=float(np.median(scales)),
                           span=float(np.ptp(scales)))
        result[feature] = row
    out = dict(targets=result, warnings=[])
    for feature, row in result.items():
        if row["n"] < row["total"]:
            out["warnings"].append("Failed detection on " + feature)
        if row.get("span", 0) > tolerance * row.get("um_per_pixel", 0):
            out["warnings"].append("Unstable scale on " + feature)
    axes = [
        result.get(key, {}).get("um_per_pixel")
        for key in ("ruler_x", "ruler_y")
    ]
    if None in axes:
        out["warnings"].append("Need both fine rulers")
        return out
    mean = float(np.mean(axes))
    out["ruler_um_per_pixel"] = axes
    if np.ptp(axes) > tolerance * mean:
        out["warnings"].append("X and Y ruler scales disagree")
    grid = result.get("grid", {})
    if grid.get("n"):
        out["inferred_grid_pitch_um"] = (np.array(axes) *
                                         grid["pitch_px"]).tolist()
        if np.ptp(out["inferred_grid_pitch_um"]) > tolerance * np.mean(
                out["inferred_grid_pitch_um"]):
            out["warnings"].append("Grid aspect ratio disagrees with rulers")
    checks = []
    for key in ("dot70", "dot150"):
        dot = result.get(key, {})
        if dot.get("n"):
            dot["relative_to_rulers"] = dot["um_per_pixel"] / mean - 1
            checks.append(key)
            if abs(dot["relative_to_rulers"]) > tolerance:
                out["warnings"].append(key + " disagrees with rulers")
    if not checks: out["warnings"].append("No independent diameter check")
    if not out["warnings"]: out["checked_um_per_pixel"] = mean
    return out
