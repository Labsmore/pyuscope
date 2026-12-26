"""
Per run analysis (cached as analysis.json in the run directory) and the
comparison of N runs (utils/objective_eval_compare.py)
All metrics are in the manifest's units: stage mm (um where named so),
pixels of the saved frames
"""

import math
import os

import numpy as np

from uscope.objective_eval import analysis, fiducial, lattice, sequence
from uscope.objective_eval.job import PITCH_MM
from uscope.objective_eval.run import EvalRun, read_run_json
from uscope.util import writej

ANALYSIS_VERSION = 9
ANALYSIS_FN = "analysis.json"
# Channel offsets beyond this (px) aren't chromatic aberration: a missed
# feature or a wrong correlation peak
MAX_CHANNEL_OFFSET_PX = 16.0
# Wavelength of the diffraction limit estimate (um)
LAMBDA_UM = 0.55


def _mean(values):
    values = [v for v in values if v is not None]
    return float(np.mean(values)) if values else None


def _load(run, rec):
    return analysis.load_image(run.abspath(rec))


def analyze_center(run, upp):
    recs = run.captures(step="center")
    if not recs:
        return None
    arr = _load(run, recs[0])
    h, w = arr.shape[:2]
    roi = None if (run.manifest.get("config")
                   or {}).get("dot_mode") else analysis.center_roi(
                       w, h, 1.0 / 3)
    mtf = analysis.image_mtf(arr)
    circles = []
    if (recs[0].get("target") or "").startswith("fiducial_"):
        for i, rec in enumerate(recs):
            m = fiducial.circular_mtf(arr if not i else _load(run, rec))
            if m:
                circles.append(m)
    out = {
        "n":
        len(recs),
        "focus_score_norm":
        _mean([r.get("focus_score_norm") for r in recs]),
        "focus_score_norm_std":
        float(np.std([r.get("focus_score_norm") or 0 for r in recs])),
        "mtf":
        mtf,
        "mtf50_cycles_px":
        mtf.get("mtf50"),
        "mtf50_lp_mm":
        None,
        "channel_offsets":
        analysis.channel_offsets(arr, roi),
    }
    if circles:
        values = [c["mtf50"] for c in circles]
        out["circular_mtf"] = dict(frames=circles,
                                   median=float(np.median(values)),
                                   spread=float(np.ptp(values)))
    if upp and mtf.get("mtf50"):
        out["mtf50_lp_mm"] = mtf["mtf50"] / upp * 1000.0
    return out


def _sweep_curves(run, recs):
    """Per channel focus curves of one grid position's sweep records"""
    config = run.manifest.get("config") or {}
    dzs = []
    indices = []
    chans = {"gray": []}
    for rec in sorted(recs, key=lambda r: r.get("sweep_i", 0)):
        arr = _load(run, rec)
        if rec.get("crop_origin") is None and rec.get("roi"):
            arr = analysis.crop(arr, rec["roi"])
        indices.append(rec.get("sweep_i", len(indices)))
        dzs.append(rec["dz"] * 1000.)
        chans["gray"].append(rec.get("focus_score_norm") or 0.)
        for c, score in analysis.channel_focus_scores(arr).items():
            chans.setdefault(c, []).append(score)
    curves = {}
    for c, scores in chans.items():
        curve = analysis.focus_curve(dzs, scores)
        if config.get("dot_mode"):
            planned = len(
                sequence.z_list(0, config["z_range_um"], config["z_step_um"]))
            fiducial.check_sweep(curve, dzs, scores, indices, planned)
        curves[c] = curve
    gray = chans["gray"]
    return dzs, gray, curves


