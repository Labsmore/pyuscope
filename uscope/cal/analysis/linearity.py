"""
Exposure response
Measured: per channel inverse LUT (camera value => relative linear exposure)
solved from an exposure sweep (Debevec-Malik with known exposures)
Legacy: power law fit v = a * t^gamma + b
"""

import json
import os

import cv2
import numpy as np

from uscope.cal.analysis.fitting import linear_fit

# LUT entries. Spans the data's full scale at any depth
LUT_SIZE = 256
# Frame means closer than this (LUT counts) are the same level: sweep ended
PLATEAU_EPS = 0.35
# Pixels this close to the bottom of the saturated histogram count as saturated
CEILING_PERCENTILE = 1.0
# Solve weight goes to 0 this far (LUT counts) from the floor / ceiling, full
# weight at the ramp's width inside that
FLOOR_MARGIN = 1.0
FLOOR_RAMP = 6.0
CEILING_MARGIN = 2.0
CEILING_RAMP = 12.0
# Blocks with more saturated pixels than this have biased means
BLOCK_SAT_MAX = 0.02
SOLVE_BLOCKS = (32, 24)
# Second difference penalty per unit of data weight in a bin
SOLVE_SMOOTH = 0.5
# Toe: L is taken as a line through this many counts above the lowest
# trustworthy value and extended down to L = 0
TOE_FIT_COUNTS = 20.0
# Summary curve kept in the store entry
SUMMARY_KNOTS = 33
# Consistency metric: frames binned to about this width
METRIC_WIDTH = 640
# Camera controls that shape the curve: a response only holds for these values
RESPONSE_CONTROLS = ("Gain", "expoagain", "Gamma", "Contrast", "Brightness",
                     "Saturation", "Hue", "Sharpness", "Backlight Compensation")


