"""
Camera response from an exposure sweep of a static target
Solves a per channel LUT value <=> linear exposure, used by flat field
correction and software auto exposure
"""

import os
from copy import copy

import numpy as np
from PIL import Image

from uscope.cal.analysis.illumination import (frame_full_scale, load_frame,
                                              stack_median)
from uscope.cal.analysis.linearity import (LUT_SIZE, PLATEAU_EPS, bin_frame,
                                           consistency, fit_lut_response,
                                           lut_summary)
from uscope.cal.base import Calibration, Check, Quality, Result, ScopeKind
from uscope.cal.calibrations.flat_field import (_clamp, restore_exposure,
                                                settled_capture)
from uscope.cal.dataset import record_capture_format
from uscope.cal.store import CalEntry, illumination_filename
from uscope.util import utcnow

# Exposure ratio between sweep points. Neighbors need to overlap a lot in value
STEP = {Quality.QUICK: 1.25, Quality.FULL: 1.15}
REPEATS = {Quality.QUICK: 2, Quality.FULL: 3}
MAX_POINTS = {Quality.QUICK: 40, Quality.FULL: 64}
# Pass: frames whose median is well inside the curve (LUT counts)
WELL_EXPOSED = (50.0, 220.0)
# Linearized + exposure normalized ratio to the reference frame: P95 / P5
# (includes noise, a few percent even for neighboring exposures) and its median
MAX_SPREAD = 1.15
MAX_LEVEL_ERROR = 0.05
MIN_VALID_FRAMES = 6
CHANNEL_NAMES = {1: ("Y", ), 3: ("R", "G", "B")}
CHANNEL_COLORS = {1: ("#444444", ), 3: ("#c23b3b", "#2f8f4e", "#2f6fc2")}


def _frame_means(cap):
    """Per channel frame mean in LUT counts"""
    arr = cap.data if cap.data is not None else np.asarray(cap.image)
    k = (LUT_SIZE - 1) / frame_full_scale(arr)
    if arr.ndim == 2:
        arr = arr[:, :, None]
    return arr[::4, ::4].mean(axis=(0, 1), dtype=np.float64) * k


def _same(a, b):
    return bool(np.all(np.abs(np.asarray(a) - np.asarray(b)) < PLATEAU_EPS))


def average_exposure(ctx, first, count):
    """Average independent frames at fixed exposure without retaining a stack."""
    def pixels(cap):
        return cap.data if cap.data is not None else np.asarray(cap.image)

    frame = pixels(first)
    total = frame.astype(np.float32)
    for _ in range(count - 1):
        ctx.check_running()
        other = pixels(ctx.image_captured(mode="raw"))
        if other.shape != frame.shape or other.dtype != frame.dtype:
            raise ValueError("Frame format changed during exposure averaging")
        total += other
    total /= count
    np.rint(total, out=total)
    averaged = copy(first)
    if first.data is not None:
        averaged.data = total.astype(frame.dtype)
    else:
        averaged.image = Image.fromarray(total.astype(frame.dtype))
    return averaged


