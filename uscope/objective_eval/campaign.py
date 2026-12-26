"""Offline comparison of registered MR400 runs, with the first as reference."""
import json
import math
from pathlib import Path
from statistics import median

from uscope.objective_eval.compare import analyze_run
from uscope.objective_eval.run import EvalRun


def _load(path, serial, mode):
    m = EvalRun.load(str(path)).manifest
    if not serial or m["objective"].get("serial") != serial:
        raise ValueError(f"{path}: objective serial mismatch")
    if (m["status"] != "ok" or not m["config"].get(mode)
            or m["slide"]["target"] != "MR400"):
        raise ValueError(f"{path}: need a successful MR400 {mode} run")
    return m, analyze_run(str(path))


def _compatible(ref, m):
    for k in ("microscope", "imager", "motion"):
        if not ref.get(k) or m[k] != ref[k]:
            raise ValueError(f"{m['run_id']}: incompatible {k}")
    if not m["microscope"].get("serial") or m["imager"].get("auto_exposure"):
        raise ValueError("Need a microscope serial and locked exposure")


def _midpoint(m, g):
    center, drift = g.get("center_dz_um"), g.get("drift_um")
    if center is None or drift is None:
        return None
    return m["z0"] + (center + drift / 2) / 1000


def _delta(z, ref):
    return None if z is None or ref is None else (z - ref) * 1000


def same_start(a, b):
    """A changed stage registration still disqualifies a Z comparison."""
    return all((a.get('start') or {}).get(k) is not None and
               a['start'][k] == (b.get('start') or {}).get(k) for k in 'xy')


def registered_dot(m):
    """Evidence of a successful on-image check and XY probe after a shift."""
    field = m.get('field') or {}
    check = (m.get('results') or {}).get('dot_check') or {}
    probe = field.get('probe_um_per_pixel') or {}
    center = field.get('center') or {}
    expected = check.get('expected_px') or 0
    measured = check.get('measured_px') or 0
    return ((m.get('slide') or {}).get('target') == 'MR400'
            and m['config'].get('primary') == 'fiducial_0p07mm'
            and expected > 0 and .65 * expected <= measured <= 1.5 * expected
            and all((probe.get(k) or 0) > 0 and center.get(k) is not None
                    and math.isfinite(center[k]) for k in 'xy'))


def site_metrics(positions):
    """Keep the usable measurement even when the other fit failed."""
    return {
        key: (p.get('width_um'), (p.get('circular_mtf') or {}).get('mtf50'))
        for key, p in positions.items()
        if p.get('best_dz_um') is not None and not p.get('issue')
    }


def paired(ref, test, ref_scale, scale, na, rated_na=None, *, is_reference=False):
    """Require five common 3×3 sites including the center for each proxy."""
    common = set(ref) & set(test)
    widths, edges = [
        {k for k in common if (ref[k][i] or 0) > 0 and (test[k][i] or 0) > 0}
        for i in (0, 1)
    ]
    width = mtf = estimate = error = percent = None
    if na and len(widths) >= 5 and 'x1y1' in widths:
        width = na * median(math.sqrt(ref[k][0] / test[k][0]) for k in widths)
    if na and ref_scale and scale and len(edges) >= 5 and 'x1y1' in edges:
        mtf = na * median(test[k][1] / ref[k][1] for k in edges) * ref_scale / scale
    if width is not None and mtf is not None:
        estimate = (width + mtf) / 2
        if not is_reference and rated_na is not None and float(rated_na) > 0:
            error = estimate - float(rated_na)
            percent = 100 * error / float(rated_na)
    return dict(paired_sites=len(widths & edges),
                paired_width_sites=len(widths),
                paired_mtf_sites=len(edges),
                na_width_proxy=width,
                na_mtf_proxy=mtf,
                estimated_na=estimate,
                na_error=error,
                na_error_pct=percent)


