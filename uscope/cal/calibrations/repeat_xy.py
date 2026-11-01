"""
XY return-to-origin repeatability

Run the Fiducial check first: centroid jitter from a poor dot shows up as
(false) stage non-repeatability
"""

import os
import random

import numpy as np

from uscope.cal import sites as cal_sites
from uscope.cal.analysis import track
from uscope.cal.calibrations.fiducial import fiducial_preflight
from uscope.cal.analysis.fitting import distance
from uscope.cal.base import Calibration, Check, Quality, Result, ScopeKind
from uscope.cal.dataset import Dataset


class RepeatXYCal(Calibration):
    name = "repeat_xy"
    title = "XY repeatability"
    description = ("How tightly the stage returns to a fiducial (or stage "
                   "features) after random moves.")
    scope_kind = ScopeKind.UNIT
    requires = ("scale", )
    soft_requires = ("fiducial", )
    needs_fiducial = True
    multi_site = True
    sites_default = True

    def estimate_seconds(self, ctx, quality=Quality.QUICK):
        return 60 if quality == Quality.QUICK else 400

    def preflight(self, ctx):
        obj = ctx.objective_config()
        return [
            Check("Objective selected", bool(obj),
                  obj.get("name") if obj else "Select an objective"),
            fiducial_preflight(ctx, track.ctx_mode(ctx, self.name)),
        ]

    def collect(self, ctx, ds, quality=Quality.QUICK):
        n = 10 if quality == Quality.QUICK else 100
        backlash = 0.1
        max_rand = 1.0
        obj = ctx.objective_config()
        ds.manifest["params"] = {
            "n_moves": n,
            "backlash": backlash,
            "max_random_offset": max_rand,
            track.OPTION: track.ctx_mode(ctx, self.name),
        }
        ds.manifest["objective"] = obj
        ds.save_manifest()

        def collect_site(origin, match, progress):
            prefix = "%s_" % match["site"] if match else ""
            for axis in "xy":
                for movei in range(n):
                    ctx.check_running()
                    this_move = backlash + max_rand * random.uniform(0.0, 1.0)
                    ctx.move_relative({axis: +this_move})
                    ctx.move_absolute({axis: origin[axis]})
                    ctx.wait_xy_sleep()
                    if quality != Quality.QUICK:
                        ctx.sleep(0.2)
                    basename = "%s%s_%03u.tif" % (prefix, axis, movei)
                    ctx.image_captured().save(ds.capture_path(basename))
                    ds.manifest["captures"].append(
                        dict(match,
                             fn="images/%s" % basename,
                             axis=axis,
                             move=this_move,
                             stepi=movei))
                progress(0.5 if axis == "x" else 1.0, "%s done" % axis)
            ds.save_manifest()

        cal_sites.each(ctx, ds, self, collect_site)

    @staticmethod
    def _session_scale(ds, obj):
        """
        um/pixel measured by Imager scale in the same session (not applied
        until the user applies it) or None
        """
        path = os.path.join(os.path.dirname(ds.path), "scale")
        if not os.path.exists(os.path.join(path, "manifest.json")):
            return None
        try:
            scale = Dataset.load(path)
            processed = scale.read_processed() or {}
        except Exception:
            return None
        sobj = scale.manifest.get("objective") or {}
        if not processed.get("ok") or sobj.get("name") != obj.get("name"):
            return None
        if (scale.manifest.get("imager") or {}).get("width") != (
                ds.manifest.get("imager") or {}).get("width"):
            return None
        return (processed.get("values") or {}).get("um_per_pixel")

    def analyze(self, ds, log=None):
        log = log or (lambda s: None)
        obj = ds.manifest.get("objective") or {}
        um_per_pix = self._session_scale(ds, obj)
        scale_source = "Imager scale (this run)"
        if um_per_pix is None:
            um_per_pix = obj.get("um_per_pixel") or 1.0
            scale_source = "objective config"
        log("Scale %0.4f um/pix from %s" % (um_per_pix, scale_source))
        mode = track.ds_mode(ds)
        # Each site on its own, then the worst site per axis
        per_site = []
        for site, match in cal_sites.ds_sites(ds):
            if site is not None:
                log("%s %s:" % (site["target"], site["label"]))
            pj = self._analyze_site(ds, match, mode, um_per_pix, log)
            if isinstance(pj, Result):
                return pj
            per_site.append((site, pj))
        pj = {}
        for axis in "xy":
            site, worst = max(per_site, key=lambda s: s[1][axis]["ds"]["std"])
            pj[axis] = dict(worst[axis])
            if site is not None:
                pj[axis]["site"] = site["label"]
        if per_site[0][0] is not None:
            pj["sites"] = [{
                "label": site["label"],
                "x_std_um": s["x"]["ds"]["std"],
                "y_std_um": s["y"]["ds"]["std"],
                "x_max_um": s["x"]["ds"]["max"],
                "y_max_um": s["y"]["ds"]["max"],
            } for site, s in per_site]

        values = {
            "x_std_um": pj["x"]["ds"]["std"],
            "y_std_um": pj["y"]["ds"]["std"],
            "x_max_um": pj["x"]["ds"]["max"],
            "y_max_um": pj["y"]["ds"]["max"],
            "um_per_pixel": um_per_pix,
            "um_per_pixel_source": scale_source,
        }
        ok = values["x_std_um"] < 20 and values["y_std_um"] < 20
        message = "X σ=%0.2f um, Y σ=%0.2f um" % (values["x_std_um"],
                                                  values["y_std_um"])
        if "sites" in pj:
            message += " (worst of %u sites)" % len(pj["sites"])
        return Result(self.name,
                      values=values,
                      ok=ok,
                      message=message,
                      stats=pj,
                      entries=[])

    def _analyze_site(self, ds, match, mode, um_per_pix, log):
        """{axis: stats} of one site's captures, Result on error"""
        suffix = "_%s" % match["site"] if match else ""
        pj = {}
        for axis in "xy":
            recs = ds.captures(axis=axis, **match)
            xs, ys = [], []
            for pos in track.positions([ds.capture_abspath(r) for r in recs],
                                       mode):
                if pos is None:
                    continue
                x, y = pos
                xs.append(x * um_per_pix)
                ys.append(y * um_per_pix)
            if len(xs) < 3:
                return Result(self.name,
                              ok=False,
                              message="Not enough points on %s" % axis)
            ox, oy = float(np.mean(xs)), float(np.mean(ys))
            dxs = [x - ox for x in xs]
            dys = [y - oy for y in ys]
            ds_um = [distance((ox, oy), (x, y)) for x, y in zip(xs, ys)]
            pj[axis] = {
                "n": len(xs),
                "n_captured": len(recs),
                "dxs": {
                    "median": float(np.median(dxs)),
                    "std": float(np.std(dxs)),
                    "max": float(np.max(np.abs(dxs))),
                },
                "dys": {
                    "median": float(np.median(dys)),
                    "std": float(np.std(dys)),
                    "max": float(np.max(np.abs(dys))),
                },
                "ds": {
                    "median": float(np.median(ds_um)),
                    "std": float(np.std(ds_um)),
                    "max": float(np.max(ds_um)),
                    "values": ds_um,
                },
            }
            log("%s XY std %0.3f um max %0.3f um" %
                (axis, pj[axis]["ds"]["std"], pj[axis]["ds"]["max"]))
            self._plot(ds, axis, ds_um, suffix)
        return pj

    def result_tables(self, values, stats, params):
        if not params:
            return []

        def um(axis, what, stat):
            v = (stats.get(axis) or {}).get(what, {}).get(stat)
            return "" if v is None else "%0.3f" % v

        rows = []
        for what, name, tip in (
            ("ds", "Return error", "Distance from the mean return point"),
            ("dxs", "X error", "X offset from the mean return point"),
            ("dys", "Y error", "Y offset from the mean return point"),
        ):
            for stat, stat_name in (("std", "σ"), ("max", "max"),
                                    ("median", "median")):
                # Distance median is always > 0: not useful
                if what == "ds" and stat == "median":
                    continue
                rows.append(("%s %s" % (name, stat_name),
                             [um(axis, what, stat) for axis in "xy"], tip))
        rows.append(("Points used", [
            "%s / %s" % ((stats.get(axis) or {}).get("n", "?"),
                         (stats.get(axis) or {}).get("n_captured", "?"))
            for axis in "xy"
        ], "Images where the target was found / captured"))
        sites = stats.get("sites")
        if sites:
            rows.append(("Worst site", [(stats.get(axis) or {}).get(
                "site", "") for axis in "xy"], "Site with the largest σ: "
                         "the values above are from it"))
        results = ("Results (um)", ["X moves", "Y moves"], rows)
        tables = [results]
        if sites:
            tables.append(("Sites (um)", ["X σ", "Y σ", "X max", "Y max"], [
                (s["label"], [
                    "%0.3f" % s[k]
                    for k in ("x_std_um", "y_std_um", "x_max_um", "y_max_um")
                ], "Return error at this calibration target fiducial")
                for s in sites
            ]))

        settings = []
        if params.get("n_moves") is not None:
            settings.append(("Moves per axis", ["%u" % params["n_moves"]],
                             "Random moves away from and back to the "
                             "origin, per axis"))
        if params.get("backlash") is not None:
            settings.append(
                ("Minimum move (mm)", ["%0.3f" % params["backlash"]],
                 "Each move is at least this far (takes up backlash) so "
                 "the return always approaches from the same side"))
        if params.get("max_random_offset") is not None:
            settings.append(
                ("Random extra (mm)", ["0 - %0.3f" %
                                       params["max_random_offset"]],
                 "Uniform random distance added to the minimum move"))
        settings.append(("Target", [
            track.LABELS.get(params.get(track.OPTION) or track.FIDUCIAL, "?")
        ], "What was tracked to measure the return position"))
        if values.get("um_per_pixel") is not None:
            settings.append(
                ("Scale (um/pix)", ["%0.4f" % values["um_per_pixel"]],
                 "Converts pixels to um, from %s" %
                 values.get("um_per_pixel_source", "objective config")))
        if params.get("sites"):
            settings.append(("Sites", [
                ", ".join(s["label"] for s in params["sites"])
            ], "Measured at each calibration target fiducial"))
        settings = ("Settings", ["Value"], settings)
        return tables + [settings] if stats else [settings]

    def _plot(self, ds, axis, values, suffix=""):
        try:
            from matplotlib.figure import Figure
            ax = Figure().subplots()
            fig = ax.figure
            ax.plot(values)
            ax.set_ylabel("Offset (um)")
            ax.set_xlabel("Iteration")
            ax.set_title("Repeatability %s%s" % (axis, suffix.replace("_", " ")))
            fig.savefig(os.path.join(ds.path,
                                     "repeat_%s%s.png" % (axis, suffix)))
        except Exception:
            pass
