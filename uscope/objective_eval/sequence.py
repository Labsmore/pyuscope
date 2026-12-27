"""
Capture plan: which stage / Z positions the job visits for a config
Pure functions so the plan can be checked without hardware
"""

import copy

# Steps in run order. "setup" (go to the target, autofocus) always runs
STEPS = ("center", "targets", "grid", "clear")
STEP_TITLES = {
    "center": "Center frames (MTF, lateral color, repeatability)",
    "targets": "Other slide features (ruler, fiducials)",
    "grid": "Field grid with Z sweeps (flatness, curvature, color)",
    "clear": "Clear glass (brightness, vignetting)",
}

# Field position (of the half field) the stage direction probe moves by
PROBE_FIELD = 0.4

# Wavelength the depth of field estimate uses (mm)
DOF_LAMBDA_MM = 0.55e-3

DEFAULT_CONFIG = {
    "steps": list(STEPS),
    "dot_mode": False,
    "unprocessed": True,
    "relative_z": False,
    "stationary": False,
    "comprehensive": False,
    "flat_grid": False,
    "motion_limit_px": 5.0,
    "tracking_settle_s": 1.5,
    "retry_sweeps": False,
    "stability_timeout_s": 30,
    # Slide feature the grid / center / clear steps are built around
    "primary": "div_0p01mm",
    "center_n": 3,
    # Grid is grid_n x grid_n field positions covering grid_extent of the
    # half field in each axis (0.8: the feature sits at 80% of the way
    # from the center to the edge / corner)
    "grid_n": 3,
    "grid_extent": 0.8,
    # Z sweep z0 +- z_range_um in z_step_um steps at every grid position
    "z_range_um": 60.0,
    "z_step_um": 6.0,
    # Fraction of the frame kept around the feature for sweep frames
    # (1.0: full frames)
    "sweep_crop": 0.4,
    "clear_n": 3,
    # Clear glass: primary target plus this XY offset (mm) unless a clear
    # position is given to the job
    "clear_offset_mm": [0.0, 3.0],
}


def default_config():
    return copy.deepcopy(DEFAULT_CONFIG)


def normalize_config(config):
    """Defaults filled in, types coerced. Raises ValueError"""
    ret = default_config()
    ret.update(config or {})
    steps = [s for s in ret["steps"] if s in STEPS]
    ret["steps"] = [s for s in STEPS if s in steps]
    ret["center_n"] = max(1, int(ret["center_n"]))
    ret["clear_n"] = max(1, int(ret["clear_n"]))
    ret["grid_n"] = max(1, int(ret["grid_n"]))
    ret["grid_extent"] = float(ret["grid_extent"])
    if not 0.0 < ret["grid_extent"] <= 1.0:
        raise ValueError("grid_extent must be in (0, 1]")
    ret["z_range_um"] = float(ret["z_range_um"])
    ret["z_step_um"] = float(ret["z_step_um"])
    if ret["z_range_um"] < 0 or ret["z_step_um"] <= 0:
        raise ValueError("Bad Z sweep range / step")
    ret["sweep_crop"] = float(ret["sweep_crop"])
    if not 0.05 <= ret["sweep_crop"] <= 1.0:
        raise ValueError("sweep_crop must be in [0.05, 1]")
    dx, dy = ret["clear_offset_mm"]
    ret["clear_offset_mm"] = [float(dx), float(dy)]
    ret["tracking_settle_s"] = float(ret["tracking_settle_s"])
    if not 0 <= ret["tracking_settle_s"] <= 60:
        raise ValueError("Additional settling time must be between 0 and 60 seconds")
    ret["motion_limit_px"] = float(ret["motion_limit_px"])
    ret["stability_timeout_s"] = int(ret["stability_timeout_s"])
    if not 0 <= ret["stability_timeout_s"] <= 300:
        raise ValueError("Stability timeout must be between 0 and 300 seconds")
    ret["stationary_attempts"] = int(
        ret.get("stationary_attempts", 4 if ret["comprehensive"] else 2))
    if not 1 <= ret["stationary_attempts"] <= 5:
        raise ValueError("Use 1 to 5 stationary attempts per level")
    if ret["flat_grid"] and not ret["comprehensive"]:
        raise ValueError("Flat grid requires the comprehensive test")
    if ret["comprehensive"]:
        if (not ret["dot_mode"] or ret["primary"] != "fiducial_0p07mm"
                or ret.get("autofocus") or ret["grid_n"] != 3
                or ret["steps"] != ["center", "grid"]):
            raise ValueError(
                "Use the comprehensive 3×3 dot preset with manual focus")
        if not 5 <= ret["z_range_um"] / ret["z_step_um"] <= 50:
            raise ValueError("Use 5 to 50 Z steps per side for the suite")
    if ret["stationary"]:
        if steps or ret["dot_mode"] or ret.get("autofocus"):
            raise ValueError(
                "Stationary grid requires manual focus and no other steps")
        if not 0 < ret["motion_limit_px"] <= 100:
            raise ValueError("Invalid motion limit")
        if not 2 <= ret["z_range_um"] / ret["z_step_um"] <= 50:
            raise ValueError("Use 2 to 50 Z steps on each side")
    if ret["dot_mode"]:
        if not ret["primary"].startswith("fiducial_"):
            raise ValueError("Select a circular fiducial for dot tracking")
        if not 0 < ret["motion_limit_px"] <= 100:
            raise ValueError("Invalid motion limit")
        if "grid" in steps:
            if ret["grid_n"] % 2 == 0:
                raise ValueError("Dot tracking needs an odd grid")
            if ret["z_range_um"] < 2 * ret["z_step_um"]:
                raise ValueError("Use at least two Z steps on each side")
    return ret