def analyze_grid(run, upp):
    fixed = [r for r in run.captures(step="grid") if not r.get("sweep")]
    if not fixed:
        return None
    tracked = (run.manifest.get("config") or {}).get("dot_mode")
    positions = {}
    tca_r = []
    tca_b = []
    dist = []
    w = h = None
    for rec in fixed:
        key = "x%uy%u" % tuple(rec["grid"])
        arr = _load(run, rec)
        h, w = arr.shape[:2]
        roi = rec.get("roi")
        feature = rec.get("feature_px")
        px, py = feature if feature else (w / 2.0, h / 2.0)
        r_norm = analysis.norm_radius(px, py, w, h)
        offsets = analysis.channel_offsets(arr, roi)
        if offsets and any(
                abs(o["dx"]) > MAX_CHANNEL_OFFSET_PX
                or abs(o["dy"]) > MAX_CHANNEL_OFFSET_PX
                for o in offsets.values()):
            offsets = None
        pos = {
            "grid": rec["grid"],
            "field": rec["field"],
            "feature_px": feature,
            "r_norm": r_norm,
            "sharpness": rec.get("focus_score_norm"),
            "offsets": offsets,
        }
        if offsets:
            r_px = math.hypot(px - w / 2.0, py - h / 2.0)
            for c, samples in (("r", tca_r), ("b", tca_b)):
                radial = analysis.radial_component(offsets[c]["dx"],
                                                   offsets[c]["dy"], px, py, w,
                                                   h)
                pos["radial_%s_px" % c] = radial
                samples.append((r_px, radial))
        if feature and upp and rec.get("offset_mm"):
            ox, oy = rec["offset_mm"]
            r_u = math.hypot(ox, oy) * 1000.0 / upp / analysis.half_diagonal(
                w, h)
            dist.append((r_u, r_norm))
        sweep = [
            r for r in run.captures(step="grid", sweep=True)
            if r.get("grid") == rec["grid"]
        ]
        if sweep:
            dzs, gray, curves = _sweep_curves(run, sweep)
            pos["sweep_dz_um"] = dzs
            pos["sweep_scores"] = gray
            pos["curves"] = curves
            pos["best_dz_um"] = curves["gray"]["best_z"]
            pos["width_um"] = curves["gray"]["width"]
            pos["clipped"] = curves["gray"]["clipped"]
            if tracked:
                pos["excluded"] = (run.manifest.get("results", {}).get(
                    "grid", {}).get(key) or {}).get("excluded")
                if curves["gray"].get("issue"):
                    pos["issue"] = curves["gray"]["issue"]
                else:
                    peak = max(sweep, key=lambda rec: rec["focus_score_norm"])
                    pos["circular_mtf"] = fiducial.circular_mtf(
                        _load(run, peak))
            for c in analysis.CHANNELS:
                if c in curves and pos["best_dz_um"] is not None:
                    pos["best_dz_um_" + c] = curves[c]["best_z"]
        positions[key] = pos

    center = None
    corners = []
    for pos in positions.values():
        fx, fy = pos["field"]
        if fx == 0 and fy == 0:
            center = pos
        elif fx != 0 and fy != 0:
            corners.append(pos)
    best = [p.get("best_dz_um") for p in positions.values()]
    best = [b for b in best if b is not None]
    out = {
        "positions": positions,
        "n": len(positions),
        "field_curvature_um": (max(best) - min(best)) if best else None,
        "center_vs_corners_um": None,
        "corner_center_sharpness": None,
        "dof_um": center.get("width_um") if center else None,
        "axial_rb_um": None,
        "axial_rb_um_mean": None,
        "tca": {
            "kr": analysis.tca_linear(tca_r),
            "kb": analysis.tca_linear(tca_b),
            "max_rb_px": None,
        },
        "distortion": analysis.distortion_poly3(dist) if dist else None,
    }
    if tracked:
        if len(best) < 2:
            out["field_curvature_um"] = None
        if len(set(round(u, 4) for u, d in dist if u > 0)) < 2:
            out["distortion"] = None
        if len(tca_r) < 2:
            out["tca"]["kr"] = out["tca"]["kb"] = None
        repeat = run.captures(step="center_repeat", sweep=True)
        out["invalid_sites"] = run.manifest["config"]["grid_n"]**2 - len(best)
        if repeat:
            dzs, gray, curves = _sweep_curves(run, repeat)
            out["repeat"] = dict(sweep_dz_um=dzs,
                                 sweep_scores=gray,
                                 curve=curves["gray"])
            if curves["gray"]["best_z"] is not None:
                if center and center.get("best_dz_um") is not None:
                    out["drift_um"] = curves["gray"]["best_z"] - center[
                        "best_dz_um"]
                peak = max(repeat, key=lambda r: r["focus_score_norm"])
                out["repeat"]["circular_mtf"] = fiducial.circular_mtf(
                    _load(run, peak))
        rejected = [
            r for r in run.captures(step="burst")
            if r["burst_i"] == 0 and r["quality"]["reason"]
        ]
        out["sweep_retries"] = len(
            run.manifest.get("results", {}).get("sweep_retries", {}))
        out["rejected_bursts"] = len(rejected)
        # Older runs allowed only two attempts. New captures explicitly
        # mark the last failed triplet, irrespective of the retry budget.
        out["excluded_bursts"] = sum(
            r.get("exhausted", r["attempt"] == 1) for r in rejected)
        out["max_motion_px"] = max(
            (r["quality"]["span_px"] for r in run.captures()
             if (r.get("quality") or {}).get("span_px") is not None),
            default=None)
        if center:
            out["center_dz_um"] = center.get("best_dz_um")
            out["best_center_mtf50"] = (center.get("circular_mtf")
                                        or {}).get("mtf50")
    if center and corners:
        cb = _mean([c.get("best_dz_um") for c in corners])
        if cb is not None and center.get("best_dz_um") is not None:
            out["center_vs_corners_um"] = cb - center["best_dz_um"]
        cs = _mean([c.get("sharpness") for c in corners])
        if cs is not None and center.get("sharpness"):
            out["corner_center_sharpness"] = cs / center["sharpness"]
    axial = []
    for pos in positions.values():
        r = pos.get("best_dz_um_r")
        b = pos.get("best_dz_um_b")
        if r is not None and b is not None:
            axial.append(r - b)
            if pos is center:
                out["axial_rb_um"] = r - b
    out["axial_rb_um_mean"] = _mean(axial)
    rb = [
        abs(p.get("radial_r_px", 0) - p.get("radial_b_px", 0))
        for p in positions.values() if p.get("offsets")
    ]
    if rb:
        out["tca"]["max_rb_px"] = float(max(rb))
    return out


