"""Measure a moving MR400 dot in displayed coordinates, relative to rest."""

import cv2
import numpy as np


def dot(gray, diameter=None):
    """Find an isolated bright or dark disk. Reject clipped edge fragments."""
    h, w = gray.shape
    small = cv2.GaussianBlur(gray, (5, 5), 1)
    _, mask = cv2.threshold(small, 0, 255, cv2.THRESH_OTSU)
    candidates = []
    for binary in (mask, cv2.bitwise_not(mask)):
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, a, b = cv2.boundingRect(contour)
            if min(x, y, w-x-a, h-y-b) < 3 or min(a, b) < 16:
                continue
            if max(a, b) > .65 * min(w, h):
                continue
            area = cv2.contourArea(contour)
            d = 2 * np.sqrt(area / np.pi)
            if diameter and not .72 * diameter < d < 1.32 * diameter:
                continue
            perimeter = cv2.arcLength(contour, True)
            if 4 * np.pi * area < .68 * perimeter**2:
                continue
            m = cv2.moments(contour)
            center = np.array([m["m10"], m["m01"]]) / area
            cov = np.array([[m["mu20"], m["mu11"]],
                            [m["mu11"], m["mu02"]]]) / area
            if np.linalg.cond(cov) > 2.5:
                continue
            # Estimate edge width along image axes from intensity gradients.
            patch = small[y-2:y+b+2, x-2:x+a+2].astype(np.float32)
            contrast = float(np.ptp(np.percentile(patch, [5, 95])))
            if contrast < 25:
                continue
            gradients = np.gradient(patch)
            edge = [contrast / max(1., np.percentile(abs(g), 99))
                    for g in reversed(gradients)]
            candidates.append(dict(center=center.tolist(), diameter=float(d),
                                   cov=cov.tolist(), edge=list(map(float, edge)),
                                   contrast=contrast))
    if candidates:
        return max(candidates, key=lambda c: c["diameter"])


def line_delay(still, moving, velocity):
    """Recover microseconds per displayed pixel along both sensor axes.

    For a translating disk, readout applies an affine distortion along
    velocity. Perpendicular coordinates remain unchanged. Compare the
    variance and covariance in that basis against the stationary disk.
    """
    speed = np.linalg.norm(velocity)
    if speed <= 0:
        raise ValueError("Stationary sweep")
    u = np.asarray(velocity) / speed
    basis = np.array([u, [-u[1], u[0]]])
    a, b = [basis @ np.array(obs["cov"]) @ basis.T for obs in (still, moving)]
    stretch = np.sqrt(np.linalg.det(b) / np.linalg.det(a))
    shear = (b[0, 1] - stretch * a[0, 1]) / a[1, 1]
    # The observed center velocity is itself multiplied by stretch.
    return np.array([stretch - 1, shear]) @ basis * 1e6 / speed


def cruise_velocity(samples, span, velocity, acceleration):
    """Fit controller positions (seconds, mm from start) between ramps.

    A feed setting can be below the controller's achievable minimum.
    Recheck the ramp allowance with the fitted speed. Reject sparse or
    non-monotone status traces instead of extrapolating from endpoints.
    """
    if len(samples) < 4 or min(span, velocity, acceleration) <= 0:
        return None
    t, x = np.asarray(samples, dtype=float).T
    if (not np.isfinite([t, x]).all() or np.any(np.diff(t) <= 0)
            or np.any(np.diff(x) < 0)):
        return None
    speed = velocity
    for _ in range(2):
        margin = max(.15 * span, speed**2 / (2 * acceleration))
        keep = (x > margin) & (x < span - margin)
        if keep.sum() < 4 or np.ptp(x[keep]) < .35 * span:
            return None
        dt = t[keep] - t[keep].mean()
        speed, intercept = np.polyfit(dt, x[keep], 1)
        if np.std(x[keep] - speed * dt - intercept) > .04 * span:
            return None
    return float(speed)


def measure(still, sweep, wh):
    """Use the central, constant-speed part of a pass only."""
    axis = sweep["axis"]
    along = "xy".index(axis)
    samples = [f for f in sweep["samples"] if f.get("center")]
    if len(samples) < 2:
        return None
    t = np.array([f["t"] for f in samples])
    xy = np.array([f["center"] for f in samples])
    if np.any(np.diff(t) <= 0) or np.ptp(xy[:, along]) < .15 * wh[along]:
        return None
    velocity, intercept = np.polyfit(t - t.mean(), xy, 1)
    if abs(velocity[along]) < max(1., .9 * np.linalg.norm(velocity)):
        return None
    residual = xy - intercept - np.outer(t - t.mean(), velocity)
    # Only compare to rest at the same location near field center.
    order = np.argsort(np.linalg.norm(xy - still["center"], axis=1))[:3]
    delay = np.median([line_delay(still, samples[i], velocity)
                       for i in order], axis=0)
    edges = np.median([samples[i]["edge"] for i in order], axis=0)
    # Remove the apparent velocity change due to rolling readout.
    stretch = 1 + velocity @ delay * 1e-6
    lag = None
    if sweep.get("crossing") is not None:
        # Compare the instant of passage through the *same* image pixel
        # as at rest with the stage crossing the original coordinate.
        t_dot = t.mean() + ((still["center"][along] - intercept[along]) /
                            velocity[along])
        lag = float(t_dot - sweep["crossing"])
    return dict(axis=axis, sign=sweep["sign"], requested=sweep["fovs"],
                latency_s=lag,
                mm_s=sweep.get("cruise_mm_s", sweep.get("velocity")),
                commanded_mm_s=sweep.get("velocity"),
                expected=sweep.get("expected", sweep["fovs"]),
                actual=abs(float(velocity[along] / stretch)) / wh[along],
                velocity=velocity.tolist(), delay_us=delay.tolist(),
                frames=len(samples), duration=sweep["duration"],
                jitter=float(np.percentile(abs(residual[:, 1-along]), 90)),
                blur=max(0., float(edges[along] - still["edge"][along])),
                diameter=float(np.median([f["diameter"] for f in samples])))


