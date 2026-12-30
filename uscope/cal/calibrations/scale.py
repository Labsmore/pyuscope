"""
Imager scale: um per pixel from a known stage move of a fiducial (or stage
features)

Run the Fiducial check first: the dot must be high contrast and centered
enough to stay in frame during the +/- 15% field of view moves
"""

import os

import cv2
import numpy as np

from uscope.cal import sites as cal_sites
from uscope.cal import target as cal_target
from uscope.cal.analysis import fiducial as fid
from uscope.cal.analysis import track
from uscope.cal.base import (ROW_BREAK, Calibration, Quality, Result,
                             ScopeKind)
from uscope.cal.store import CalEntry
from uscope.util import readj


def calibrated_resolution(microscope):
    """
    Scale calibration in use for the active objective
    Returns None if there is none, else {"wh": (w, h) or None if unknown,
    "measured_at": iso str, "objective": True if per-objective}
    """
    store = getattr(microscope, "cal_store", None)
    if store is None:
        return None
    entry = None
    name = microscope.objective_state.name()
    if name:
        entry = store.get("optics.objective_um_per_pixel",
                          {"objective": name})
        if entry is not None and not entry.scope.get("objective"):
            entry = None
    objective = entry is not None
    if entry is None:
        entry = store.get("optics.um_per_pixel_raw_1x")
    if entry is None:
        return None
    wh = entry.extra.get("wh")
    if not wh and entry.source and store.dir:
        # Older entries: the dataset they came from
        fn = os.path.join(store.dir, entry.source, "manifest.json")
        try:
            imagerj = readj(fn).get("imager") or {}
            wh = [imagerj["width"], imagerj["height"]]
        except Exception:
            wh = None
    return {
        "wh": tuple(wh) if wh else None,
        "measured_at": entry.measured_at,
        "objective": objective,
    }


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
    multi_site = True
    sites_default = True
    cal_keys = ("optics.um_per_pixel_raw_1x", "optics.objective_um_per_pixel")
    objective_target = True
    select_objective = True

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

    # Each side moves this fraction of the field of view from the origin
    MOVE_FOV = 0.15
    # Known fiducial site: dot diameter measured on this many captures
    DIAMETER_IMAGES = 10

    @staticmethod
    def _n_moves(quality):
        return 10 if quality == Quality.QUICK else 50

    @staticmethod
    def _scalars(microscope):
        """Settings that convert measured um/pixel to the stored 1x value"""
        ret = {}
        try:
            imager = microscope.usc.imager
            ret["imager_scalar"] = imager.scalar()
            ret["hardware_resolution_scalar"] = (
                imager.hardware_resolution_scalar())
            ret["global_scalar"] = (microscope.objective_state.global_scalar
                                    or 1.0)
        except Exception:
            pass
        return ret

    def input_rows(self, microscope, options, quality):
        state = microscope.objective_state
        imager = microscope.usc.imager
        target = options.get("objective")
        name = target or state.name()
        obj = state.full_config().get(name) or {}
        raw_w, raw_h = imager.raw_wh()
        native_w, native_h = imager.native_wh()
        final_w, final_h = imager.final_wh()
        x_view = obj.get("x_view")
        rows = [
            ("Objective", name or "none",
             "Measured with this objective" +
             (" (installed when the run starts)" if target else "")),
            ("Magnification", "%gx" % obj.get("magnification", 0),
             "Objective magnification: the measured um/pixel is multiplied "
             "by it to get the 1x value"),
            ("Global magnification scalar", "%g" % (state.global_scalar or 1.0),
             "File => Advanced options => Optics. Ex: barlow lens"),
            ("Camera resolution", "%u x %u" % (raw_w, raw_h),
             "Native %u x %u (hardware resolution scalar %0.4g)" %
             (native_w, native_h, imager.hardware_resolution_scalar())),
            ("Image scalar", "%g" % imager.scalar(),
             "Software scaling after crop: final image %u x %u" %
             (final_w, final_h)),
            ("Current um/pixel", "%0.4f" % obj["um_per_pixel"]
             if obj.get("um_per_pixel") else "?",
             "This objective at the final image size, before calibrating"),
            ("Current 1x um/pixel (native)",
             "%0.4f" % microscope.usc.optics.um_per_pixel_native_1x(),
             "Global scale all objectives are derived from"),
        ]
        if x_view:
            rows += [
                ("Field of view", "%0.3f mm" % x_view,
                 "Image width with the current scale"),
                ("Move", "± %0.4f mm" % (x_view * self.MOVE_FOV),
                 "Each side of the origin, %u%% of the field of view" %
                 (self.MOVE_FOV * 100)),
            ]
        rows.append(("Moves per axis", "%u" % self._n_moves(quality),
                     "+ / - move pairs per axis (Quality)"))
        rows += self._steps_rows(microscope)
        return rows

    @staticmethod
    def _steps_rows(microscope):
        """
        Final steps/mm = controller steps/mm (GRBL $100 / $101) x software
        gearbox (microscope.j5 motion.scalars)
        """
        try:
            gearbox = microscope.usc.get_motion_scalars(microscope) or {}
        except Exception:
            gearbox = {}
        epsilon = None
        if microscope.motion is not None:
            try:
                epsilon = microscope.motion.epsilon()
            except Exception:
                pass
        rows = []
        for i, axis in enumerate("xy"):
            g = gearbox.get(axis, 1.0)
            tip = ("Controller steps/mm (GRBL $10%u) x software gearbox "
                   "(motion.scalars %s in microscope.j5) = final steps per "
                   "GUI mm" % (i, axis))
            if not epsilon or not epsilon.get(axis):
                rows.append(("%s steps/mm" % axis.upper(),
                             "? × %g (no motion)" % g, tip))
                continue
            final = 1.0 / epsilon[axis]
            machine = final / abs(g) if g else 0.0
            rows.append(("%s steps/mm" % axis.upper(),
                         "%g × %g = %g" % (machine, g, final),
                         tip + ". %0.4g um/step" % (1000.0 / final)))
        return rows

    def estimate_seconds(self, ctx, quality=Quality.QUICK):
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

    def collect(self, ctx, ds, quality=Quality.QUICK):
        target = self._target_objective(ctx)
        obj = ctx.objective_config()
        moves = self._n_moves(quality)
        plus_minus = obj["x_view"] * self.MOVE_FOV
        matched = ctx.option(self.name, "matched_approach", False)
        if matched:
            eps = ctx.motion_epsilon()
            if eps.get("x") and eps["x"] == eps.get("y"):
                steps = round(plus_minus / eps["x"])
                if steps:
                    plus_minus = steps * eps["x"]
        ds.manifest["params"] = {
            "n_moves": moves,
            "plus_minus_mm": plus_minus,
            "delta_mm": plus_minus * 2,
            # None => global (1x) calibration
            "target_objective": target,
            track.OPTION: track.ctx_mode(ctx, self.name),
        }
        if matched:
            ds.manifest["params"]["run_in_mm"] = .1
        ds.manifest["params"].update(self._scalars(ctx.microscope))
        ds.manifest["objective"] = obj
        ds.save_manifest()

        def collect_site(origin, match, progress):
            prefix = "%s_" % match["site"] if match else ""
            if not match and track.ctx_mode(ctx, self.name) == track.FIDUCIAL:
                site = self._fiducial_site(ctx, origin, obj)
                if site is not None:
                    ctx.log("At %s %s: measuring its diameter too" %
                            (site["target"], site["label"]))
                    ds.manifest["params"]["fiducial_site"] = site
                    ds.save_manifest()

            def capture(basename, **tags):
                ctx.image_captured().save(
                    ds.capture_path(prefix + basename))
                ds.manifest["captures"].append(
                    dict(match, fn="images/%s%s" % (prefix, basename),
                         **tags))

            # Stage features reference: each side is then a 15% field of
            # view match instead of plus vs minus (30%)
            ctx.wait_xy_sleep()
            capture("origin.tif", side="origin")
            for axis in "xy":
                if matched:
                    ctx.backlash_disable()
                try:
                    for movei in range(moves):
                        ctx.check_running()
                        progress((movei + (0 if axis == "x" else moves)) /
                                 (2 * moves), "%s %u/%u" % (axis, movei + 1, moves))
                        # Approach both endpoints in the same direction.
                        # Alternate directions to expose direction bias.
                        first = -1 if matched and movei % 2 == 0 else 1
                        if matched:
                            run_in = plus_minus + ds.manifest["params"]["run_in_mm"]
                            ctx.move_absolute({axis: origin[axis] + first * run_in})
                        for sign in (first, -first):
                            side = "plus" if sign == 1 else "minus"
                            ctx.move_absolute(
                                {axis: origin[axis] + sign * plus_minus})
                            ctx.wait_xy_sleep()
                            if quality != Quality.QUICK:
                                ctx.sleep(0.3)
                            capture("%s_%03u_%s.tif" % (axis, movei, side),
                                    axis=axis, side=side, move=movei,
                                    direction=-first if matched else sign)
                finally:
                    if matched:
                        ctx.backlash_enable()
                if matched:
                    ctx.move_absolute({axis: origin[axis]})
            ds.save_manifest()

        cal_sites.each(ctx, ds, self, collect_site)

    @staticmethod
    def _fiducial_site(ctx, pos, obj):
        """Known calibration target dot in view, None if not at one"""
        store = getattr(ctx.microscope, "cal_store", None)
        if store is None:
            return None
        # The dot is in view: its saved position is within the field of view
        return cal_target.fiducial_site(store, pos,
                                        (obj.get("x_view") or 0) / 2)

    def _measure_diameter(self, ds, site, match, um_per_pixel, log):
        """
        Dot diameter versus the target's nominal. Report only
        Equivalent circle diameter of the dot thresholded half way between
        its level and the background, median over up to DIAMETER_IMAGES
        Returns None if no usable dot
        """
        recs = ds.captures(**match)
        step = max(1, len(recs) // self.DIAMETER_IMAGES)
        diameters = []
        for rec in recs[::step][:self.DIAMETER_IMAGES]:
            im = cv2.imread(ds.capture_abspath(rec), cv2.IMREAD_GRAYSCALE)
            if im is None:
                continue
            m = fid.analyze_image(im)
            if m.get("dot_level") is None:
                continue
            threshold = int(round((m["dot_level"] + m["bg_level"]) / 2))
            m = fid.analyze_image(im, threshold=threshold)
            if m.get("diameter_px") is None or any(
                    i.name == "in_frame" for i in m["issues"]):
                continue
            diameters.append(m["diameter_px"])
        if not diameters:
            log("%s diameter: no usable dot" % site["label"])
            return None
        px = float(np.median(diameters))
        mm = px * um_per_pixel / 1000
        expected = site["diameter_mm"]
        error = (mm - expected) / expected * 100
        log("%s %s diameter: %0.1f px = %0.4f mm, expected %0.4f mm "
            "(%+0.2f%%, n=%u). Not applied" %
            (site["target"], site["label"], px, mm, expected, error,
             len(diameters)))
        return {
            "target": site["target"],
            "label": site["label"],
            "px": px,
            "px_std": float(np.std(diameters)),
            "mm": mm,
            "expected_mm": expected,
            "error_pct": error,
            "n": len(diameters),
        }

    @staticmethod
    def _site_ums(ds, match, mode, delta_um):
        """{axis: [um/pixel of each + / - move pair]} of one site"""
        origin = ds.captures(side="origin", **match)
        ref_fn = ds.capture_abspath(origin[0]) if origin else None
        ret = {}
        for axis in "xy":
            plus = {
                r["move"]: r
                for r in ds.captures(axis=axis, side="plus", **match)
            }
            minus = {
                r["move"]: r
                for r in ds.captures(axis=axis, side="minus", **match)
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
            ret[axis] = ums
        return ret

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
        # Multiple sites: their measurements are pooled
        sites = cal_sites.ds_sites(ds)
        ums = {axis: [] for axis in "xy"}
        site_scales = []
        for site, match in sites:
            site_ums = self._site_ums(ds, match, mode, delta_um)
            for axis in "xy":
                ums[axis] += site_ums[axis]
            if site is not None:
                scale = {
                    axis: _mean_without_outliers(site_ums[axis])
                    if site_ums[axis] else None
                    for axis in "xy"
                }
                log("%s %s um/pix: X %s, Y %s" %
                    (site["target"], site["label"], *[
                        "?" if scale[a] is None else "%0.4f" % scale[a]
                        for a in "xy"
                    ]))
                site_scales.append(dict(site, um_per_pix=scale))
        axes = {}
        for axis in "xy":
            if not ums[axis]:
                return Result(self.name,
                              ok=False,
                              message="No usable centroids on axis %s" % axis)
            um_new = _mean_without_outliers(ums[axis])
            axes[axis] = {
                "um_per_pix": um_new,
                "n": len(ums[axis]),
                "std": float(np.std(ums[axis])),
            }
            log("%s um/pix: %0.4f (n=%u)" % (axis, um_new, len(ums[axis])))

        obj_um = (axes["x"]["um_per_pix"] + axes["y"]["um_per_pix"]) / 2
        params = j.get("params") or {}
        mag = obj.get("magnification") or 1
        # Objective um/pixel is divided by it (see Objectives.scale_mag())
        global_scalar = params.get("global_scalar") or 1.0
        new_um_1x = obj_um * mag * global_scalar
        # raw = selected resolution (before software scalar)
        soft = params.get("imager_scalar")
        if soft is None:
            soft = self._dataset_imager_scalar(j)
        new_um_raw_1x = new_um_1x * soft
        # Stored at native resolution (see USCOptics.cal_entry_um_per_pixel_native())
        # Older datasets don't record it: stored as measured
        imagerj = j.get("imager") or {}
        native_scalar = 1.0
        extra = {}
        if imagerj.get("native_width") and imagerj.get("width"):
            extra["native_wh"] = [
                imagerj["native_width"], imagerj["native_height"]
            ]
            # Camera resolution measured at (see calibrated_resolution())
            extra["wh"] = [imagerj["width"], imagerj["height"]]
            native_scalar = imagerj["width"] / imagerj["native_width"]
        new_um_native_1x = new_um_raw_1x * native_scalar
        target = params.get("target_objective")
        self._log_derivation(log, axes, obj, obj_um, um_per_pix_old,
                             global_scalar, soft, native_scalar, imagerj,
                             target)

        values = {
            "um_per_pixel": obj_um,
            "um_per_pixel_raw_1x": new_um_raw_1x,
            "um_per_pixel_native_1x": new_um_native_1x,
            "um_per_pixel_x": axes["x"]["um_per_pix"],
            "um_per_pixel_y": axes["y"]["um_per_pix"],
            "um_per_pixel_old": um_per_pix_old,
        }
        if site_scales:
            values["sites"] = site_scales
        if mode == track.FIDUCIAL:
            dots = [(s, m) for s, m in sites if s is not None]
            if not dots and params.get("fiducial_site"):
                dots = [(params["fiducial_site"], {})]
            diameters = [
                self._measure_diameter(ds, s, m, obj_um, log) for s, m in dots
            ]
            diameters = [d for d in diameters if d is not None]
            if diameters:
                values["fiducial_diameters"] = diameters
        std = (axes["x"]["std"] + axes["y"]["std"]) / 2
        ok = True
        if um_per_pix_old and abs(obj_um - um_per_pix_old) / um_per_pix_old > 0.25:
            ok = False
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
                extra=extra or None,
            )
            msg = "%s um/pixel %0.4f (native %0.4f)" % (target, obj_um,
                                                         new_um_native)
        else:
            entry = CalEntry(
                key="optics.um_per_pixel_raw_1x",
                value=float(new_um_native_1x),
                unit="um",
                std=float(std * new_um_native_1x / obj_um),
                n=int(axes["x"]["n"] + axes["y"]["n"]),
                extra=extra or None,
            )
            msg = "um/pixel %0.4f (raw 1x %0.4f, native 1x %0.4f)" % (
                obj_um, new_um_raw_1x, new_um_native_1x)
        if site_scales:
            msg += " (%u sites combined)" % len(site_scales)
        for d in values.get("fiducial_diameters") or ():
            msg += ". %s diameter %+0.2f%% vs nominal (cross-check only)" % (
                d["label"], d["error_pct"])
        self._plot(ds, axes, um_per_pix_old)
        return Result(self.name,
                      values=values,
                      ok=ok,
                      message=msg,
                      stats=axes,
                      entries=[entry])

    @staticmethod
    def _dataset_imager_scalar(j):
        """Datasets from before params.imager_scalar: microscope config"""
        try:
            from uscope.microscope import get_mconfig, get_virtual_microscope
            m = get_virtual_microscope(mconfig=get_mconfig(
                name=j.get("microscope", {}).get("model"),
                serial=j.get("microscope", {}).get("serial"),
            ))
            return m.usc.imager.scalar()
        except Exception:
            return 1.0

    @staticmethod
    def _log_derivation(log, axes, obj, obj_um, old, global_scalar, soft,
                        native_scalar, imagerj, target):
        """Table of each step from measured um/pixel to the stored value"""
        mag = obj.get("magnification") or 1
        wh = "%sx%s" % (imagerj.get("width", "?"), imagerj.get("height", "?"))
        native = "%sx%s" % (imagerj.get("native_width", "?"),
                            imagerj.get("native_height", "?"))
        rows = []
        for axis in "xy":
            a = axes[axis]
            rows.append(("%s measured" % axis.upper(), a["um_per_pix"],
                         "um/pix final image, std %0.4f, n=%u" %
                         (a["std"], a["n"])))
        rows.append(("Mean", obj_um, "um/pix final image = (X + Y) / 2"))
        if target:
            v = obj_um * soft
            rows.append(("× image scalar %g" % soft, v,
                         "um/pix %s at camera resolution %s" % (target, wh)))
            v *= native_scalar
            rows.append(("× hw resolution scalar %0.4g" % native_scalar, v,
                         "um/pix %s at native %s => stored "
                         "(Objective scale)" % (target, native)))
            old_stored = old * soft * native_scalar if old else None
        else:
            v = obj_um * mag
            rows.append(("× magnification %g" % mag, v, "um/pix 1x"))
            v *= global_scalar
            rows.append(("× global scalar %g" % global_scalar, v,
                         "um/pix 1x with the global scalar taken out"))
            v *= soft
            rows.append(("× image scalar %g" % soft, v,
                         "um/pix 1x at camera resolution %s (raw 1x)" % wh))
            v *= native_scalar
            rows.append(("× hw resolution scalar %0.4g" % native_scalar, v,
                         "um/pix 1x at native %s => stored (Scale at 1x)" %
                         native))
            old_stored = (old * mag * global_scalar * soft * native_scalar
                          if old else None)
        log("Scale derivation (%s):" % (obj.get("name") or "objective"))
        log("  %-30s %10s  %s" % ("Step", "Value", "Meaning"))
        for label, value, meaning in rows:
            log("  %-30s %10.4f  %s" % (label, value, meaning))
        if old:
            log("  %-30s %10.4f  um/pix final image before calibrating" %
                ("Current", old))
            log("  %-30s %10.4f  same chain applied to the current value" %
                ("Current stored equivalent", old_stored))
            log("  %-30s %+9.2f%%" % ("Change", (obj_um - old) / old * 100))

    def result_tables(self, values, stats, params):
        if not stats.get("x") or not stats.get("y"):
            return []

        def cells(key, fmt):
            return [fmt % stats[axis][key] for axis in "xy"]

        mean = values.get("um_per_pixel")
        rows = [
            ("um/pixel", cells("um_per_pix", "%0.4f") +
             ["" if mean is None else "%0.4f" % mean],
             "Measured at the selected camera resolution. The mean is what "
             "gets applied"),
            ("Std dev", cells("std", "%0.4f") + [""],
             "Standard deviation of the individual measurements"),
            ("Points used", cells("n", "%u") + [""],
             "Move pairs where the target was found"),
        ]
        x, y = (stats[axis]["um_per_pix"] for axis in "xy")
        footer = [("X / Y: %0.4f" % (x / y),
                   "Ratio of the X and Y scale: 1.0 => square pixels and no "
                   "axis scale error")] if y else []
        results = ("Measured scale", ["X", "Y", "Mean"], rows, footer)

        settings = []
        if params.get("n_moves") is not None:
            settings.append(("Moves per axis", ["%u" % params["n_moves"]],
                             "+ / - move pairs per axis"))
        if params.get("delta_mm") is not None:
            settings.append(("Move (mm)", ["%0.4f" % params["delta_mm"]],
                             "Distance between the + and - positions "
                             "(30% of the field of view)"))
        settings.append(("Target", [
            track.LABELS.get(params.get(track.OPTION) or track.FIDUCIAL, "?")
        ], "What was tracked to measure the move"))
        settings.append(("Applies to",
                         [params.get("target_objective") or "Global"],
                         "Global 1x scale or one objective"))
        if params.get("sites"):
            settings.append(("Sites", [
                ", ".join(s["label"] for s in params["sites"])
            ], "Measured at each calibration target fiducial, combined"))
        ret = [results]
        sites = values.get("sites")
        if sites:

            def scale(s, axis):
                v = s["um_per_pix"].get(axis)
                return "?" if v is None else "%0.4f" % v

            ret.append(("Sites (um/pixel)", ["X", "Y"],
                        [(s["label"], [scale(s, a) for a in "xy"],
                          "Scale measured at this site alone")
                         for s in sites]))
        ret.append(("Settings", ["Value"], settings))
        diameters = values.get("fiducial_diameters")
        if diameters:
            um = values["um_per_pixel"]
            ret.append(("Fiducial diameter", [d["label"] for d in diameters], [
                ("Measured (px)", ["%0.1f" % d["px"] for d in diameters],
                 "Median equivalent circle diameter, thresholded half way "
                 "between the dot and background levels. Std dev %s px, "
                 "n=%s" % (", ".join("%0.2f" % d["px_std"]
                                     for d in diameters), ", ".join(
                                         "%u" % d["n"] for d in diameters))),
                ("Pixel (um)", ["%0.4f" % um for _d in diameters],
                 "Measured scale (mean of X and Y) the pixel diameter is "
                 "converted with"),
                ("Measured (mm)", ["%0.4f" % d["mm"] for d in diameters],
                 "Measured (px) × Pixel (um) / 1000"),
                ("Expected (mm)",
                 ["%0.4f" % d["expected_mm"] for d in diameters],
                 "Nominal dot diameter"),
                ("Error", ["%+0.2f%%" % d["error_pct"] for d in diameters],
                 "(Measured - Expected) / Expected. Nothing is changed "
                 "based on it"),
            ]))
        stacked = []
        for table in ret:
            if stacked:
                stacked.append(ROW_BREAK)
            stacked.append(table)
        return stacked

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
