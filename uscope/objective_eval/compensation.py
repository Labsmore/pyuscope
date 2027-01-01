"""Image-space registration from full-sensor tracked MR400 dot sweeps."""

from collections import defaultdict

import cv2
import numpy as np

from uscope.objective_eval import diagnostics


def channel_offsets(rgb, dot):
    """R and B minus green at the half-height edge, in image pixels."""
    offsets = {}
    for channel, index in (("red", 0), ("blue", 2)):
        shift = diagnostics.color_shift(rgb[:, :, [index, 1, 1]], dot)
        if not shift:
            raise ValueError("Incomplete dot edge")
        offsets[channel] = [shift["dx_px"], shift["dy_px"]]
    return offsets


def observations(run):
    """One vote per field position. Do not pool rejected bursts or retries."""
    grid = run.manifest["results"]["grid"]
    groups = defaultdict(list)
    for rec in run.captures(step="grid", sweep=True):
        groups["x%dy%d" % tuple(rec["grid"])].append(rec)
    sites = []
    for key, records in sorted(groups.items()):
        peak = grid[key].get("best_dz_um")
        if (peak is None or grid[key].get("clipped") or len(records) < 5
                or any(not r.get("feature_px") for r in records)):
            continue
        best = min(records, key=lambda rec: abs(rec["dz"] * 1000 - peak))
        dz = np.array([r["dz"] * 1000 for r in records])
        xy = np.array([r["feature_px"] for r in records])
        if not dz.min() < peak < dz.max():
            continue
        middle = min(records, key=lambda rec: abs(rec["dz"]))
        image = diagnostics.sweep_image(run, best)
        origin = best.get("crop_origin") or (best.get("roi") or [0, 0])[:2]
        dot = dict(best["dot"])
        dot["x"] -= origin[0]
        dot["y"] -= origin[1]
        offsets = channel_offsets(image, dot)
        slope = np.polyfit(dz, xy, 1)[0]
        sites.append(dict(site=key, xy=best["feature_px"], **offsets,
                          focus_um=peak, drift=slope.tolist(),
                          stage_mm=[middle["pos"][k] for k in "xy"],
                          middle_px=middle["feature_px"],
                          span_um=float(np.ptp(dz))))
    return sites


def fit(run):
    m = run.manifest
    imager = m["imager"]
    wh = [imager["native_width"], imager["native_height"]]
    if (m["status"] != "ok" or not m["config"].get("dot_mode")
            or imager["capture_mode"] != "raw" or imager.get("crop")
            or imager["stored_wh"] != wh or imager["pixel_format"] != "RGB"):
        raise ValueError("Need a completed full-sensor RGB dot grid")
    sites = observations(run)
    if len(sites) < 6:
        raise ValueError("Need at least six supported field positions")
    center = (np.array(wh) - 1) / 2
    xy = np.array([site["xy"] for site in sites]) - center
    design = np.column_stack([xy, np.ones(len(xy))])
    if np.linalg.matrix_rank(design) < 3 or (np.ptp(xy, axis=0) < .35 * np.array(wh)).any():
        raise ValueError("Insufficient field coverage")
    matrices = {}
    for key in ("red", "blue"):
        offsets = np.array([site[key] for site in sites])
        fit = np.linalg.lstsq(design, offsets, rcond=None)[0]
        matrices[key] = fit.T.tolist()
    # Field tilt relative to center focus. Discard absolute focus because
    # it changes between runs and depends on the approach direction.
    tilt = np.linalg.lstsq(design, [s["focus_um"] for s in sites], rcond=None)[0][:2]
    # Predict image movement from stage displacement at a common Z.
    # This includes stage error. Do not use it as an optical scale.
    stage = np.array([site["stage_mm"] for site in sites])
    pixels = np.array([site["middle_px"] for site in sites])
    mapping, _, rank, _ = np.linalg.lstsq(stage - stage.mean(0),
                                          pixels - pixels.mean(0), rcond=None)
    if rank != 2 or not np.isfinite(mapping).all():
        raise ValueError("Insufficient stage coverage")
    # A common translation keeps stack geometry and pixel scale fixed.
    drift = np.median([s["drift"] for s in sites], axis=0)
    return dict(version=1, run=m["run_id"], microscope=m["microscope"],
                focus_um_per_px=tilt.tolist(),
                image_px_per_stage_mm=mapping.T.tolist(),
                objective=run.label(), wh=wh, channels=matrices,
                drift_px_per_um=drift.tolist(), dz_limit_um=min(
                    s["span_um"] for s in sites) / 2, sites=sites)


def image_shift(profile, dx_mm, dy_mm):
    """Local displacement of a fixed feature under signed XY stage travel."""
    travel = np.array([dx_mm, dy_mm])
    extent = np.ptp([site["stage_mm"] for site in profile["sites"]], axis=0)
    if not (abs(travel) <= extent).all():
        raise ValueError("Displacement exceeds measured field")
    return np.asarray(profile["image_px_per_stage_mm"]) @ travel