def analyze_targets(run, upp):
    out = {}
    for rec in run.captures(step="targets"):
        point = rec.get("target")
        entry = {
            "z": (rec.get("pos") or {}).get("z"),
            "focus_score_norm": rec.get("focus_score_norm"),
        }
        if point in PITCH_MM:
            arr = _load(run, rec)
            ruler = analysis.ruler_pitch(arr)
            entry["ruler"] = {
                k: v
                for k, v in ruler.items() if k != "positions"
            }
            if ruler["n"] and upp:
                pitch_um = ruler["pitch_px"] * upp
                nominal = PITCH_MM[point] * 1000.0
                entry["pitch_um"] = pitch_um
                entry["scale_error"] = pitch_um / nominal - 1.0
        out[point] = entry
    return out or None


def analyze_clear(run, exposure):
    recs = run.captures(step="clear")
    if not recs:
        return None
    acc = None
    for rec in recs:
        arr = _load(run, rec).astype(np.float32)
        acc = arr if acc is None else acc + arr
    mean = acc / len(recs)
    level = analysis.center_level(mean)
    profile = analysis.radial_profile(mean)
    k = analysis.vignetting_fit(profile["r"], profile["mean"])
    out = {
        "n":
        len(recs),
        "center_level":
        level,
        "center_level_per_us":
        None,
        "profile":
        profile,
        "corner_center":
        profile["mean"][-1] /
        profile["mean"][0] if profile["mean"][0] else None,
        "vignetting": {
            "k1": k[0],
            "k2": k[1],
            "k3": k[2]
        },
        "feature_contrast":
        recs[0].get("feature_contrast"),
    }
    if exposure:
        out["center_level_per_us"] = {
            c: v / exposure
            for c, v in level.items()
        }
    for c in analysis.CHANNELS:
        key = c + "_mean"
        if key in profile:
            kc = analysis.vignetting_fit(profile["r"], profile[key])
            out["vignetting"][c] = {"k1": kc[0], "k2": kc[1], "k3": kc[2]}
    return out


def lensfun_models(out, manifest):
    """Fitted models in lensfun's parameterization, see docs"""
    imager = manifest.get("imager") or {}
    grid = out.get("grid") or {}
    clear = out.get("clear") or {}
    return {
        "image": {
            "width": imager.get("width"),
            "height": imager.get("height"),
        },
        "object_um_per_pixel": out.get("um_per_pixel"),
        "distortion": {
            "model": "poly3",
            "k1": (grid.get("distortion") or {}).get("k1"),
        },
        "tca": {
            "model": "linear",
            "kr": (grid.get("tca") or {}).get("kr"),
            "kb": (grid.get("tca") or {}).get("kb"),
        },
        "vignetting": {
            "model": "pa",
            "k1": (clear.get("vignetting") or {}).get("k1"),
            "k2": (clear.get("vignetting") or {}).get("k2"),
            "k3": (clear.get("vignetting") or {}).get("k3"),
        },
    }