class ExposureLinearityCal(Calibration):
    name = "exposure_linearity"
    title = "Exposure linearity"
    description = (
        "Before starting, position the stage over the uniform flat field "
        "target and leave the illumination on. Sweeps exposure from the "
        "darkest the camera gets to where everything is saturated, then "
        "solves the camera's response per channel. Flat field uses it to "
        "correct in linear light. Re-run if camera image settings (gamma, "
        "contrast, gain...) change.")
    # The sensor + its image processing, not the optics or the scene
    scope_kind = ScopeKind.IMAGER
    cal_keys = ("imager.response", )
    cal_scope_fields = ("pixel_format", )
    result_plot = "linearity.png"

    def estimate_seconds(self, ctx, quality=Quality.QUICK):
        return 60 if quality == Quality.QUICK else 180

    def preflight(self, ctx):
        return [
            Check("Fixed scene", True,
                  "Use a static target. Auto exposure is held off",
                  blocking=False),
        ]

    def _capture_exposure(self, ctx, ds, exp, repeats):
        """Save repeats at exposure exp. Returns the frame means"""
        ctx.check_running()
        ctx.set_exposure(int(exp))
        for r in range(repeats):
            cap = settled_capture(ctx) if r == 0 else ctx.image_captured(
                mode="raw")
            count = ds.manifest["params"].get("frames_per_repeat", 1)
            if count > 1:
                cap = average_exposure(ctx, cap, count)
            record_capture_format(ds, cap)
            means = _frame_means(cap)
            basename = "e%06d_r%02u.tif" % (int(exp), r)
            cap.save(ds.capture_path(basename))
            ds.manifest["captures"].append({
                "fn": "images/%s" % basename,
                "exposure": int(exp),
                "repeat": r,
                "mean": [round(float(x), 2) for x in means],
            })
        return means

    def collect(self, ctx, ds, quality=Quality.QUICK):
        step = STEP[quality]
        repeats = REPEATS[quality]
        max_points = MAX_POINTS[quality]
        if ctx.option(self.name, "dense_sweep", False):
            # Insert a logarithmic midpoint between successive levels.
            step = step ** .5
            max_points *= 2
        current = ctx.exposure()
        if current is None:
            raise ValueError("Camera has no exposure control")
        rng = ctx.exposure_range()
        ae_was = ctx.get_auto_exposure()
        ds.manifest["params"] = {
            "step": step,
            "repeats": repeats,
            "frames_per_repeat": ctx.option(self.name, "frames_per_repeat", 1),
            "start_exposure": current,
            "exposure_range": rng,
        }
        ds.manifest["exposure"] = current
        ds.save_manifest()
        with ctx.camera_auto_exposure_off():
            try:
                if ae_was:
                    ctx.log("Turning off auto exposure")
                    ctx.set_auto_exposure(False)
                ds.manifest["disp_properties"] = ctx.get_disp_properties()
                ds.save_manifest()
                exposures = self._sweep(ctx, ds, current, rng, step, repeats,
                                        max_points)
            finally:
                restore_exposure(ctx, current, ae_was)
        ds.manifest["params"]["exposures"] = exposures
        ds.save_manifest()

    def _sweep(self, ctx, ds, start, rng, step, repeats, max_points):
        """
        Down from start until the frame stops getting darker, then up from
        start until it stops getting brighter. Returns the exposures used
        """
        exposures = [int(_clamp(start, rng))]
        ctx.progress(0.0, "Exposure %u" % exposures[0])
        first = self._capture_exposure(ctx, ds, exposures[0], repeats)

        def walk(direction, stable_needed):
            exp = exposures[0]
            last = first
            stable = 0
            while len(exposures) < max_points:
                new = exp * step if direction > 0 else exp / step
                new = int(round(_clamp(new, rng)))
                # Small exposures: 1.25x of 3 rounds to 3
                if new == exp:
                    new = int(_clamp(exp + direction, rng))
                    if new == exp:
                        return
                exp = new
                exposures.append(exp)
                ctx.progress(
                    min(0.99,
                        len(exposures) / max_points), "Exposure %u" % exp)
                means = self._capture_exposure(ctx, ds, exp, repeats)
                stable = stable + 1 if _same(means, last) else 0
                last = means
                if stable >= stable_needed:
                    return

        # Dim enough that one point looks the same by chance: want two
        walk(-1, 2)
        walk(1, 1)
        return sorted(exposures)

    def analyze(self, ds, log=None):
        log = log or (lambda s: None)
        by_exp = {}
        for rec in ds.captures():
            by_exp.setdefault(rec["exposure"],
                              []).append(ds.capture_abspath(rec))
        exposures = sorted(by_exp)
        if len(exposures) < MIN_VALID_FRAMES:
            return Result(self.name,
                          ok=False,
                          message="Need at least %u exposures, got %u" %
                          (MIN_VALID_FRAMES, len(exposures)))
        full_scale = frame_full_scale(load_frame(by_exp[exposures[0]][0]))
        frames = [bin_frame(stack_median(by_exp[e])) for e in exposures]
        try:
            response, info = fit_lut_response(exposures,
                                              frames,
                                              full_scale=full_scale)
        except ValueError as e:
            return Result(self.name, ok=False, message=str(e))
        measured_at = utcnow().isoformat()
        response.meta.update(self._conditions(ds))
        response.meta["measured_at"] = measured_at
        reference, rows = consistency(response, exposures, frames)
        k = (LUT_SIZE - 1) / full_scale
        well = []
        for row in rows:
            frame = frames[exposures.index(int(row["exposure"]))]
            level = np.median(frame, axis=(0, 1)) * k
            if level.min() >= WELL_EXPOSED[0] and level.max() <= WELL_EXPOSED[1]:
                well.append(row)
        spread = max((max(r["linear"]) for r in well), default=None)
        spread_raw = max((max(r["raw"]) for r in well), default=None)
        level_error = max(
            (max(abs(x - 1.0) for x in r["level"]) for r in well), default=None)
        problems = []
        if len(well) + 1 < MIN_VALID_FRAMES:
            problems.append(
                "only %u exposures in the well exposed range, want %u" %
                (len(well) + 1, MIN_VALID_FRAMES))
        if spread is not None and spread > MAX_SPREAD:
            problems.append("exposure consistency %0.3f over %0.2f" %
                            (spread, MAX_SPREAD))
        if level_error is not None and level_error > MAX_LEVEL_ERROR:
            problems.append("level off by %0.1f%% over %0.0f%%" %
                            (level_error * 100, MAX_LEVEL_ERROR * 100))
        if max(info["monotonic_fix"]) > 0.05:
            problems.append("response not monotonic: scene moved?")
        if not all(response.meta["ceiling_reached"]):
            log("WARNING: sweep never saturated: ceiling is a guess")
        if not response.meta["floor_reached"]:
            log("Sweep didn't reach the camera's minimum exposure")
        ok = not problems
        message = ("consistency %s (raw %s), %u exposures" %
                   (_fmt(spread), _fmt(spread_raw), len(exposures)))
        if problems:
            message = "; ".join(problems)
        response.save(os.path.join(ds.path, "response.npz"))
        summary = lut_summary(response)
        self._plot(ds, exposures, response, info, rows, reference)
        values = {
            "consistency": spread,
            "consistency_raw": spread_raw,
            "level_error": level_error,
            "n_exposures": len(exposures),
            "n_well_exposed": len(well) + 1,
            "reference_exposure": exposures[reference],
            "floor": summary["floor"],
            "ceiling": summary["ceiling"],
            "black_level": summary["black_level"],
        }
        stats = {
            "valid": summary["valid"],
            "consistency_rows": rows,
            "exposure_error": _clean(info["exposure_error"]),
            "exposures": exposures,
            "n_floor_frames": info["n_floor"],
            "n_ceiling_frames": info["n_ceiling"],
        }
        log(message)
        scope = {}
        imager = ds.manifest.get("imager") or {}
        if imager.get("pixel_format"):
            scope["pixel_format"] = imager["pixel_format"]
        entry = CalEntry(key="imager.response",
                         value=summary,
                         scope=scope,
                         measured_at=measured_at,
                         extra=self._conditions(ds))
        return Result(self.name,
                      values=values,
                      ok=ok,
                      message=message,
                      stats=stats,
                      entries=[entry],
                      extra={"response": response})

    def _conditions(self, ds):
        """What the response is only valid for"""
        imager = ds.manifest.get("imager") or {}
        props = ds.manifest.get("disp_properties") or {}
        ret = {
            "disp_properties": props,
            "pixel_format": imager.get("pixel_format"),
            "gain": props.get("Gain", props.get("expoagain")),
        }
        return {k: v for k, v in ret.items() if v is not None}

    def apply(self, result, store, source=None):
        if not result.entries:
            return []
        entry = result.entries[0]
        response = result.extra.get("response")
        if response is not None:
            rel = illumination_filename("response", entry.scope)
            response.save(os.path.join(store.dir, rel))
            entry.file = rel
        entry.source = source
        store.set(entry)
        return [entry]

    def result_tables(self, values, stats, params):
        if not values.get("ceiling"):
            return []
        channels = len(values["ceiling"])
        names = CHANNEL_NAMES.get(channels) or tuple(
            str(i) for i in range(channels))

        def row(label, key, tip):
            return (label, ["%0.1f" % x for x in values[key]], tip)

        tables = [("Response", list(names), [
            row("Ceiling", "ceiling",
                "Values at or above this are saturated: never trusted"),
            row("Floor", "floor",
                "Darkest level the sweep reached: the camera's minimum "
                "exposure, not its black level"),
            row("Black level", "black_level",
                "Value at zero light, extrapolated from the toe of the curve. "
                "Only a dark frame really measures it"),
        ])]
        rows = []
        if values.get("consistency") is not None:
            rows.append(("Consistency, raw",
                         [_fmt(values["consistency_raw"])],
                         "P95 / P5 of frame / reference, worst well exposed "
                         "frame and channel. Includes texture noise"))
            rows.append(("Consistency, linearized",
                         [_fmt(values["consistency"])],
                         "Same after the LUT and dividing by exposure. Pass "
                         "under %0.2f" % MAX_SPREAD))
        rows.append(("Exposures", ["%u" % values.get("n_exposures", 0)],
                     "Sweep points, well exposed ones: %u" %
                     values.get("n_well_exposed", 0)))
        tables.append(("Sweep", ["Value"], rows))
        return tables

    def _plot(self, ds, exposures, response, info, rows, reference):
        try:
            from matplotlib.figure import Figure
            names = CHANNEL_NAMES.get(response.channels) or tuple(
                str(i) for i in range(response.channels))
            colors = CHANNEL_COLORS.get(response.channels) or ("#444444", ) * 8
            fig = Figure(figsize=(12, 4), layout="constrained")
            ax_lut, ax_err, ax_con = fig.subplots(1, 3)
            values = np.arange(LUT_SIZE) * response.full_scale / (LUT_SIZE - 1)
            for c, (name, color) in enumerate(zip(names, colors)):
                xs, ys = info["points"][c]
                ax_lut.plot(xs, ys, ".", color=color, ms=1, alpha=0.25)
                top = int(
                    np.ceil(response.ceiling.reshape(-1)[c] *
                            (LUT_SIZE - 1) / response.full_scale))
                ax_lut.plot(response.lut[:top + 1, c],
                            values[:top + 1],
                            color=color,
                            lw=2,
                            label=name)
            ax_lut.set_xscale("log")
            ax_lut.set_xlabel("Relative linear exposure")
            ax_lut.set_ylabel("Camera value")
            ax_lut.set_title("Response: curve and block samples")
            ax_lut.legend(frameon=False)
            err = np.array(info["exposure_error"]) * 100
            for c, (name, color) in enumerate(zip(names, colors)):
                ax_err.plot(exposures, err[:, c], "o-", color=color, ms=3,
                            lw=2, label=name)
            ax_err.axhline(0, color="#999999", lw=1)
            ax_err.set_xscale("log")
            ax_err.set_ylim(-10, 10)
            ax_err.set_xlabel("Exposure setting")
            ax_err.set_ylabel("Residual (%)")
            ax_err.set_title("Exposure each frame implies vs setting")
            ax_err.legend(frameon=False)
            xs = [r["exposure"] for r in rows]
            for c, (name, color) in enumerate(zip(names, colors)):
                ax_con.plot(xs, [(r["raw"][c] - 1) * 100 for r in rows],
                            ":",
                            color=color,
                            lw=2,
                            label="%s raw" % name)
                ax_con.plot(xs, [(r["linear"][c] - 1) * 100 for r in rows],
                            "-",
                            color=color,
                            lw=2,
                            label="%s linearized" % name)
            ax_con.set_xscale("log")
            ax_con.set_xlabel("Exposure setting")
            ax_con.set_ylabel("Spread vs exposure %u (P95/P5, %%)" %
                              exposures[reference])
            ax_con.set_title("Cross exposure consistency")
            ax_con.legend(frameon=False, ncol=2, fontsize=8)
            for ax in (ax_lut, ax_err, ax_con):
                ax.grid(True, color="#e5e5e5", lw=0.5)
                ax.spines[["top", "right"]].set_visible(False)
            fig.savefig(os.path.join(ds.path, self.result_plot), dpi=120)
        except Exception as e:
            print("WARNING: exposure linearity plot failed: %s" % (e, ))


def _fmt(v):
    return "n/a" if v is None else "%0.3f" % v


def _clean(rows):
    """nan isn't JSON"""
    return [[None if np.isnan(x) else float(x) for x in row] for row in rows]