def compare(entries, base="."):
    rows = []
    base = Path(base)
    for entry in entries:
        serial = entry["serial"]
        m, a = _load(base / entry["dot"], serial, "dot_mode")
        g = a["grid"]
        if not g or not m.get("field") or not m.get("start"):
            raise ValueError(f"{serial}: incomplete dot run")
        if not rows:
            ref = m
            na = m["objective"].get("na")
            mag = m["objective"].get("magnification")
        _compatible(ref, m)
        same_xy = same_start(ref, m) and (
            m["slide"]["positions"].get("fiducial_0p07mm")
            == ref["slide"]["positions"].get("fiducial_0p07mm"))
        if (m["config"]["grid_n"] != 3
                or m["field"]["grid_extent"] != ref["field"]["grid_extent"]
                or any(m["config"][k] != ref["config"][k]
                       for k in ("primary", "grid_extent", "z_step_um",
                                 "motion_limit_px"))
                or m["config"]["primary"] != "fiducial_0p07mm"
                or not (same_xy or (registered_dot(ref) and registered_dot(m)))):
            raise ValueError("Need matching 3x3 runs at the same 70 um dot")
        warnings = []
        if not same_xy:
            warnings.append("Changed XY registration. Parfocal delta withheld.")
        scale = sx = sy = None
        if entry.get("scale"):
            report = json.loads((base / entry["scale"]).read_text())
            if report.get("serial") and report["serial"] != serial:
                raise ValueError("Scale serial mismatch")
            if not report.get("serial"):
                warnings.append("Scale associated manually")
            if not report.get("warnings"):
                scale = report.get("checked_um_per_pixel")
                if scale is not None:
                    sx, sy = report["ruler_um_per_pixel"]
                    if not all(
                            math.isfinite(v) and v > 0
                            for v in (scale, sx, sy)) or not math.isclose(
                                scale, (sx + sy) / 2):
                        raise ValueError("Invalid ruler scale")
        if scale is None:
            warnings.append("No checked ruler scale")
        sites = site_metrics(g["positions"])
        widths = [w for w, _ in sites.values() if w]
        edges = [v for _, v in sites.values() if v]
        if not sites:
            raise ValueError(f"{serial}: no accepted focus sites")
        if not rows:
            ref_sites, ref_scale = sites, scale
        if g.get("rejected_bursts") or len(sites) < 9:
            warnings.append("Motion or incomplete coverage")
        mid = _midpoint(m, g)
        if mid is None:
            warnings.append("Missing center or return focus")
        if abs(g.get("drift_um") or 0) >= m['config']['z_step_um']:
            warnings.append("Center drift >= one Z step")
        if m['config']['z_range_um'] != ref['config']['z_range_um']:
            warnings.append("Different Z sweep ranges")
        mtf = median(edges) if edges else None
        crop = m["imager"].get("crop") or {}
        w = m["imager"]["width"] - crop.get("left", 0) - crop.get("right", 0)
        h = m["imager"]["height"] - crop.get("top", 0) - crop.get("bottom", 0)
        if w <= 0 or h <= 0:
            raise ValueError("Invalid camera crop")
        center = sites.get("x1y1", (None, None))
        drift = g.get("drift_um")
        dz = g.get("center_dz_um")
        z = m["z0"] + dz / 1000 if dz is not None else None
        row = dict(
            serial=serial,
            dot_run=m["run_id"],
            ruler_x_um_px=sx,
            ruler_y_um_px=sy,
            mean_um_px=scale,
            field_width_um=w * sx if sx else None,
            field_height_um=h * sy if sy else None,
            relative_mag_x=mag * ref_scale /
            scale if mag and ref_scale and scale else None,
            initial_z_mm=z,
            return_z_mm=z +
            drift / 1000 if z is not None and drift is not None else None,
            center_drift_um=drift,
            mid_z_mm=mid,
            provisional_parfocal_um=_delta(
                mid, rows[0]['mid_z_mm'] if rows else mid) if same_xy else None,
            center_fwhm_um=center[0],
            median_fwhm_um=median(widths) if widths else None,
            width_sites=len(widths),
            mtf_sites=len(edges),
            center_mtf50_cy_px=center[1],
            median_mtf50_cy_px=mtf,
            return_mtf50_cy_px=(((g.get("repeat") or {}).get("circular_mtf"))
                                or {}).get("mtf50"),
            median_mtf50_lp_mm=mtf * 1000 / scale if scale and mtf else None,
            dot_range_um=g.get("field_curvature_um"),
            axial_rb_um=g.get("axial_rb_um_mean"),
            max_lateral_rb_px=(g.get("tca") or {}).get("max_rb_px"),
            accepted_sites=len(sites),
            rejected_bursts=g.get("rejected_bursts"),
            max_motion_px=g.get("max_motion_px"),
            reference_na=na,
            **paired(ref_sites, sites, ref_scale, scale, na,
                     m['objective'].get('na') or entry.get('rated_na')
                     or m.get('imported_measurements', {}).get('rated_na'),
                     is_reference=not rows))
        if row["na_width_proxy"] is None:
            warnings.append(
                "Insufficient paired sites or missing reference NA")
        if same_xy and row["provisional_parfocal_um"] is None:
            warnings.append("No paired focus midpoint")
        if entry.get("grid"):
            gm, ga = _load(base / entry["grid"], serial, "stationary")
            _compatible(m, gm)
            s = ga["stationary"]
            if not s or s.get("reason") or ga["target"] != "div_0p01mm":
                raise ValueError(f"{serial}: invalid stationary grid")
            xy = gm["captures"][0]["pos"]
            if not rows:
                ref_xy = xy
            gz = ga.get("stationary_focus_mm")
            delta = None
            if not rows or ('grid_z_mm' in rows[0]
                            and math.hypot(*(xy[k] - ref_xy[k]
                                             for k in 'xy')) < .025):
                delta = _delta(gz, rows[0]["grid_z_mm"] if rows else gz)
            else:
                warnings.append("No nearby reference grid")
            row.update(grid_run=gm["run_id"],
                       grid_z_mm=gz,
                       grid_delta_um=delta,
                       grid_range_um=s["range_um"],
                       grid_rms_um=s["residual_rms_um"],
                       slope_x_um_pitch=s["plane_um_per_pitch"][0],
                       slope_y_um_pitch=s["plane_um_per_pitch"][1],
                       grid_accepted=s["accepted"],
                       grid_planned=s["planned"])
        row["warnings"] = " | ".join(warnings)
        rows.append(row)
    if not rows:
        raise ValueError("Need at least one reference run")
    return rows
