"""
Z squareness: lateral drift of the target as Z moves away from best focus

A Z axis that isn't parallel to the optical axis moves the view sideways as
it focuses. After autofocus one Z sweep around focus tracks the target
(fiducial dot or stage features); the drift per Z travel is the lean

Pixels become stage X / Y um with the existing calibration: the objective
um/pixel (Imager scale) and the planner / minimap image orientation (image +X
is stage +X, image Y per the motion origin). Optionally (Measure scale) two
small XY moves at focus measure how the stage moves the image instead, and
are compared against that calibration

The sweep steps in the Z backlash compensation direction (no compensation
moves). Frames where the target can't be found (too far out of focus) are
skipped

Off-axis illumination also moves a defocused image and can't be told apart
from a leaning Z axis. A non-telecentric objective adds drift proportional
to the target's distance from the image center: center it (Fiducial check)
"""

import math
import os

import numpy as np

from uscope.cal.analysis import fiducial as fid
from uscope.cal.analysis import track
from uscope.cal.analysis.fitting import linear_fit
from uscope.cal.base import CalOption, Calibration, Check, Quality, Result, ScopeKind, note_option
from uscope.cal.calibrations.fiducial import fiducial_preflight

# Sweep +/- this fraction of the field of view width around focus: about as
# far as a 1/6 - 1/3 width dot stays trackable
RANGE_FOV_FRAC = 0.2
# Never move Z further than this from focus (objective / sample clearance)
RANGE_MAX_MM = 0.2
# Measure scale: XY moves, fraction of the field of view width
PROBE_FOV_FRAC = 0.05
# Measured vs calibrated: warn above these
SCALE_WARN_PCT = 2.0
ROTATION_WARN_DEG = 1.0
# Total lean (degrees) for a pass / a good result
ANGLE_FAIL_DEG = 1.0
ANGLE_GOOD_DEG = 0.25
# Grades by total lean, degrees
GRADES = ((0.1, "excellent"), (ANGLE_GOOD_DEG, "good"), (0.5, "fair"),
          (ANGLE_FAIL_DEG, "poor"))


def grade(angle_deg):
    for limit, name in GRADES:
        if angle_deg <= limit:
            return name
    return "bad"


def sweep_range_mm(obj):
    """+/- Z from focus to sweep for an objective config"""
    return min(RANGE_MAX_MM,
               RANGE_FOV_FRAC * ((obj or {}).get("x_view") or 1.0))