def analyze_stationary(run):
    # Imported crosshair acquisitions can have a different Z range and
    # motion threshold from the dot stack (including a replacement sweep).
    config = (run.manifest.get("stationary_config")
              or run.manifest.get("config") or {})
    if not (config.get("stationary") or config.get("comprehensive")): return None
    if not run.captures(step="stationary"):
        return run.manifest.get("results",{}).get("stationary")
    planned = len(sequence.z_list(0, config["z_range_um"],
                                  config["z_step_um"]))
    groups = {}
    for rec in run.captures(step="stationary"):
        groups.setdefault((rec["dz_um"], rec["attempt"]), []).append(rec)
    samples = {}
    for (dz, _), records in sorted(groups.items()):
        if dz not in samples or samples[dz]["reason"]:
            samples[dz] = lattice.burst(
                [lattice.measure(_load(run, r)) for r in records],
                config["motion_limit_px"])
    return lattice.summarize(samples, planned)


def analyze_run(path, force=False, log=None):
    """Analysis of one run directory, cached in analysis.json"""
    log = log or (lambda s: None)
    run = EvalRun.load(path)
    n = len(run.manifest.get("captures") or [])
    cache = os.path.join(path, ANALYSIS_FN)
    if not force and os.path.exists(cache):
        try:
            cached = read_run_json(cache)
            if cached.get(
                    "analysis_version") == ANALYSIS_VERSION and cached.get(
                        "n_captures") == n and cached.get("status")==run.manifest.get("status"):
                return cached
        except Exception:
            pass
    m = run.manifest
    obj = m.get("objective") or {}
    upp = (obj.get("pyuscope") or {}).get("um_per_pixel")
    probe = (m.get("field") or {}).get("probe_um_per_pixel")
    exposure = (m.get("imager") or {}).get("exposure")
    out = {
        "analysis_version":
        ANALYSIS_VERSION,
        "run_id":
        m.get("run_id"),
        "path":
        path,
        "label":
        run.label(),
        "status":
        m.get("status"),
        "objective":
        obj,
        "um_per_pixel":
        upp,
        "exposure":
        exposure,
        "n_captures":
        n,
        "diffraction_lp_mm":
        (2 * obj["na"] / LAMBDA_UM * 1000.0) if obj.get("na") else None,
    }
    out["stationary"] = analyze_stationary(run)
    stack = out["stationary"]
    if stack and not stack["reason"]:
        reference = run.captures(step="reference")
        if reference and reference[0].get("pos", {}).get("z") is not None:
            out["stationary_focus_mm"] = reference[0]["pos"][
                "z"] + stack["focus_um"] / 1000.

    out["probe_um_per_pixel"] = probe
    out["target"] = (m.get("config") or {}).get("primary")
    out["grid_extent"] = (m.get("field") or {}).get("grid_extent",
                                                    (m.get("config")
                                                     or {}).get("grid_extent"))
    log("%s: center" % out["label"])
    out["center"] = analyze_center(run, upp)
    log("%s: grid" % out["label"])
    out["grid"] = analyze_grid(run, upp)
    log("%s: targets" % out["label"])
    out["targets"] = analyze_targets(run, upp)
    log("%s: clear" % out["label"])
    out["clear"] = analyze_clear(run, exposure)
    out["lensfun"] = lensfun_models(out, m)
    writej(cache, out)
    return out


"""
Comparison
"""


def _get(d, *keys):
    for k in keys:
        if d is None:
            return None
        d = d.get(k)
    return d


