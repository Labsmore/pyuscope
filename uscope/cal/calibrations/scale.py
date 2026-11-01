"""
Imager scale: um per pixel from a known stage move of a fiducial (or stage
features)

Run the Fiducial check first: the dot must be high contrast and centered
enough to stay in frame during the +/- 15% field of view moves
"""

import os

import numpy as np

from uscope.cal.analysis import track
from uscope.cal.base import Calibration, Quality, Result, ScopeKind
from uscope.cal.store import CalEntry


def _mean_without_outliers(vals):
    vals = sorted(vals)
    return float(np.mean(vals[len(vals) // 4:3 * len(vals) // 4]))


class ScaleCal(Calibration):
    name = "scale"
    title = "Imager scale"
    description = (
        "Measure um/pixel by moving a fiducial (or stage features) a known "
        "stage distance. "
        "Global calibrates the 1x scale all objectives are derived from; "
        "selecting an objective calibrates only that objective.")
    scope_kind = ScopeKind.UNIT
    soft_requires = ("fiducial", )
    needs_fiducial = True
    cal_keys = ("optics.um_per_pixel_raw_1x", "optics.objective_um_per_pixel")
    objective_target = True

    def cal_key_scopes(self, current, objective=None):
        if objective:
            return [("optics.objective_um_per_pixel", {
                "objective": objective
            })]
        return [("optics.um_per_pixel_raw_1x", {})]

    def _target_objective(self, ctx):
        """Make the requested objective active. Returns it or None (global)"""
        target = ctx.option(self.name, "objective")
        if not target:
            return None
        if target != ctx.active_objective():
            ctx.select_objective(target)
            ans = ctx.prompt(
                "Swap objective",
                "Install '%s', focus on the fiducial, then continue." %
                target,
                buttons=("Continue", "Cancel"))
            if ans == "Cancel":
                raise RuntimeError("User cancelled")
        return target

    def estimate_seconds(self, ctx, quality=Quality.FULL):
        return 40 if quality == Quality.QUICK else 180

    def preflight(self, ctx):
        from uscope.cal.calibrations.fiducial import fiducial_preflight
        return [
            self._check_obj(ctx.objective_config()),
            fiducial_preflight(ctx, track.ctx_mode(ctx, self.name))
        ]

    @staticmethod
    def _check_obj(obj):
        from uscope.cal.base import Check
        if not obj:
            return Check("Objective selected", False, "Select an objective")
        return Check("Objective selected", True, obj.get("name", ""))

    def collect(self, ctx, ds, quality=Quality.FULL):
        target = self._target_objective(ctx)
        obj = ctx.objective_config()
        moves = 10 if quality == Quality.QUICK else 50
        plus_minus = obj["x_view"] * 0.15
        ds.manifest["params"] = {
            "n_moves": moves,
            "plus_minus_mm": plus_minus,
            "delta_mm": plus_minus * 2,
            # None => global (1x) calibration
            "target_objective": target,
            track.OPTION: track.ctx_mode(ctx, self.name),
        }
        ds.manifest["objective"] = obj
        ds.save_manifest()
        origin = ctx.save_origin()
        # Stage features reference: each side is then a 15% field of view
        # match instead of plus vs minus (30%)
        ctx.image_captured().save(ds.capture_path("origin.tif"))
        ds.manifest["captures"].append({
            "fn": "images/origin.tif",
            "side": "origin",
        })
        for axis in "xy":
            for movei in range(moves):
                ctx.check_running()
                ctx.progress((movei + (0 if axis == "x" else moves)) /
                             (2 * moves), "%s %u/%u" % (axis, movei + 1, moves))
                ctx.move_absolute({axis: origin[axis] + plus_minus})
                if quality != Quality.QUICK:
                    ctx.sleep(0.3)
                ctx.image_captured().save(
                    ds.capture_path("%s_%03u_plus.tif" % (axis, movei)))
                ds.manifest["captures"].append({
                    "fn": "images/%s_%03u_plus.tif" % (axis, movei),
                    "axis": axis,
                    "side": "plus",
                    "move": movei,
                })
                ctx.move_absolute({axis: origin[axis] - plus_minus})
                if quality != Quality.QUICK:
                    ctx.sleep(0.3)
                ctx.image_captured().save(
                    ds.capture_path("%s_%03u_minus.tif" % (axis, movei)))
                ds.manifest["captures"].append({
                    "fn": "images/%s_%03u_minus.tif" % (axis, movei),
                    "axis": axis,
                    "side": "minus",
                    "move": movei,
                })
        ds.save_manifest()

    def analyze(self, ds, log=None):
        log = log or (lambda s: None)
        j = ds.manifest
        obj = j.get("objective") or {}
        um_per_pix_old = obj.get("um_per_pixel")
        delta_um = float(j.get("params", {}).get("delta_mm") or
                         j.get("delta_mm") or 0) * 1000
        if not delta_um:
            return Result(self.name, ok=False, message="Missing delta_mm")

        mode = track.ds_mode(ds)
        origin = ds.captures(side="origin")
        ref_fn = ds.capture_abspath(origin[0]) if origin else None
        axes = {}
        for axis in "xy":
            plus = {
                r["move"]: r
                for r in ds.captures(axis=axis, side="plus")
            }
            minus = {
                r["move"]: r
                for r in ds.captures(axis=axis, side="minus")
            }
            keys = sorted(set(plus) & set(minus))
            poss = track.positions(
                [ds.capture_abspath(plus[k]) for k in keys] +
                [ds.capture_abspath(minus[k]) for k in keys],
                mode,
                ref_fn=ref_fn)
            ums = []
            for pp, pm in zip(poss[:len(keys)], poss[len(keys):]):
                if pp is None or pm is None:
                    continue
                (xp, yp), (xm, ym) = pp, pm
                delta_pix = ((xp - xm)**2 + (yp - ym)**2)**0.5
                if delta_pix <= 0:
                    continue
                ums.append(delta_um / delta_pix)
            if not ums:
                return Result(self.name,
                              ok=False,
                              message="No usable centroids on axis %s" % axis)
            um_new = _mean_without_outliers(ums)
            axes[axis] = {
                "um_per_pix": um_new,
                "n": len(ums),
                "std": float(np.std(ums)),
            }
            log("%s um/pix: %0.4f (n=%u)" % (axis, um_new, len(ums)))

        obj_um = (axes["x"]["um_per_pix"] + axes["y"]["um_per_pix"]) / 2
        mag = obj.get("magnification") or 1
        new_um_1x = obj_um * mag
        # raw = selected resolution (before software scalar)
        soft = 1.0
        try:
            from uscope.microscope import get_virtual_microscope
            from uscope.config import get_mconfig
            m = get_virtual_microscope(mconfig=get_mconfig(
                name=j.get("microscope", {}).get("model"),
                serial=j.get("microscope", {}).get("serial"),
            ))
            soft = m.usc.imager.scalar()
        except Exception:
            pass
        new_um_raw_1x = new_um_1x * soft
        # Stored at native resolution (see USCOptics.cal_entry_um_per_pixel_native())
        # Older datasets don't record it: stored as measured
        imagerj = j.get("imager") or {}
        native_scalar = 1.0
        native_wh = None
        if imagerj.get("native_width") and imagerj.get("width"):
            native_wh = [imagerj["native_width"], imagerj["native_height"]]
            native_scalar = imagerj["width"] / imagerj["native_width"]
        new_um_native_1x = new_um_raw_1x * native_scalar

        values = {
            "um_per_pixel": obj_um,
            "um_per_pixel_raw_1x": new_um_raw_1x,
            "um_per_pixel_native_1x": new_um_native_1x,
            "um_per_pixel_x": axes["x"]["um_per_pix"],
            "um_per_pixel_y": axes["y"]["um_per_pix"],
            "um_per_pixel_old": um_per_pix_old,
        }
        std = (axes["x"]["std"] + axes["y"]["std"]) / 2
        ok = True
        if um_per_pix_old and abs(obj_um - um_per_pix_old) / um_per_pix_old > 0.25:
            ok = False
        target = j.get("params", {}).get("target_objective")
        if target:
            if obj.get("name") != target:
                return Result(self.name,
                              ok=False,
                              message="Measured %s, expected objective %s" %
                              (obj.get("name"), target))
            new_um_native = obj_um * soft * native_scalar
            values["um_per_pixel_native"] = new_um_native
            entry = CalEntry(
                key="optics.objective_um_per_pixel",
                value=float(new_um_native),
                scope={"objective": target},
                unit="um",
                std=float(std * soft * native_scalar),
                n=int(axes["x"]["n"] + axes["y"]["n"]),
                extra={"native_wh": native_wh} if native_wh else None,
            )
            msg = "%s um/pixel %0.4f (native %0.4f)" % (target, obj_um,
                                                         new_um_native)
        else:
            entry = CalEntry(
                key="optics.um_per_pixel_raw_1x",
                value=float(new_um_native_1x),
                unit="um",
                std=float(std),
                n=int(axes["x"]["n"] + axes["y"]["n"]),
                extra={"native_wh": native_wh} if native_wh else None,
            )
            msg = "um/pixel %0.4f (raw 1x %0.4f, native 1x %0.4f)" % (
                obj_um, new_um_raw_1x, new_um_native_1x)
        self._plot(ds, axes, um_per_pix_old)
        return Result(self.name,
                      values=values,
                      ok=ok,
                      message=msg,
                      stats=axes,
                      entries=[entry])

    def _plot(self, ds, axes, old):
        try:
            from matplotlib.figure import Figure
            ax = Figure().subplots()
            fig = ax.figure
            ax.bar(["X", "Y"],
                   [axes["x"]["um_per_pix"], axes["y"]["um_per_pix"]])
            if old:
                ax.axhline(old, color="gray", linestyle="--", label="old")
                ax.legend()
            ax.set_ylabel("um / pixel")
            fn = os.path.join(ds.path, "scale.png")
            fig.savefig(fn)
        except Exception:
            pass