class CameraResponse:
    """
    Per channel monotonic camera value <=> relative linear exposure

    lut: (LUT_SIZE, channels). lut[i] is the exposure of value
        i * full_scale / (LUT_SIZE - 1). 0 at and below the black level
    floor / ceiling: per channel, in sample units (see full_scale)
        Values at or above ceiling are saturated: they say nothing about the
        exposure. floor is the darkest level the sweep could reach
    meta: measurement conditions, plus "measured_at" (identifies the response)

    Shared / read-only
    """
    def __init__(self, lut, ceiling, floor=None, full_scale=255.0, meta=None):
        lut = np.asarray(lut, dtype=np.float32)
        if lut.ndim == 1:
            lut = lut[:, None]
        if lut.shape[0] != LUT_SIZE:
            raise ValueError("Bad response LUT shape %s" % (lut.shape, ))
        self.lut = lut
        self.channels = lut.shape[1]
        self.ceiling = np.asarray(ceiling, dtype=np.float32)
        self.floor = None if floor is None else np.asarray(floor,
                                                           dtype=np.float32)
        self.full_scale = float(full_scale)
        self.meta = dict(meta or {})
        self._forward = None
        self._indices = np.arange(LUT_SIZE, dtype=np.float32)

    def identity(self):
        return self.meta.get("measured_at")

    def scaled(self, full_scale):
        """Same response for samples up to full_scale"""
        k = full_scale / self.full_scale
        return CameraResponse(self.lut,
                              self.ceiling * k,
                              floor=None if self.floor is None else self.floor *
                              k,
                              full_scale=full_scale,
                              meta=self.meta)

    def _channel(self, a, c):
        return a[c] if self.channels > 1 else a[0]

    def _per_channel(self, arr, func):
        """func(channel array, channel index) over a 2D or HxWxC array"""
        if arr.ndim == 2:
            if self.channels != 1:
                raise ValueError("%u channel response on a 2D image" %
                                 (self.channels, ))
            return func(arr, 0)
        out = np.empty(arr.shape, dtype=np.float32)
        for c in range(arr.shape[2]):
            out[:, :, c] = func(arr[:, :, c], c if self.channels > 1 else 0)
        return out

    def linearize(self, arr):
        """Sample values => relative linear exposure, float32"""
        arr = np.asarray(arr)
        if arr.dtype == np.uint8 and self.full_scale == 255.0:

            def func(a, c):
                return self.lut[:, c][a]

        else:
            k = (LUT_SIZE - 1) / self.full_scale

            def func(a, c):
                return np.interp(a.astype(np.float64) * k, self._indices,
                                 self.lut[:, c])

        return self._per_channel(arr, func).astype(np.float32)

    def _forward_tables(self):
        """(exposures, indices) per channel: strictly increasing, to the ceiling"""
        if self._forward is None:
            tables = []
            k = (LUT_SIZE - 1) / self.full_scale
            ceiling = self.ceiling.reshape(-1)
            for c in range(self.channels):
                lut = self.lut[:, c].astype(np.float64)
                top = float(self._channel(ceiling, c)) * k
                end = min(LUT_SIZE - 1, int(np.floor(top)))
                # Only the last 0 entry: encode(0) is the black level
                start = max(0, int(np.searchsorted(lut, 0.0, side="right")) - 1)
                xs = lut[start:end + 1]
                ys = np.arange(start, end + 1, dtype=np.float64)
                if top > end and end + 1 < LUT_SIZE:
                    xs = np.append(xs, lut[end] + (top - end) *
                                   (lut[end + 1] - lut[end]))
                    ys = np.append(ys, top)
                tables.append((xs, ys))
            self._forward = tables
        return self._forward

    def encode(self, lin):
        """Relative linear exposure => sample values, float32. Stops at ceiling"""
        tables = self._forward_tables()
        k = self.full_scale / (LUT_SIZE - 1)

        def func(a, c):
            xs, ys = tables[c]
            return np.interp(a, xs, ys) * k

        return self._per_channel(np.asarray(lin), func).astype(np.float32)

    def saturated(self, arr):
        """Bool array: samples at or above the ceiling"""
        arr = np.asarray(arr)
        ceiling = self.ceiling.reshape(-1)
        if arr.ndim == 2:
            return arr >= ceiling[0]
        if self.channels == 1:
            return arr >= ceiling[0]
        return arr >= ceiling.reshape(1, 1, -1)

    def arrays(self, prefix=""):
        """Stored representation (ex: inside an illumination tables npz)"""
        ret = {
            prefix + "lut": self.lut,
            prefix + "ceiling": self.ceiling,
            prefix + "full_scale": np.array(self.full_scale),
            prefix + "meta": np.array(json.dumps(self.meta)),
        }
        if self.floor is not None:
            ret[prefix + "floor"] = self.floor
        return ret

    @classmethod
    def from_arrays(cls, data, prefix=""):
        """None if data doesn't hold a response"""
        if prefix + "lut" not in data:
            return None
        return cls(data[prefix + "lut"],
                   data[prefix + "ceiling"],
                   floor=data[prefix + "floor"]
                   if prefix + "floor" in data else None,
                   full_scale=float(data[prefix + "full_scale"]),
                   meta=json.loads(str(data[prefix + "meta"])))

    def save(self, path):
        parent = os.path.dirname(path)
        if parent and not os.path.exists(parent):
            os.makedirs(parent)
        # Image processing workers may be loading the previous version
        tmp = path + ".tmp.npz"
        np.savez_compressed(tmp, **self.arrays())
        os.replace(tmp, path)

    @classmethod
    def load(cls, path):
        with np.load(path) as data:
            return cls.from_arrays(data)


def response_controls_differ(measured, now):
    """
    Names of RESPONSE_CONTROLS that differ between two disp property dicts
    Controls not in both aren't known to differ
    """
    if not measured or not now:
        return []
    return [
        name for name in RESPONSE_CONTROLS
        if name in measured and name in now and measured[name] != now[name]
    ]