# (title, getter, format)
METRICS = [
    ("Serial", lambda a: _get(a, "objective", "serial"), "%s"),
    ("Run status", lambda a: a.get("status"), "%s"),
    ("Objective NA", lambda a: _get(a, "objective", "na"), "%0.3g"),
    ("Magnification", lambda a: _get(a, "objective", "magnification"),
     "%0.3g"),
    ("um / pixel (object)", lambda a: a.get("um_per_pixel"), "%0.4g"),
    ("Primary target", lambda a: a.get("target"), "%s"),
    ("Grid extent", lambda a: a.get("grid_extent"), "%.2f"),
    ("Exposure", lambda a: a.get("exposure"), "%0.5g"),
    ("MTF50 (cycles / px)", lambda a: _get(a, "center", "mtf50_cycles_px"),
     "%0.3f"),
    ("MTF50 (lp / mm, object)", lambda a: _get(a, "center", "mtf50_lp_mm"),
     "%0.1f"),
    ("Diffraction cutoff (lp / mm)", lambda a: a.get("diffraction_lp_mm"),
     "%0.0f"),
    ("Center best Z vs start (um)", lambda a: _get(a, "grid", "center_dz_um"),
     "%+.2f"),
    ("Circular MTF50 at start (cy/px)",
     lambda a: _get(a, "center", "circular_mtf", "median"), "%.3f"),
    ("Circular MTF50 span (cycles/px)",
     lambda a: _get(a, "center", "circular_mtf", "spread"), "%.3f"),
    ("Center circular MTF50 at peak (cy/px)",
     lambda a: _get(a, "grid", "best_center_mtf50"), "%.3f"),
    ("Repeat circular MTF50 at peak (cy/px)",
     lambda a: _get(a, "grid", "repeat", "circular_mtf", "mtf50"), "%.3f"),
    ("Stationary issue", lambda a: _get(a, "stationary", "reason"), "%s"),
    ("Stationary planned levels", lambda a: _get(a, "stationary", "planned"),
     "%d"),
    ("Stationary Z levels", lambda a: _get(a, "stationary", "accepted"), "%d"),
    ("Stationary fitted stage Z (mm)", lambda a: a.get("stationary_focus_mm"),
     "%.6f"),
    ("Stationary focus offset (um)",
     lambda a: _get(a, "stationary", "focus_um"), "%.3f"),
    ("Stationary range (um)", lambda a: _get(a, "stationary", "range_um"),
     "%.3f"),
    ("Stationary plane residual RMS (um)",
     lambda a: _get(a, "stationary", "residual_rms_um"), "%.3f"),
    ("Stationary X pitch (px)", lambda a:
     (_get(a, "stationary", "pitch") or [None, None])[0], "%.3f"),
    ("Stationary Y pitch (px)", lambda a:
     (_get(a, "stationary", "pitch") or [None, None])[1], "%.3f"),
    ("Stationary slope X (um/pitch)", lambda a:
     (_get(a, "stationary", "plane_um_per_pitch") or [None, None])[0],
     "%+.3f"),
    ("Stationary slope Y (um/pitch)", lambda a:
     (_get(a, "stationary", "plane_um_per_pitch") or [None, None])[1],
     "%+.3f"),
    ("Stationary rotation (deg)", lambda a: _get(a, "stationary", "rotation"),
     "%+.3f"),
    ("Stationary grid angle (deg)", lambda a: _get(a, "stationary", "angle"),
     "%.3f"),
    ("Probe X (um/px)", lambda a: _get(a, "probe_um_per_pixel", "x"), "%.4g"),
    ("Probe Y (um/px)", lambda a: _get(a, "probe_um_per_pixel", "y"), "%.4g"),
    ("Center focus shift (um)", lambda a: _get(a, "grid", "drift_um"),
     "%+.2f"),
    ("Rejected bursts incl. retries",
     lambda a: _get(a, "grid", "rejected_bursts"), "%u"),
    ("Reacquired sweeps", lambda a: _get(a, "grid", "sweep_retries"), "%u"),
    ("Failed burst retries", lambda a: _get(a, "grid", "excluded_bursts"),
     "%u"),
    ("Missing or invalid focus sites",
     lambda a: _get(a, "grid", "invalid_sites"), "%u"),
    ("Maximum burst motion (px)", lambda a: _get(a, "grid", "max_motion_px"),
     "%.2f"),
    ("MTF edges used", lambda a: _get(a, "center", "mtf", "n"), "%u"),
    ("Center sharpness (norm)",
     lambda a: _get(a, "center", "focus_score_norm"), "%0.4g"),
    ("Corner / center sharpness",
     lambda a: _get(a, "grid", "corner_center_sharpness"), "%0.2f"),
    ("Field curvature spread (um)",
     lambda a: _get(a, "grid", "field_curvature_um"), "%0.1f"),
    ("Corners vs center focus (um)",
     lambda a: _get(a, "grid", "center_vs_corners_um"), "%+0.1f"),
    ("DoF: focus curve FWHM (um)", lambda a: _get(a, "grid", "dof_um"),
     "%0.1f"),
    ("Axial color R - B at center (um)",
     lambda a: _get(a, "grid", "axial_rb_um"), "%+0.1f"),
    ("Axial color R - B mean (um)",
     lambda a: _get(a, "grid", "axial_rb_um_mean"), "%+0.1f"),
    ("Lateral color kr", lambda a: _get(a, "grid", "tca", "kr"), "%0.5f"),
    ("Lateral color kb", lambda a: _get(a, "grid", "tca", "kb"), "%0.5f"),
    ("Lateral color max |R - B| (px)",
     lambda a: _get(a, "grid", "tca", "max_rb_px"), "%0.2f"),
    ("Distortion poly3 k1", lambda a: _get(a, "grid", "distortion", "k1"),
     "%+0.4f"),
    ("Ruler 0.1 mm scale error",
     lambda a: _get(a, "targets", "div_0p1mm", "scale_error"), "%+0.4f"),
    ("Ruler 0.01 mm scale error",
     lambda a: _get(a, "targets", "div_0p01mm", "scale_error"), "%+0.4f"),
    ("Clear center level", lambda a: _mean(
        (_get(a, "clear", "center_level") or {}).values()), "%0.1f"),
    ("Clear center level / us", lambda a: _mean(
        (_get(a, "clear", "center_level_per_us") or {}).values()), "%0.4g"),
    ("Vignetting corner / center", lambda a: _get(a, "clear", "corner_center"),
     "%0.3f"),
    ("Vignetting k1", lambda a: _get(a, "clear", "vignetting", "k1"),
     "%+0.3f"),
]