class ZSquareCal(Calibration):
    name = "z_square"
    title = "Z squareness"
    description = (
        "How far the target drifts sideways as Z moves away from best focus: "
        "the lean of the Z axis versus the optical axis, as stage X / Y. "
        "Measurement only, nothing to apply.")
    scope_kind = ScopeKind.UNIT
    soft_requires = ("fiducial", )
    needs_z = True
    needs_fiducial = True
    result_plot = "z_square.png"
    options = (
        CalOption(
            "autofocus", "Focus", True,
            "Autofocus first: the sweep is centered on best focus. Off: "
            "centered on the current Z"),
        CalOption(
            "measure_scale", "Measure scale", False,
            "Two small XY moves at focus measure um/pixel and the image "
            "orientation (rotation / mirror) instead of trusting the Imager "
            "scale calibration and the planner orientation. Reports the "
            "difference"),
        note_option(),
    )

    def estimate_seconds(self, ctx, quality=Quality.QUICK):
        return 20 if quality == Quality.QUICK else 45

    def preflight(self, ctx):
        obj = ctx.objective_config()
        return [
            Check("Has Z", ctx.has_z(), "Microscope needs a Z axis"),
            Check("Objective selected", bool(obj),
                  obj.get("name") if obj else "Select an objective"),
            fiducial_preflight(ctx, track.ctx_mode(ctx, self.name)),
        ]

    def collect(self, ctx, ds, quality=Quality.QUICK):
        n_steps, settle = (11, 0.1) if quality == Quality.QUICK else (21, 0.3)
        obj = ctx.objective_config() or {}
        half = sweep_range_mm(obj)
        half = min(half, ctx.option(self.name, "max_range_mm", RANGE_MAX_MM))
        # Steps go the way compensated moves finish: no compensation moves
        z_dir = ctx.approach()["z"] or +1
        ds.manifest["params"] = {
            "n_steps": n_steps,
            "range_mm": half,
            "sweep_dir": z_dir,
            "stage_origin": ctx.stage_origin(),
            "options": self.option_values(ctx),
            "note": self.option(ctx, "note") or "",
            track.OPTION: track.ctx_mode(ctx, self.name),
        }
        ds.manifest["objective"] = obj
        ds.save_manifest()

        ctx.backlash_enable()
        if self.option(ctx, "autofocus"):
            ctx.progress(0.05, "Autofocus")
            ctx.autofocus(block=True)
        z0 = ctx.pos()["z"]
        ds.manifest["params"]["z0"] = z0
        if self.option(ctx, "measure_scale"):
            ctx.progress(0.1, "Measure scale")
            self._probe_scale(ctx, ds, obj, settle)
        for i, dz in enumerate(
                np.linspace(-z_dir * half, z_dir * half, n_steps)):
            ctx.check_running()
            ctx.move_absolute({"z": float(z0 + dz)})
            self._capture(ctx, ds, "z_%03u.tif" % i, settle, dz=float(dz))
            ctx.progress(0.15 + 0.85 * (i + 1) / n_steps,
                         "Z %+0.1f um" % (dz * 1000))
        ctx.move_absolute({"z": z0})
        ds.save_manifest()

    @staticmethod
    def _capture(ctx, ds, basename, settle, **tags):
        ctx.wait_imaging_ok()
        ctx.sleep(settle)
        # The frame in flight may predate the move
        ctx.image()
        ctx.image_captured().save(ds.capture_path(basename))
        ds.manifest["captures"].append(dict(tags, fn="images/%s" % basename))

    def _probe_scale(self, ctx, ds, obj, settle):
        """
        Frames at focus: here, then moved in X, then also in Y. Moves go the
        backlash compensated way (no compensation moves), uncompensated axes
        take up first
        """
        step = PROBE_FOV_FRAC * (obj.get("x_view") or 1.0)
        approach = ctx.approach()
        dirs = {a: approach[a] or +1 for a in "xy"}
        pos = ctx.pos()
        xy0 = {a: pos[a] for a in "xy"}
        ds.manifest["params"]["probe_mm"] = step
        takeup = {a: xy0[a] - dirs[a] * step for a in "xy" if not approach[a]}
        if takeup:
            ctx.move_absolute(takeup)
            ctx.move_absolute(xy0)
        ctx.wait_xy_sleep()
        self._capture(ctx, ds, "probe_ref.tif", settle, kind="probe_ref")
        cur = dict(xy0)
        for axis in "xy":
            ctx.check_running()
            cur[axis] += dirs[axis] * step
            ctx.move_absolute(dict(cur))
            ctx.wait_xy_sleep()
            self._capture(ctx,
                          ds,
                          "probe_%s.tif" % axis,
                          settle,
                          kind="probe",
                          axis=axis,
                          move_mm=dirs[axis] * step)
        ctx.move_absolute(xy0)
        ctx.wait_xy_sleep()
        ds.save_manifest()

    @staticmethod
    def calibrated_jacobian(um_per_pix, origin):
        """
        Target image pixels per mm the view moves in stage X / Y, from the
        calibration. Planner / minimap layout: image +X is stage +X, image up
        is stage +Y for a "ll" origin (down for "ul"). The target moves
        opposite to the view
        """
        return (1000.0 / um_per_pix) * np.diag(
            [-1.0, 1.0 if origin == "ll" else -1.0])

    @staticmethod
    def _measured_jacobian(ds, pos_of):
        """Same from the Measure scale moves, None if not run / lost"""
        ref = ds.captures(kind="probe_ref")
        probes = {r["axis"]: r for r in ds.captures(kind="probe")}
        if not ref or set(probes) != {"x", "y"}:
            return None
        p_ref = pos_of.get(ref[0]["fn"])
        p_x = pos_of.get(probes["x"]["fn"])
        p_y = pos_of.get(probes["y"]["fn"])
        if p_ref is None or p_x is None or p_y is None:
            return None
        # The Y move starts where the X move left the stage
        jac = np.column_stack(
            ((np.array(p_x) - p_ref) / probes["x"]["move_mm"],
             (np.array(p_y) - p_x) / probes["y"]["move_mm"]))
        if abs(np.linalg.det(jac)) <= 0:
            return None
        return jac

    @staticmethod
    def scale_check(jac, jac_cal):
        """Measured vs calibrated mapping: scale error, rotation, mirror"""
        r = jac @ np.linalg.inv(jac_cal)
        um_per_pix = 1000.0 / np.sqrt(abs(np.linalg.det(jac)))
        um_per_pix_cal = 1000.0 / np.sqrt(abs(np.linalg.det(jac_cal)))
        return {
            "um_per_pixel":
            float(um_per_pix),
            "scale_error_pct":
            float(100.0 * (um_per_pix / um_per_pix_cal - 1.0)),
            "rotation_deg":
            float(np.degrees(np.arctan2(r[1, 0] - r[0, 1],
                                        r[0, 0] + r[1, 1]))),
            "mirrored":
            bool(np.linalg.det(r) < 0),
        }

    def analyze(self, ds, log=None):
        log = log or (lambda s: None)
        obj = ds.manifest.get("objective") or {}
        params = ds.manifest.get("params") or {}
        um_per_pix = obj.get("um_per_pixel")
        origin = params.get("stage_origin") or "ll"
        recs = ds.captures()
        sweep = [r for r in recs if "dz" in r]
        if not sweep:
            return Result(self.name, ok=False, message="No captures")
        # Features track vs one frame at focus
        refs = ds.captures(
            kind="probe_ref") or [min(sweep, key=lambda r: abs(r["dz"]))]
        ref = refs[0]
        mode = track.ds_mode(ds)
        poss = track.positions([ds.capture_abspath(r) for r in recs],
                               mode,
                               ref_fn=ds.capture_abspath(ref))
        pos_of = {r["fn"]: p for r, p in zip(recs, poss)}

        jac_cal = (self.calibrated_jacobian(um_per_pix, origin)
                   if um_per_pix else None)
        jac = self._measured_jacobian(ds, pos_of)
        check = None
        if jac is not None:
            if jac_cal is not None:
                check = self.scale_check(jac, jac_cal)
                log("Measured %0.4f um/pix (%+0.1f%% vs calibration), "
                    "rotation %+0.2f deg%s vs planner orientation" %
                    (check["um_per_pixel"], check["scale_error_pct"],
                     check["rotation_deg"],
                     ", mirrored" if check["mirrored"] else ""))
                if (abs(check["scale_error_pct"]) > SCALE_WARN_PCT
                        or abs(check["rotation_deg"]) > ROTATION_WARN_DEG
                        or check["mirrored"]):
                    log("WARNING: measured scale / orientation differs from "
                        "the calibration: the result uses the measurement")
            else:
                log("Measured %0.4f um/pix (no calibration to compare)" %
                    (1000.0 / np.sqrt(abs(np.linalg.det(jac)))))
        else:
            if ds.captures(kind="probe"):
                log("WARNING: Measure scale: target lost, using the "
                    "calibration")
            if jac_cal is None:
                return Result(self.name,
                              ok=False,
                              message="Objective has no um/pixel: run Imager "
                              "scale")
            log("Scale %0.4f um/pix, stage origin %s" % (um_per_pix, origin))
        use = jac if jac is not None else jac_cal

        # (dz um, view x um, view y um)
        points = [
            (r["dz"] * 1000.0, ) +
            tuple(np.linalg.solve(use, np.array(pos_of[r["fn"]])) * 1000.0)
            for r in sweep if pos_of.get(r["fn"]) is not None
        ]
        recs = sweep
        if len(points) < 4:
            return Result(self.name,
                          ok=False,
                          message="Target found in only %u of %u images: "
                          "improve contrast / use a larger target" %
                          (len(points), len(recs)))
        dz = np.array([p[0] for p in points])

        stats = {"n": len(points), "n_captured": len(recs)}
        values = {}
        for i, axis in ((1, "x"), (2, "y")):
            s = np.array([p[i] for p in points])
            # Drift per Z travel: um / um
            k, b = linear_fit(dz, s)
            resid = s - (k * dz + b)
            stats[axis] = {
                "slope": float(k),
                "intercept_um": float(b),
                "resid_rms_um": float(np.sqrt(np.mean(resid**2))),
            }
            values["%s_deg" % axis] = float(np.degrees(np.arctan(k)))
            values["%s_um_per_100um" % axis] = float(k * 100.0)
        k_total = math.hypot(stats["x"]["slope"], stats["y"]["slope"])
        angle = float(np.degrees(np.arctan(k_total)))
        values.update({
            "angle_deg":
            angle,
            "um_per_100um":
            float(k_total * 100.0),
            "grade":
            grade(angle),
            "z_range_um":
            float(np.ptp(dz)),
            "um_per_pixel":
            float(1000.0 / np.sqrt(abs(np.linalg.det(use)))),
            "scale_source":
            "measured" if jac is not None else "calibration",
        })
        if um_per_pix:
            values["um_per_pixel_cal"] = float(um_per_pix)
        if check is not None:
            values.update({
                "scale_error_pct": check["scale_error_pct"],
                "rotation_deg": check["rotation_deg"],
                "mirrored": check["mirrored"],
            })
        if mode == track.FIDUCIAL:
            m = fid.analyze_image(track.load_gray(ds.capture_abspath(ref)))
            if m.get("center_offset_frac") is not None:
                values["center_offset_frac"] = float(m["center_offset_frac"])
                if m["center_offset_frac"] > fid.CENTER_TOL:
                    log("WARNING: dot %0.1f%% of the width from center: a "
                        "non-telecentric objective adds drift. Center it "
                        "(Fiducial check)" % (m["center_offset_frac"] * 100))

        message = ("Z lean %0.2f deg (%s), X %+0.2f / Y %+0.2f deg: %0.1f "
                   "um drift per 100 um Z" %
                   (angle, values["grade"], values["x_deg"], values["y_deg"],
                    values["um_per_100um"]))
        log(message)
        self._plot(ds, points, stats, values)
        return Result(self.name,
                      values=values,
                      ok=angle < ANGLE_FAIL_DEG,
                      message=message,
                      stats=stats,
                      entries=[])

    def result_tables(self, values, stats, params):
        if not params:
            return []
        tables = []
        if stats.get("x") and stats.get("y"):

            def cell(fmt, v):
                return "" if v is None else fmt % v

            rows = [
                ("Lean (deg)", [
                    cell("%+0.3f", values.get("x_deg")),
                    cell("%+0.3f", values.get("y_deg")),
                    cell("%0.3f", values.get("angle_deg"))
                ], "Angle between the Z axis and the optical axis. Sign: "
                 "+ => moving +Z shifts the view as if the stage moved +X / "
                 "+Y"),
                ("Drift per 100 um Z (um)", [
                    cell("%+0.2f", values.get("x_um_per_100um")),
                    cell("%+0.2f", values.get("y_um_per_100um")),
                    cell("%0.2f", values.get("um_per_100um"))
                ], "Sideways target motion per 100 um of focus travel"),
                ("Grade", ["", "", values.get("grade", "")],
                 "excellent <= 0.1, good <= %0.2f, fair <= 0.5, poor <= "
                 "%0.1f deg (pass), else bad" %
                 (ANGLE_GOOD_DEG, ANGLE_FAIL_DEG)),
                ("Fit residual rms (um)", [
                    cell("%0.2f", stats[axis].get("resid_rms_um"))
                    for axis in "xy"
                ] + [""], "Scatter around a straight line: noise, Z wobble "
                 "or curvature"),
                ("Points used", [
                    "%s / %s" %
                    (stats.get("n", "?"), stats.get("n_captured", "?")), "", ""
                ], "Images where the target was found / captured"),
            ]
            tables.append(("Results", ["X", "Y", "Total"], rows))

        if values.get("scale_source") == "measured":
            rows = [("Measured (um/pix)", ["%0.4f" % values["um_per_pixel"]],
                     "From the Measure scale XY moves: used for the result")]
            if values.get("um_per_pixel_cal") is not None:
                rows.append(("Calibrated (um/pix)",
                             ["%0.4f" % values["um_per_pixel_cal"]
                              ], "Objective scale (Imager scale calibration)"))
            if values.get("scale_error_pct") is not None:
                rows += [
                    ("Scale error", ["%+0.2f%%" % values["scale_error_pct"]],
                     "Measured vs calibrated um/pixel. Over %0.0f%%: rerun "
                     "Imager scale" % SCALE_WARN_PCT),
                    ("Rotation (deg)", ["%+0.2f" % values["rotation_deg"]],
                     "Camera rotation vs the planner orientation (image +X "
                     "is stage +X)"),
                    ("Mirrored", ["yes" if values["mirrored"] else "no"],
                     "Image flipped vs the planner orientation: check the "
                     "camera flip setting / motion origin"),
                ]
            tables.append(("Scale check", ["Value"], rows))

        settings = []
        if params.get("range_mm") is not None:
            settings.append(
                ("Z range (um)", ["+/- %0.1f" % (params["range_mm"] * 1000)],
                 "%0.0f%% of the field of view width, at most "
                 "%0.0f um" % (RANGE_FOV_FRAC * 100, RANGE_MAX_MM * 1000)))
        if params.get("n_steps") is not None:
            settings.append(("Steps", ["%u" % params["n_steps"]],
                             "Z positions in the sweep"))
        if params.get("sweep_dir") is not None:
            settings.append(
                ("Sweep direction",
                 ["%sZ" % ("+" if params["sweep_dir"] > 0 else "-")
                  ], "Z backlash compensation direction (+Z if none)"))
        settings.append(("Target", [
            track.LABELS.get(params.get(track.OPTION) or track.FIDUCIAL, "?")
        ], "What was tracked"))
        if values.get("um_per_pixel") is not None:
            settings.append(
                ("Scale (um/pix)", ["%0.4f" % values["um_per_pixel"]
                                    ], "Measured (Measure scale)"
                 if values.get("scale_source") == "measured" else
                 "The objective scale (Imager scale calibration)"))
        if params.get("stage_origin"):
            settings.append(
                ("Stage origin", [params["stage_origin"]],
                 "Image orientation, as the planner / minimap: image +X is "
                 "stage +X, image up is stage +Y (ll) or -Y (ul)"))
        if values.get("center_offset_frac") is not None:
            settings.append(
                ("Dot off center",
                 ["%0.1f%%" % (values["center_offset_frac"] * 100)],
                 "Fraction of the image width. A non-telecentric objective "
                 "adds drift proportional to it: center the dot (Fiducial "
                 "check) if over %0.0f%%" % (fid.CENTER_TOL * 100)))
        if params.get("note"):
            settings.append(("Note", [params["note"]],
                             "Entered by the user before the run"))
        tables.append(("Settings", ["Value"], settings))
        return tables

    def _plot(self, ds, points, stats, values):
        try:
            from matplotlib.figure import Figure
            fig = Figure(figsize=(10, 4))
            axs = fig.subplots(1, 2, sharey=True)
            dz = np.array([p[0] for p in points])
            line = np.array([dz.min(), dz.max()])
            for ax, i, axis in zip(axs, (1, 2), "xy"):
                st = stats[axis]
                ax.plot(dz, [p[i] - st["intercept_um"] for p in points], "o")
                ax.plot(line,
                        st["slope"] * line,
                        label="fit %+0.3f deg" % values["%s_deg" % axis])
                ax.set_xlabel("Z from focus (um)")
                ax.set_title("%s drift" % axis.upper())
                ax.grid(True)
                ax.legend()
            axs[0].set_ylabel("Drift (um)")
            fig.suptitle("Z lean %0.3f deg (%s)" %
                         (values["angle_deg"], values["grade"]))
            fig.tight_layout()
            fig.savefig(os.path.join(ds.path, self.result_plot), dpi=90)
        except Exception:
            pass