def bin_frame(arr, width=METRIC_WIDTH):
    """float32 with channels last, area binned to about width"""
    arr = np.asarray(arr, dtype=np.float32)
    f = max(1, arr.shape[1] // width)
    if f > 1:
        arr = cv2.resize(arr, (arr.shape[1] // f, arr.shape[0] // f),
                         interpolation=cv2.INTER_AREA)
    if arr.ndim == 2:
        arr = arr[:, :, None]
    return arr


def _blocks(arr, blocks=SOLVE_BLOCKS):
    """Block means of a HxWxC frame: (n blocks, C)"""
    out = cv2.resize(arr, blocks, interpolation=cv2.INTER_AREA)
    return out.reshape(-1, arr.shape[2])


def find_floor(means, eps=PLATEAU_EPS):
    """
    Frames (lowest exposure first) that aren't any brighter than the first
    Returns how many, 1 if the sweep didn't reach a floor
    """
    n = 1
    while n < len(means) and np.all(np.abs(means[n] - means[0]) < eps):
        n += 1
    return n


def find_ceiling(means, eps=PLATEAU_EPS):
    """
    Per channel frames (highest exposure last) no darker than the last
    Returns how many, 1 if the sweep didn't reach a ceiling
    """
    n = np.ones(means.shape[1], dtype=int)
    for c in range(means.shape[1]):
        v = means[:, c]
        while n[c] < len(v) and abs(v[-n[c] - 1] - v[-1]) < eps:
            n[c] += 1
    return n


def _hat(z, lo, hi):
    return np.clip(np.minimum((z - lo) / FLOOR_RAMP, (hi - z) / CEILING_RAMP),
                   0.0, 1.0)


def solve_debevec_malik(log_t, z, w, smooth=SOLVE_SMOOTH):
    """
    Least squares g(z[frame, block]) = ln E[block] + log_t[frame]
    g is piecewise linear on LUT_SIZE knots: block means aren't integers
    Second difference of g penalized. Gauge: g at the center of the data is 0
    Returns (g, ln E)
    """
    n_frames, n_blocks = z.shape
    frames, blocks = np.nonzero(w > 0)
    if not len(frames):
        raise ValueError("No usable samples")
    zs = np.clip(z[frames, blocks], 0, LUT_SIZE - 1.001)
    k = zs.astype(int)
    f = zs - k
    ws = w[frames, blocks]
    n = LUT_SIZE + n_blocks
    a = np.zeros((n, n))
    b = np.zeros(n)
    rows = np.stack([k, k + 1, LUT_SIZE + blocks], axis=1)
    coef = np.stack([1 - f, f, -np.ones_like(f)], axis=1)
    rhs = log_t[frames]
    for i in range(3):
        np.add.at(b, rows[:, i], ws * coef[:, i] * rhs)
        for j in range(3):
            np.add.at(a, (rows[:, i], rows[:, j]), ws * coef[:, i] * coef[:, j])
    d2 = np.zeros((LUT_SIZE - 2, LUT_SIZE))
    i = np.arange(LUT_SIZE - 2)
    d2[i, i] = 1
    d2[i, i + 1] = -2
    d2[i, i + 2] = 1
    a[:LUT_SIZE, :LUT_SIZE] += smooth * d2.T @ d2 * (ws.sum() / LUT_SIZE)
    mid = int(np.round(np.sum(zs * ws) / ws.sum()))
    a[mid, mid] += ws.sum()
    # Blocks without data
    empty = np.flatnonzero(np.diag(a)[LUT_SIZE:] <= 0) + LUT_SIZE
    a[empty, empty] = 1.0
    x = np.linalg.solve(a, b)
    return x[:LUT_SIZE], x[LUT_SIZE:]


def _monotonic(g, lo, hi):
    """
    Strictly increasing over lo <= i <= hi, tails extended at the end slopes
    g: log LUT
    """
    ret = g.copy()
    # Average of both ways: not biased up by a noisy bin
    up = np.maximum.accumulate(ret[lo:hi + 1])
    down = np.minimum.accumulate(ret[lo:hi + 1][::-1])[::-1]
    ret[lo:hi + 1] = (up + down) / 2
    eps = 1e-5
    for i in range(lo + 1, hi + 1):
        ret[i] = max(ret[i], ret[i - 1] + eps)
    span = min(6, hi - lo)
    slope_hi = max((ret[hi] - ret[hi - span]) / max(span, 1), eps)
    ret[hi + 1:] = ret[hi] + slope_hi * np.arange(1, LUT_SIZE - hi)
    return ret


def _toe(lut, lo, floor):
    """
    Below lo L is the line through the first TOE_FIT_COUNTS above it, reaching 0
    at the black level. A log LUT can't represent L = 0 itself
    """
    hi = int(min(LUT_SIZE - 1, lo + TOE_FIT_COUNTS))
    xs = np.arange(lo, hi + 1, dtype=np.float64)
    m, b = linear_fit(xs, lut[lo:hi + 1])
    ret = lut.copy()
    if m <= 0:
        return ret, float(floor)
    # Black level can't be above what the camera showed
    black = min(-b / m, float(floor))
    m = lut[lo] / max(lo - black, 1e-3)
    ret[:lo] = np.maximum(m * (np.arange(lo) - black), 0.0)
    return ret, black


def fit_lut_response(exposures, frames, full_scale=255.0, smooth=SOLVE_SMOOTH):
    """
    Solve the inverse response from a sweep of a static scene

    exposures: increasing, known integration times (any unit)
    frames: per exposure HxWxC float array, native sample units, ideally
        binned (see bin_frame)
    Returns (CameraResponse, info)
    """
    exposures = np.asarray(exposures, dtype=np.float64)
    k = (LUT_SIZE - 1) / float(full_scale)
    frames = [np.asarray(f, dtype=np.float32) * k for f in frames]
    if len(frames) < 3:
        raise ValueError("Need at least 3 exposures")
    channels = frames[0].shape[2]
    means = np.array([f.mean(axis=(0, 1)) for f in frames])

    n_floor = find_floor(means)
    floor_reached = n_floor >= 2
    floor = np.mean([np.median(f, axis=(0, 1)) for f in frames[:n_floor]],
                    axis=0)
    n_ceiling = find_ceiling(means)
    ceiling = np.zeros(channels, dtype=np.float64)
    ceiling_reached = np.zeros(channels, dtype=bool)
    for c in range(channels):
        ceiling_reached[c] = n_ceiling[c] >= 2
        if ceiling_reached[c]:
            vals = np.concatenate(
                [f[:, :, c].ravel() for f in frames[-n_ceiling[c]:]])
            ceiling[c] = np.percentile(vals, CEILING_PERCENTILE)
        else:
            # Whatever it is, the sweep didn't get there
            ceiling[c] = min(LUT_SIZE - 1,
                             max(f[:, :, c].max() for f in frames) + 1)

    log_t = np.log(exposures)
    luts = np.zeros((LUT_SIZE, channels), dtype=np.float64)
    black = np.zeros(channels)
    valid = np.zeros((channels, 2))
    residual = np.full((len(frames), channels), np.nan)
    used = np.zeros(channels, dtype=int)
    points = []
    monotonic_fix = []
    rng = np.random.RandomState(0)
    for c in range(channels):
        one = [f[:, :, c:c + 1] for f in frames]
        z = np.stack([_blocks(f)[:, 0] for f in one])
        # Spatial floor varies (vignetting): use its bright end
        lo = np.percentile(z[n_floor - 1], 95) + FLOOR_MARGIN
        hi = ceiling[c] - CEILING_MARGIN
        w = _hat(z, lo, hi)
        w[:n_floor] = 0
        sat = np.stack(
            [_blocks((f >= ceiling[c]).astype(np.float32))[:, 0] for f in one])
        w[sat > BLOCK_SAT_MAX] = 0
        used[c] = int(np.sum(w > 0))
        g, log_e = solve_debevec_malik(log_t, z, w, smooth=smooth)
        ilo = int(np.ceil(lo))
        ihi = int(np.floor(hi))
        solved = g
        g = _monotonic(g, ilo, ihi)
        monotonic_fix.append(float(np.abs(g - solved)[ilo:ihi + 1].max()))
        gauge = np.interp((ilo + ihi) / 2, np.arange(LUT_SIZE), g)
        lut = np.exp(g - gauge)
        lut, black[c] = _toe(lut, ilo, floor[c])
        # Saturated values don't get any brighter
        top = min(LUT_SIZE - 1, int(np.ceil(ceiling[c])))
        lut[top + 1:] = lut[top]
        luts[:, c] = lut
        valid[c] = (lo, hi)
        resid = np.interp(z, np.arange(LUT_SIZE),
                          g) - log_e[None, :] - log_t[:, None]
        for j in range(len(frames)):
            if np.any(w[j] > 0):
                residual[j, c] = np.median(resid[j][w[j] > 0])
        js, bs = np.nonzero(w > 0)
        pick = rng.permutation(len(js))[:4000]
        points.append(
            (np.exp(log_e[bs[pick]] + log_t[js[pick]] - gauge),
             z[js[pick], bs[pick]] / k))

    scale = 1.0 / k
    response = CameraResponse(luts,
                              ceiling * scale,
                              floor=floor * scale,
                              full_scale=full_scale,
                              meta={
                                  "black_level": (black * scale).tolist(),
                                  "valid": (valid * scale).tolist(),
                                  "floor_reached": bool(floor_reached),
                                  "ceiling_reached":
                                  ceiling_reached.tolist(),
                              })
    info = {
        "n_floor": int(n_floor),
        "n_ceiling": n_ceiling.tolist(),
        "samples": used.tolist(),
        # Log exposure each frame looks like vs what was commanded
        "exposure_error": residual.tolist(),
        # Largest change (log exposure) needed to make the solve monotonic
        "monotonic_fix": monotonic_fix,
        # (linear exposure, value) of block samples, for plots
        "points": points,
    }
    return response, info


def consistency(response, exposures, frames, reference=None):
    """
    Cross exposure test of a static scene: frames linearized and divided by
    exposure should all equal the reference frame
    Pixels used are in the response's valid range in both frames

    frames: as fit_lut_response()
    reference: index, default the one closest to the middle of the valid range
    Returns (reference, rows)
    rows: per frame with enough pixels {"exposure", "raw": [per channel P95 / P5
        of frame / reference], "linear": [same, linearized], "level": [median
        linearized + exposure normalized ratio: 1 if proportional to exposure]}
    """
    exposures = np.asarray(exposures, dtype=np.float64)
    valid = np.asarray(response.meta["valid"])
    channels = response.channels
    linear = [response.linearize(f) for f in frames]

    def usable(f):
        return (f >= valid[:, 0].reshape(1, 1, -1)) & (f <= valid[:, 1].reshape(
            1, 1, -1))

    if reference is None:
        center = valid.mean(axis=1)
        reference = int(
            np.argmin([
                np.abs(np.median(f, axis=(0, 1)) - center).sum()
                for f in frames
            ]))
    ref_ok = usable(frames[reference])
    rows = []
    for i, f in enumerate(frames):
        if i == reference:
            continue
        ok = usable(f) & ref_ok
        if ok.mean(axis=(0, 1)).min() < 0.5:
            continue
        raw = []
        lin = []
        level = []
        for c in range(channels):
            sel = ok[:, :, c]
            ratio = f[:, :, c][sel] / np.maximum(frames[reference][:, :, c][sel],
                                                 1e-6)
            lo, hi = np.percentile(ratio, (5, 95))
            raw.append(float(hi / max(lo, 1e-9)))
            ratio = (linear[i][:, :, c][sel] / exposures[i]) / np.maximum(
                linear[reference][:, :, c][sel] / exposures[reference], 1e-9)
            lo, hi = np.percentile(ratio, (5, 95))
            lin.append(float(hi / max(lo, 1e-9)))
            level.append(float(np.median(ratio)))
        rows.append({
            "exposure": float(exposures[i]),
            "raw": raw,
            "linear": lin,
            "level": level,
        })
    return reference, rows


def lut_summary(response):
    """
    JSON form of the response for the store entry: enough for software auto
    exposure without the LUT file. Curve is the channel average, 0 to 1
    """
    k = 1.0 / response.full_scale
    top = float(np.mean(response.ceiling)) * k
    v = np.linspace(0.0, top, SUMMARY_KNOTS)
    lut = response.lut.mean(axis=1)
    return {
        "model": "lut",
        "curve_v": [round(float(x), 5) for x in v],
        "curve_l": [
            round(float(x), 6) for x in np.interp(
                v * (LUT_SIZE - 1), np.arange(LUT_SIZE), lut)
        ],
        "floor": [] if response.floor is None else
        [round(float(x), 2) for x in response.floor],
        "ceiling": [round(float(x), 2) for x in response.ceiling],
        "black_level": [round(float(x), 2) for x in response.meta["black_level"]],
        "valid": [[round(float(x), 2) for x in row]
                  for row in response.meta["valid"]],
        "full_scale": response.full_scale,
    }


def fit_response(exposures, values, min_frac=0.05, max_frac=0.90):
    """Fit v = a * t^gamma + b on the linear-ish portion of a sweep.

    exposures: commanded exposure (same units the camera uses)
    values: measured mean (0-1 normalized recommended)

    Returns a dict with a, gamma, black_level (b), linear_max, residuals.
    """
    t = np.asarray(exposures, dtype=float)
    v = np.asarray(values, dtype=float)
    if len(t) < 3:
        raise ValueError("Need at least 3 exposure samples")

    vmin, vmax = float(v.min()), float(v.max())
    span = max(vmax - vmin, 1e-9)
    lo = vmin + min_frac * span
    hi = vmin + max_frac * span
    mask = (v >= lo) & (v <= hi)
    if mask.sum() < 3:
        mask = np.ones(len(v), dtype=bool)

    t_fit = t[mask]
    v_fit = v[mask]
    m, bb = linear_fit(t_fit, v_fit)
    pred_lin = m * t + bb
    rms_lin = float(np.sqrt(np.mean((v - pred_lin)**2)))
    a, gamma, b, rms = m, 1.0, bb, rms_lin
    try:
        from scipy.optimize import curve_fit

        def power(tt, aa, gg, bb):
            return aa * np.power(np.maximum(tt, 1e-9), gg) + bb

        popt, _pcov = curve_fit(power,
                                t_fit,
                                v_fit,
                                p0=(max(m, 1e-6), 1.0, min(bb, float(v.min()))),
                                bounds=([0, 0.2, -0.2], [np.inf, 3.0, 1.0]),
                                maxfev=5000)
        pred = power(t, *popt)
        rms_p = float(np.sqrt(np.mean((v - pred)**2)))
        if rms_p <= rms_lin * 0.98:
            a, gamma, b, rms = float(popt[0]), float(popt[1]), float(
                popt[2]), rms_p
    except Exception:
        pass
    # Saturation knee: first sample above max_frac of peak
    sat = v >= hi
    linear_max = float(v[sat][0]) if sat.any() else float(v.max())
    return {
        "model": "power",
        "a": a,
        "gamma": float(gamma),
        "black_level": b,
        "linear_max": linear_max,
        "linear_min": float(lo),
        "n": int(len(t)),
        "rms": rms,
    }


def _invert_lut(target, model, exposure_now, average_now):
    """Scale exposure by the linear exposure ratio of the two levels"""
    vs = model["curve_v"]
    ls = model["curve_l"]
    # Near the ceiling the curve no longer says how far over we are
    top = vs[-1]
    now = np.interp(min(average_now, top), vs, ls)
    want = np.interp(min(target, top * 0.98), vs, ls)
    if now <= 0 or want <= 0:
        return None
    t = exposure_now * want / now
    return float(t) if np.isfinite(t) and t > 0 else None


def invert_response(target, model, exposure_now=None, average_now=None):
    """Exposure that should produce `target` (same units as fit values).

    With exposure_now / average_now, a is rescaled from the current frame:
    only gamma and black level carry over from the calibration, so it holds
    for any objective / illumination / sample.
    Falls back to a simple ratio if the model is unusable.
    """
    if model.get("model") == "lut":
        if not exposure_now or average_now is None:
            return None
        return _invert_lut(target, model, exposure_now, average_now)
    a = float(model.get("a") or 0)
    gamma = float(model.get("gamma") or 1.0)
    b = float(model.get("black_level") or 0)
    if exposure_now and average_now is not None and gamma > 0:
        if average_now <= b or target <= b:
            # At / below black level: brightness says nothing about exposure
            return None
        t = exposure_now * ((target - b) / (average_now - b))**(1.0 / gamma)
        return float(t) if np.isfinite(t) and t > 0 else None
    resid = target - b
    if a <= 0 or resid <= 0 or gamma == 0:
        if exposure_now and average_now:
            return max(1.0, exposure_now * target / max(average_now, 1e-3))
        return None
    t = (resid / a)**(1.0 / gamma)
    if not np.isfinite(t) or t <= 0:
        if exposure_now and average_now:
            return max(1.0, exposure_now * target / max(average_now, 1e-3))
        return None
    return float(t)