def compare(analyses):
    """[{"metric", "values": [per run]}] over METRICS"""
    rows = []
    for title, getter, fmt in METRICS:
        values = []
        for a in analyses:
            try:
                values.append(getter(a))
            except Exception:
                values.append(None)
        rows.append({"metric": title, "values": values, "fmt": fmt})
    return rows


def fmt_value(v, fmt="%s"):
    if v is None:
        return "-"
    try:
        return fmt % v
    except (TypeError, ValueError):
        return str(v)


def format_table(rows, labels):
    """Text table, metric per row, run per column"""
    cols = [["Metric"] + [r["metric"] for r in rows]]
    for i, label in enumerate(labels):
        cols.append([label] +
                    [fmt_value(r["values"][i], r["fmt"]) for r in rows])
    widths = [max(len(c) for c in col) for col in cols]
    lines = []
    for ri in range(len(cols[0])):
        line = "  ".join((col[ri].ljust(w) if ci == 0 else col[ri].rjust(w))
                         for ci, (col, w) in enumerate(zip(cols, widths)))
        lines.append(line.rstrip())
        if ri == 0:
            lines.append("  ".join("-" * w for w in widths))
    return "\n".join(lines)


def format_field_table(a):
    """Per field position detail of one run"""
    grid = a.get("grid") or {}
    positions = grid.get("positions") or {}
    if not positions:
        return "(no grid)"
    lines = [
        "%-6s %-14s %6s %9s %9s %8s %8s %8s %8s %7s %8s %8s" %
        ("pos", "field", "r", "sharp", "best dz", "FWHM", "dz R", "dz G",
         "dz B", "R-B px", "Circ50", "Excluded")
    ]
    for key in sorted(positions):
        p = positions[key]
        rb = None
        if "radial_r_px" in p and "radial_b_px" in p:
            rb = p["radial_r_px"] - p["radial_b_px"]
        lines.append("%-6s %-14s %6.2f %9s %9s %8s %8s %8s %8s %7s %8s %8s" % (
            key,
            "%+0.2f, %+0.2f" % tuple(p["field"]),
            p["r_norm"],
            fmt_value(p.get("sharpness"), "%0.4g"),
            fmt_value(p.get("best_dz_um"), "%+0.1f"),
            fmt_value(p.get("width_um"), "%0.1f"),
            fmt_value(p.get("best_dz_um_r"), "%+0.1f"),
            fmt_value(p.get("best_dz_um_g"), "%+0.1f"),
            fmt_value(p.get("best_dz_um_b"), "%+0.1f"),
            fmt_value(rb, "%+0.2f"),
            fmt_value(_get(p, "circular_mtf", "mtf50"), "%.3f"),
            fmt_value(p.get("excluded")),
        ))
    return "\n".join(lines)