def readout(runs, wh):
    """Combine opposite signs to cancel static shape and blur bias."""
    # Slow USB modes may read for nearly the entire 200 ms frame.
    # Lower rates there induce more shear than fast video at 8 fields/s.
    fast = {(r["axis"], r["requested"], r["sign"]) for r in runs
            if r["actual"] >= 1.5}
    pairs = sum((axis, rate, -1) in fast for axis, rate, sign in fast if sign == 1)
    cutoff = .4 if pairs < 2 else 1.5
    estimates = []
    for axis in "xy":
        for rate in sorted(set(r["requested"] for r in runs)):
            groups = [[r["delay_us"] for r in runs
                       if r["axis"] == axis and r["sign"] == sign and
                       r["requested"] == rate and r["actual"] >= cutoff]
                      for sign in (-1, 1)]
            if all(groups):
                estimates.append(np.mean([np.median(g, axis=0) for g in groups],
                                         axis=0) * wh / 1000)
    if len(estimates) < 2:
        return dict(kind="inconclusive")
    median = np.median(estimates, axis=0)
    i = int(np.argmax(abs(median)))
    ms = float(median[i])
    mad = float(np.max(np.median(abs(np.array(estimates) - median), axis=0)))
    kind = "rolling" if abs(ms) > max(2, 3*mad) else "inconclusive"
    if max(abs(median)) < 1 and mad < .5 and len(estimates) >= 4:
        kind = "global-like"
    return dict(kind=kind, axis="xy"[i], readout_ms=ms, mad_ms=mad,
                pairs=len(estimates), vector_ms=median.tolist())


def calibrated_rates(runs, sensor, wh):
    """Use the same timing as rendering to undo apparent center velocity.

    A single moving dot can broaden due to exposure or thresholding. Its
    area ratio then overestimates rolling stretch even on transverse passes.
    Prefer the common timing fitted from opposite directions.
    """
    if sensor["kind"] == "inconclusive":
        return runs
    delay = np.zeros(2)
    if sensor["kind"] == "rolling":
        j = "xy".index(sensor["axis"])
        delay[j] = sensor["readout_ms"] * .001 / wh[j]
    result = []
    for run in runs:
        i = "xy".index(run["axis"])
        v = np.asarray(run["velocity"])
        stretch = 1 + v @ delay
        if stretch <= 0:
            continue
        observed = abs(v[i]) / wh[i]
        result.append(dict(run, observed=float(observed),
                           actual=float(observed / stretch)))
    return result


def motion_summary(runs, wh):
    """Direction of apparent target motion under positive stage travel."""
    summary = {}
    for i, axis in enumerate("xy"):
        group = [r for r in runs if r["axis"] == axis]
        if not group:
            continue
        vectors = np.array([np.array(r["velocity"]) * r["sign"] for r in group])
        unit = vectors / np.linalg.norm(vectors, axis=1)[:, None]
        direction = np.median(unit, axis=0)
        # Delivered field count is independent of nominal objective scale.
        widths = [r["mm_s"] / r["actual"] * wh[0] / wh[i] for r in group
                  if r.get("mm_s") and r["actual"] > 0]
        residuals = [r["jitter"] for r in group if r["frames"] >= 3]
        summary[axis] = dict(
            image_direction=direction.tolist(),
            angle_deg=float(np.degrees(np.arctan2(direction[1], direction[0]))),
            x_view_mm=float(np.median(widths)) if widths else None,
            jitter_px=float(np.median(residuals)) if residuals else None,
            latency_s=arrival_delay(runs, axis), tracked=len(group))
    return summary


def paired_delays(runs, axis):
    """Pair opposite passes to cancel a stationary centering error."""
    pairs = {}
    for rate in sorted({r["requested"] for r in runs if r["axis"] == axis}):
        groups = [[r["latency_s"] for r in runs if r["axis"] == axis
                   and r["sign"] == sign and r["requested"] == rate
                   and r.get("latency_s") is not None] for sign in (-1, 1)]
        if all(groups):
            pairs[rate] = float(np.mean([np.median(g) for g in groups]))
    return pairs


def rate_delays(runs, axis):
    """Fit a time offset plus a fixed travel offset divided by speed.

    Use only tested speeds with two directions and reliable delivery.
    Keep the axis median for weak trends or too few speed pairs.
    """
    eligible = [r for r in runs if r["requested"] > 0 and
                abs(r["actual"] / r["requested"] - 1) <= .15]
    paired = paired_delays(eligible, axis)
    if len(paired) < 4:
        return {}
    x = 1 / np.array(list(paired))
    y = np.array(list(paired.values()))
    if np.ptp(y) < .010 or not np.isfinite(y).all():
        return {}
    predicted = np.polyval(np.polyfit(x, y, 1), x)
    if (np.var(y - predicted) > .1 * np.var(y) or
            predicted.min() < -.1 or predicted.max() > .5):
        return {}
    return dict(zip(paired, map(float, predicted)))


def arrival_delay(runs, axis):
    pairs = list(paired_delays(runs, axis).values())
    if len(pairs) < 2:
        return None
    median = float(np.median(pairs))
    if not -.1 <= median <= .5 or np.median(abs(np.array(pairs) - median)) > .025:
        return None
    return median