def focus_offset(profile, x, y):
    """Predicted best stage Z relative to sensor center for a flat subject."""
    xy = np.array([x, y])
    wh = np.array(profile["wh"])
    sites = np.array([s["xy"] for s in profile["sites"]])
    if not ((xy >= sites.min(0)) & (xy <= sites.max(0))).all():
        raise ValueError("Outside focus grid bounds")
    return float((xy - (wh - 1) / 2) @ profile["focus_um_per_px"])


def refine_translation(rgb, reference, prediction, tolerance=6.):
    """Align the green channel of a stationary stack with bounded translation."""
    if rgb.shape != reference.shape or rgb.dtype != reference.dtype:
        raise ValueError("Stack frames must have identical geometry and dtype")
    h, w = rgb.shape[:2]
    scale = min(1., 1200 / max(w, h))
    size = round(w * scale), round(h * scale)
    ratio = np.array(size) / [w, h]

    def green(a):
        plane = cv2.resize(a[:, :, 1], size, interpolation=cv2.INTER_AREA)
        return plane.astype(np.float32)

    warp = np.eye(2, 3, dtype=np.float32)
    warp[:, 2] = prediction * ratio
    try:
        score, warp = cv2.findTransformECC(
            green(reference), green(rgb), warp, cv2.MOTION_TRANSLATION,
            (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 35, 1e-7),
            None, 9)
    except cv2.error as exc:
        raise ValueError("Stack registration did not converge") from exc
    shift = warp[:, 2] / ratio
    if not (score >= .9 and np.linalg.norm(shift - prediction) <= tolerance):
        raise ValueError("Stack registration inconsistent with calibration")
    return shift


def correct(rgb, profile, *, origin=None, dz_um=0., color=True, reference=None):
    """Resample native RGB once. dz_um is signed stage Z minus reference Z.

    Matrices predict observed offset from green at a centered sensor pixel.
    OpenCV's inverse mapping samples the displaced source at that position.
    For a cropped input specify the top-left sensor pixel explicitly.
    """
    if profile["version"] != 1 or rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("Expected version 1 and a three-channel RGB image")
    wh = np.asarray(profile["wh"])
    size = rgb.shape[1], rgb.shape[0]
    if origin is None:
        if tuple(wh) != size:
            raise ValueError("Image size mismatch. Supply native crop origin")
        origin = (0, 0)
    origin = np.asarray(origin)
    if (origin.shape != (2,) or not np.isfinite(origin).all() or
            (origin < 0).any() or (origin + size > wh).any()):
        raise ValueError("Invalid sensor crop")
    if not abs(dz_um) <= profile["dz_limit_um"]:
        raise ValueError("Z offset outside measured range")
    drift = dz_um * np.asarray(profile["drift_px_per_um"])
    if reference is not None:
        drift = refine_translation(rgb, reference, drift)
    out = []
    for plane, key in zip(cv2.split(rgb), ("red", "green", "blue")):
        if (key == "green" or not color) and not drift.any():
            out.append(plane)
            continue
        warp = np.eye(2, 3)
        warp[:, 2] = drift
        if color and key != "green":
            model = np.asarray(profile["channels"][key])
            warp += model
            warp[:, 2] += model[:, :2] @ (origin - (wh - 1) / 2 + drift)
        if not np.isfinite(warp).all():
            raise ValueError("Invalid registration coefficients")
        out.append(cv2.warpAffine(plane, warp, size,
                                  flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
                                  borderMode=cv2.BORDER_REPLICATE))
    return cv2.merge(out)


def processed_registration(profile, imager):
    """Adapt just the RGB and stack transforms to a planner's crop and resize.

    The input is a full-sensor profile. Pixels are centered at integer
    coordinates in both grids. Only uniform scaling after cropping is valid.
    """
    wh = np.array(profile["wh"])
    if profile["version"] != 1 or tuple(wh) != tuple(imager["raw_wh_hint"]):
        raise ValueError("Registration requires the calibrated sensor mode")
    crop = imager["crop_tblr_hint"]
    start = np.array([crop["left"], crop["top"]])
    end = np.array([crop["right"], crop["bottom"]])
    scale = imager["scalar_hint"]
    size = np.array(imager["final_wh_hint"])
    if (not 0 < scale <= 1 or (start < 0).any() or (end < 0).any()
            or (size <= 0).any()
            or not np.array_equal((wh - start - end) * scale, size)):
        raise ValueError("Inconsistent crop or resize geometry")
    channels = {}
    for key, coefficients in profile["channels"].items():
        matrix = np.array(coefficients, dtype=float)
        # Linear terms are dimensionless. Offset at the new field center
        # includes the native displacement from an asymmetric crop.
        matrix[:, 2] += matrix[:, :2] @ ((start - end) / 2)
        matrix[:, 2] *= scale
        channels[key] = matrix.tolist()
    return dict(version=1, wh=size.tolist(), channels=channels,
                dz_limit_um=profile["dz_limit_um"],
                drift_px_per_um=(scale * np.array(profile["drift_px_per_um"])).tolist())
