"""
Z squareness: lateral drift of the target as Z moves away from best focus

A Z axis that isn't parallel to the optical axis moves the view sideways as
it focuses. After autofocus one Z sweep around focus tracks the target
(fiducial dot or stage features); the drift per Z travel is the lean

Pixels become stage X / Y um with the existing calibration: the objective
um/pixel (Imager scale) and the planner / minimap image orientation (image +X
is stage +X, image Y per the motion origin)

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
from uscope.cal.base import CalOption, Calibration, Check, Quality, Result, ScopeKind
from uscope.cal.calibrations.fiducial import fiducial_preflight

# Sweep +/- this fraction of the field of view width around focus: about as
# far as a 1/6 - 1/3 width dot stays trackable
RANGE_FOV_FRAC = 0.2
# Never move Z further than this from focus (objective / sample clearance)
RANGE_MAX_MM = 0.2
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
    options = (CalOption(
        "autofocus", "Focus", True,
        "Autofocus first: the sweep is centered on best focus. Off: "
        "centered on the current Z"), )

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
        # Steps go the way compensated moves finish: no compensation moves
        z_dir = ctx.approach()["z"] or +1
        ds.manifest["params"] = {
            "n_steps": n_steps,
            "range_mm": half,
            "sweep_dir": z_dir,
            "stage_origin": ctx.stage_origin(),
            "options": self.option_values(ctx),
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
        for i, dz in enumerate(
                np.linspace(-z_dir * half, z_dir * half, n_steps)):
            ctx.check_running()
            ctx.move_absolute({"z": float(z0 + dz)})
            ctx.wait_imaging_ok()
            ctx.sleep(settle)
            # The frame in flight may predate the move
            ctx.image()
            basename = "z_%03u.tif" % i
            ctx.image_captured().save(ds.capture_path(basename))
            ds.manifest["captures"].append({
                "fn": "images/%s" % basename,
                "dz": float(dz)
            })
            ctx.progress(0.1 + 0.9 * (i + 1) / n_steps,
                         "Z %+0.1f um" % (dz * 1000))
        ctx.move_absolute({"z": z0})
        ds.save_manifest()

    @staticmethod
    def _view_um(p, um_per_pix, origin):
        """
        Target image position (pixels) => how far the view moved, as stage
        X / Y um. Planner / minimap layout: image +X is stage +X, image up is
        stage +Y for a "ll" origin (down for "ul"). The target moves opposite
        to the view
        """
        sx = -p[0] * um_per_pix
        sy = p[1] * um_per_pix
        if origin == "ul":
            sy = -sy
        return sx, sy

    def analyze(self, ds, log=None):
        log = log or (lambda s: None)
        obj = ds.manifest.get("objective") or {}
        params = ds.manifest.get("params") or {}
        um_per_pix = obj.get("um_per_pixel")
        if not um_per_pix:
            return Result(self.name,
                          ok=False,
                          message="Objective has no um/pixel: run Imager "
                          "scale")
        origin = params.get("stage_origin") or "ll"
        recs = ds.captures()
        if not recs:
            return Result(self.name, ok=False, message="No captures")
        # Features track vs the frame nearest focus
        ref = min(recs, key=lambda r: abs(r["dz"]))
        mode = track.ds_mode(ds)
        poss = track.positions([ds.capture_abspath(r) for r in recs],
                               mode,
                               ref_fn=ds.capture_abspath(ref))
        log("Scale %0.4f um/pix, stage origin %s" % (um_per_pix, origin))

        # (dz um, view x um, view y um)
        points = [(r["dz"] * 1000.0, ) + self._view_um(p, um_per_pix, origin)
                  for r, p in zip(recs, poss) if p is not None]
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
            "angle_deg": angle,
            "um_per_100um": float(k_total * 100.0),
            "grade": grade(angle),
            "z_range_um": float(np.ptp(dz)),
            "um_per_pixel": float(um_per_pix),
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
                ("Scale (um/pix)", ["%0.4f" % values["um_per_pixel"]],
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
