"""Additional measurements for a locked, roughly stage-aligned MR400 at 20×."""
import math
from statistics import median

import numpy as np

from uscope.objective_eval import sequence

DOT = "fiducial_0p07mm"
DIV = "div_0p01mm"
BIG = "fiducial_0p15mm"


def focus_offsets(positions):
    """Use relative heights only. Absolute Z belongs to the installed lens."""
    heights = [(positions.get(k) or {}).get("z") for k in (DOT, DIV, BIG)]
    if not all(v is not None and math.isfinite(v) for v in heights):
        raise ValueError("Teach focus Z at both dots and the fine division first")
    dot, div, big = heights
    return dict(crosshairs=div-dot, ruler_x=div-dot, ruler_y=div-dot,
                dot150=big-dot, dot70=0.)


def validate(job):
    if job.target != "MR400" or job.autofocus_enabled or job.objective.get(
            "magnification") != 20:
        raise ValueError(
            "Comprehensive test requires MR400, manual focus and 20×")
    for key in (DOT, DIV, BIG):
        pos = job.positions.get(key) or {}
        if not all(
                pos.get(k) is not None and math.isfinite(pos[k])
                for k in "xy"):
            raise ValueError("Teach both dots and the fine division first")
        job.session.motion.check_valid_position({k: pos[k] for k in "xy"})
    dot = job.positions[DOT]
    for key, dist in ((DIV, 30.44), (BIG, 15.98)):
        p = job.positions[key]
        if abs(dot["x"] - p["x"] - dist) > 1 or abs(dot["y"] - p["y"]) > 1:
            raise ValueError(
                "Check MR400 orientation and registration (dots toward +X)")
    if job.config.get("relative_z"):
        focus_offsets(job.positions)
    if job.config['flat_grid']:
        rectangle = job.config.get('flat_rectangle')
        if not rectangle or len(rectangle) != 2 or any(
                not math.isfinite(p[k]) for p in rectangle
                for k in 'xy') or any(rectangle[0][k] >= rectangle[1][k]
                                      for k in 'xy'):
            raise ValueError("Register the flat-field rectangle first")
        for p in flat_points(rectangle):
            job.session.motion.check_valid_position(p)


def flat_points(rectangle):
    lo, hi = rectangle
    return [
        dict(x=float(x), y=float(y)) for y in np.linspace(lo['y'], hi['y'], 5)
        for x in np.linspace(lo['x'], hi['x'], 5)
    ]


def locations(positions, center):
    """Approximate offsets in mm on this MR400 pattern. Refine via 70 µm registration."""
    shift = {k: center[k] - positions[DOT][k] for k in "xy"}
    if any(abs(v) > .15 for v in shift.values()):
        raise ValueError("Unexpected centering correction")

    def offset(key, x, y):
        return dict(x=positions[key]['x'] + shift['x'] + x,
                    y=positions[key]['y'] + shift['y'] + y)

    return dict(crosshairs=offset(DIV, -.02, .012),
                ruler_x=offset(DIV, -.199, .025),
                ruler_y=offset(DIV, -.032, .2),
                dot150=offset(BIG, 0, 0),
                dot70=dict(center))


def _exposures(job):
    e = job._exposure()
    if not e or e <= 1:
        job.log("No adjustable exposure for control frames")
        return
    try:
        for i, factor in enumerate((.6, 1., 1.5)):
            job.check_running()
            try:
                job.imager_set_exposure(max(1, round(e * factor)))
            except ValueError as exc:
                job.log_main("Skipping unsupported exposure: %s" % exc)
                continue
            job.sleep(.4)
            job._frame()
            for j in range(3):
                job.check_running()
                job._capture("control_%d_%d" % (i, j),
                             "control",
                             group=i,
                             index=j)
    finally:
        job.imager_set_exposure(e)
    job.check_running()
    job.sleep(.4)
    job._frame()


def collect(job):
    """Acquire all auxiliary data in the parent run. No calibration writes."""
    cfg = job.config
    sites = locations(job.positions, job.eval_run.manifest['field']['center'])
    offsets = focus_offsets(job.positions) if cfg.get("relative_z") else {}
    focus = {k: job.z0 + offsets.get(k, 0.) for k in sites}
    stacks = {k: sequence.z_list(z, cfg['z_range_um'], cfg['z_step_um'])
              for k, z in focus.items()}
    for key, pos in sites.items():
        for z in (stacks[key][0], stacks[key][-1]):
            job.session.motion.check_valid_position(dict(pos, z=z))
    job.eval_run.manifest["suite_sites"] = sites
    job.eval_run.manifest["suite_focus_mm"] = focus
    job.eval_run.save()
    # Traverse at the highest reference focus, then descend at each site.
    travel = max(focus.values())

    def visit(key):
        job.check_running()
        job.move_absolute({"z": travel})
        job.move_absolute(sites[key])
        job.move_absolute({"z": focus[key]})

    visit("crosshairs")
    job.sleep(cfg.get("tracking_settle_s", 1.5))
    job._stationary()
    # Score a local region on wide sensors to exclude unrelated rulers.
    w, h = job._wh
    upp = job._objective_config().get("um_per_pixel")
    side = min(w, h, round(210 / upp)) if upp else min(w, h)
    roi = ((w - side) // 2, (h - side) // 2, side, side)
    for key in ('ruler_x', 'ruler_y', 'dot150', 'dot70'):
        visit(key)
        zs = stacks[key]
        for i, idx in enumerate(
                np.rint(np.linspace(0,
                                    len(zs) - 1, 7)).astype(int)):
            job.check_running()
            job._progress("MR400 %s %d/7" % (key, i + 1))
            job.move_absolute({"z": zs[idx]})
            job.sleep(cfg.get("tracking_settle_s", 1.5))
            for j in range(3):
                job.check_running()
                job._capture("scale_%s_%d_%d" % (key, i, j),
                             "scale",
                             roi=roi if key.startswith("ruler") else None,
                             score_center=True,
                             target=key,
                             level=i,
                             index=j)
    # Use the sharpest measured dot level rather than a potentially stale Z.
    levels = {}
    for rec in job.eval_run.captures(step="scale", target="dot70"):
        levels.setdefault(rec["pos"]["z"], []).append(rec["focus_score_norm"])
    job.check_running()
    job.move_absolute({"z": max(levels, key=lambda z: median(levels[z]))})
    job._progress("Exposure controls")
    _exposures(job)
    job.check_running()
    job.move_absolute({"z": job.z0})
    if cfg['flat_grid']:
        for i, p in enumerate(flat_points(cfg["flat_rectangle"])):
            job.check_running()
            job._progress("Flat-field sample %d/25" % (i + 1))
            job.move_absolute(p)
            job._capture("flat_%02d" % i, "flat_grid", row=i // 5, col=i % 5)