def depth_of_field_um(na, wavelength_mm=DOF_LAMBDA_MM):
    """Axial resolution lambda / NA^2 (um), None without an NA"""
    if not na:
        return None
    return wavelength_mm / (float(na)**2) * 1000


def default_z_sweep(na):
    """
    (range_um, step_um) covering about +-2 depths of field in 5 steps per
    depth of field; the generic default without an NA
    """
    dof = depth_of_field_um(na)
    if dof is None:
        return DEFAULT_CONFIG["z_range_um"], DEFAULT_CONFIG["z_step_um"]
    step = max(0.5, round(dof / 5, 1))
    rng = max(step * 4, round(dof * 2, 0))
    return float(rng), float(step)


def grid_positions(n, extent):
    """
    [(ix, iy, fx, fy)] row major, field position fx / fy in [-1, 1]
    (-1: left / top edge, +1: right / bottom edge) scaled by extent
    n = 1 is the center only
    """
    ret = []
    for iy in range(n):
        for ix in range(n):
            if n == 1:
                fx = fy = 0.0
            else:
                fx = extent * (2.0 * ix / (n - 1) - 1.0)
                fy = extent * (2.0 * iy / (n - 1) - 1.0)
            ret.append((ix, iy, fx, fy))
    return ret


def stage_offset_mm(fx, fy, x_view, y_view):
    """Stage XY offset putting the feature at field position (fx, fy)"""
    return fx * x_view / 2.0, fy * y_view / 2.0


def z_list(z0, range_um, step_um):
    """Ascending Z (mm) z0 - range .. z0 + range, z0 included"""
    if range_um <= 0:
        return [z0]
    n = int(round(range_um / step_um))
    return [z0 + i * step_um / 1000.0 for i in range(-n, n + 1)]


def expected_feature_px(fx, fy, w, h, sign_x=1, sign_y=1):
    """
    Pixel where the feature lands for a stage offset of field position
    (fx, fy). sign_x / sign_y: image direction of a positive stage move
    """
    return w / 2.0 * (1 + sign_x * fx), h / 2.0 * (1 + sign_y * fy)


def crop_rect(px, py, w, h, fraction):
    """
    (x, y, cw, ch) of a fraction sized crop centered on (px, py), kept
    inside the w x h frame. fraction 1 is the whole frame
    """
    if fraction >= 1.0:
        return 0, 0, int(w), int(h)
    cw = max(1, int(round(w * fraction)))
    ch = max(1, int(round(h * fraction)))
    x = int(round(px - cw / 2.0))
    y = int(round(py - ch / 2.0))
    x = min(max(x, 0), int(w) - cw)
    y = min(max(y, 0), int(h) - ch)
    return x, y, cw, ch


def plan_counts(config):
    """Frames per step for progress estimates: {step: n}"""
    config = normalize_config(config)
    steps = config["steps"]
    if config["stationary"]:
        return {
            "stationary":
            1 + 3 * len(z_list(0., config["z_range_um"], config["z_step_um"]))
        }
    ret = {}
    if "center" in steps:
        ret["center"] = config["center_n"]
    if "grid" in steps:
        n = len(visits(config))
        nz = len(z_list(0.0, config["z_range_um"], config["z_step_um"]))
        ret["grid"] = n * (1 + nz) * (3 if config["dot_mode"] else 1)
    if config["comprehensive"]:
        ret["crosshairs"] = 1 + 3 * nz
        ret["scale"] = 4 * 3 * 7
        ret["exposures"] = 9
        if config["flat_grid"]:
            ret["flat_grid"] = 25
    if "clear" in steps:
        ret["clear"] = config["clear_n"]
    return ret


def stationary_preset(na, minimum_um=0):
    """Use the visible MR400 lattice. Do not visit taught positions."""
    rng, step = default_z_sweep(na)
    step = max(step, minimum_um)
    return normalize_config(
        dict(steps=[],
             stationary=True,
             autofocus=False,
             sweep_crop=1.,
             z_step_um=step,
             z_range_um=max(rng, 8 * step)))


def dot_preset(na, minimum_um=0):
    """Locked slide, manual focus, no excursions to other slide features."""
    rng, step = default_z_sweep(na)
    step = max(step, minimum_um)
    return normalize_config(
        dict(primary="fiducial_0p07mm",
             dot_mode=True,
             retry_sweeps=True,
             autofocus=False,
             steps=["center", "grid"],
             grid_extent=.55,
             sweep_crop=.5,
             z_step_um=step,
             z_range_um=max(rng, 8 * step)))


def visits(config):
    """Visit the center first and last in dot mode. Keep normal grid IDs."""
    grid = grid_positions(config["grid_n"], config["grid_extent"])
    if config["dot_mode"]:
        mid = grid.pop(len(grid) // 2)
        return [mid] + grid + [mid]
    return grid


def comprehensive_preset(na, minimum_um=0):
    """20× MR400 field, crosshairs, scale and exposure controls."""
    cfg = dot_preset(na, minimum_um)
    cfg.update(comprehensive=True,
               stationary_attempts=4,
               z_range_um=max(15., cfg["z_range_um"]))
    return normalize_config(cfg)
