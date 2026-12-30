"""
XY backlash from a fiducial (or stage features), compensation disabled

Run the Fiducial check first: backlash is a few um, so centroid noise from a
low contrast or out of focus dot dominates the result
"""

import os

import numpy as np

from uscope.cal import sites as cal_sites
from uscope.cal.analysis import track
from uscope.cal.calibrations.fiducial import fiducial_preflight
from uscope.cal.analysis.fitting import distance, invert_linear, linear_fit
from uscope.cal.base import Calibration, Check, Quality, Result, ScopeKind
from uscope.cal.store import CalEntry


class BacklashXYCal(Calibration):
    name = "backlash_xy"
    title = "XY backlash"
    description = (
        "Measure XY backlash using a fiducial with compensation off. Each "
        "repeat gives a backlash estimate; the proposed value is their "
        "median + 5 standard deviations.")
    # Proposed backlash = median + N_STD * std of the per repeat estimates
    N_STD = 5
    scope_kind = ScopeKind.UNIT
    cal_keys = ("motion.backlash", )
    cal_stats = True
    split_values = True
    derived_help = "Median + %u std dev of the per repeat estimates" % N_STD
    display_units = {"motion.backlash": ("um", 1000.0, 2)}
    soft_requires = ("fiducial", )
    needs_fiducial = True
    multi_site = True
    sites_default = True

    def cal_key_scopes(self, current, objective=None):
        return [("motion.backlash", {"axis": axis}) for axis in "xy"]

    def estimate_seconds(self, ctx, quality=Quality.QUICK):
        return 90 if quality == Quality.QUICK else 400

    def preflight(self, ctx):
        obj = ctx.objective_config()
        return [
            Check("Objective selected", bool(obj),
                  obj.get("name") if obj else "Select an objective"),
            fiducial_preflight(ctx, track.ctx_mode(ctx, self.name)),
        ]

    def collect(self, ctx, ds, quality=Quality.QUICK):
        eps = ctx.motion_epsilon()
        if quality == Quality.QUICK:
            n_moves, repeat = 6, 3
            step = {a: max(eps.get(a, 0.00125) * 2, 0.002) for a in "xy"}
        else:
            n_moves, repeat = 15, 8
            step = {a: max(eps.get(a, 0.00125), 0.00125) for a in "xy"}
        obj = ctx.objective_config()
        ds.manifest["params"] = {
            "n_moves": n_moves,
            "n_repeat": repeat,
            "step_size": step,
            track.OPTION: track.ctx_mode(ctx, self.name),
        }
        ds.manifest["objective"] = obj
        ds.save_manifest()

        def collect_site(origin, match, progress):
            prefix = "%s_" % match["site"] if match else ""
            ctx.backlash_disable()
            try:
                for axis in "xy":
                    max_back = n_moves * step[axis]
                    for movei in range(n_moves):
                        this_move = step[axis] * movei
                        for repeati in range(repeat):
                            ctx.check_running()
                            ctx.move_absolute(
                                {axis: origin[axis] + max_back})
                            ctx.move_absolute({axis: origin[axis]})
                            ctx.move_relative({axis: +this_move})
                            ctx.wait_xy_sleep()
                            if quality != Quality.QUICK:
                                ctx.sleep(0.2)
                            basename = "%s%s_%03u_r%02u.tif" % (
                                prefix, axis, movei, repeati)
                            ctx.image_captured().save(
                                ds.capture_path(basename))
                            ds.manifest["captures"].append(
                                dict(match,
                                     fn="images/%s" % basename,
                                     axis=axis,
                                     move=this_move,
                                     stepi=movei,
                                     repeat=repeati))
                        progress(
                            (movei + (0 if axis == "x" else n_moves)) /
                            (2 * n_moves),
                            "%s %u/%u" % (axis, movei + 1, n_moves))
            finally:
                ctx.backlash_enable()
            ds.save_manifest()

        cal_sites.each(ctx, ds, self, collect_site)

    def analyze(self, ds, log=None):
        log = log or (lambda s: None)
        obj = ds.manifest.get("objective") or {}
        um_per_pix = obj.get("um_per_pixel") or 1.0
        params = ds.manifest.get("params") or {}
        step = params.get("step_size") or {}
        mode = track.ds_mode(ds)
        # Each site on its own, then the largest backlash per axis
        per_site = []
        for site, match in cal_sites.ds_sites(ds):
            if site is not None:
                log("%s %s:" % (site["target"], site["label"]))
            ret = self._analyze_site(ds, match, mode, um_per_pix, step, log)
            if isinstance(ret, Result):
                return ret
            per_site.append((site, ret))
        pj = {}
        entries = []
        for axis in "xy":
            site, (site_pj, site_entries) = max(
                per_site, key=lambda s: s[1][0][axis]["backlash_um"])
            pj[axis] = dict(site_pj[axis])
            entries.append(site_entries[axis])
            if site is not None:
                pj[axis]["site"] = site["label"]
        if per_site[0][0] is not None:
            pj["sites"] = [{
                "label": site["label"],
                "x_um": s[0]["x"]["backlash_um"],
                "y_um": s[0]["y"]["backlash_um"],
            } for site, s in per_site]

        ok = all(0 <= pj[a]["backlash_um"] < 200 for a in "xy")
        values = {
            "x_um": pj["x"]["backlash_um"],
            "y_um": pj["y"]["backlash_um"],
        }
        message = "X %0.2f um, Y %0.2f um" % (values["x_um"], values["y_um"])
        if "sites" in pj:
            message += " (largest of %u sites)" % len(pj["sites"])
        return Result(self.name,
                      values=values,
                      ok=ok,
                      message=message,
                      stats=pj,
                      entries=entries)

    def _analyze_site(self, ds, match, mode, um_per_pix, step, log):
        """({axis: stats}, {axis: CalEntry}) of one site, Result on error"""
        suffix = "_%s" % match["site"] if match else ""
        pj = {}
        entries = {}
        for axis in "xy":
            recs = ds.captures(axis=axis, **match)
            if not recs:
                return Result(self.name,
                              ok=False,
                              message="No captures for axis %s" % axis)
            # stepi => repeat => (x, y) um
            points = {}
            poss = track.positions([ds.capture_abspath(r) for r in recs],
                                   mode)
            for r, pos in zip(recs, poss):
                if pos is None:
                    continue
                x, y = pos
                points.setdefault(r.get("stepi", 0),
                                  {})[r.get("repeat", 0)] = (x * um_per_pix,
                                                             -y * um_per_pix)
            step_um = 1000.0 * float(step.get(axis, 0))

            # All repeats (median per step): the plot
            fit = self._fit(
                step_um, {
                    stepi: tuple(
                        float(np.median([p[i] for p in reps.values()]))
                        for i in (0, 1))
                    for stepi, reps in points.items()
                })
            if fit is None:
                return Result(self.name,
                              ok=False,
                              message="Not enough points on %s" % axis)
            keys, ds_um, reg_x, m, b, _backlash = fit

            # Each repeat on its own: spread of the measurement
            repeats = sorted({r for reps in points.values() for r in reps})
            estimates = []
            for repeat in repeats:
                fit_r = self._fit(
                    step_um, {
                        stepi: reps[repeat]
                        for stepi, reps in points.items() if repeat in reps
                    })
                if fit_r is not None:
                    estimates.append(fit_r[-1])
            if len(estimates) < 2:
                return Result(self.name,
                              ok=False,
                              message="Not enough repeats on %s" % axis)
            median = float(np.median(estimates))
            std = float(np.std(estimates, ddof=1))
            backlash = median + self.N_STD * std
            pj[axis] = {
                "backlash_um": backlash,
                "median_um": median,
                "std_um": std,
                "estimates_um": estimates,
                "slope": m,
                "intercept": b,
            }
            log("%s backlash: median %0.3f um, std %0.3f um (n=%u) => %0.3f um"
                % (axis, median, std, len(estimates), backlash))
            entries[axis] = CalEntry(key="motion.backlash",
                                     value=backlash / 1000.0,
                                     scope={"axis": axis},
                                     unit="mm",
                                     std=std / 1000.0,
                                     n=len(estimates),
                                     extra={
                                         "compensation": -1,
                                         "median": median / 1000.0,
                                     })
            self._plot(ds, axis, keys, ds_um, reg_x, m, b, median, backlash,
                       suffix)
        return pj, entries

    def result_tables(self, values, stats, params):
        sites = stats.get("sites")
        if not sites:
            return []
        rows = [(s["label"], ["%0.2f" % s["x_um"], "%0.2f" % s["y_um"]],
                 "Proposed backlash (median + %u std dev) at this "
                 "calibration target fiducial" % self.N_STD) for s in sites]
        rows.append(("Applied", [
            "%s" % (stats.get(axis) or {}).get("site", "") for axis in "xy"
        ], "Largest per axis: what Apply results stores"))
        return [("Sites (um)", ["X", "Y"], rows)]

    @staticmethod
    def _fit(step_um, points):
        """
        points: {stepi: (x, y) um}
        Returns (keys, ds_um, reg_x, m, b, backlash_um) or None if too few
        """
        stepis = sorted(points)
        if len(stepis) < 4:
            return None
        keys = [step_um * s for s in stepis]
        # Distance from where the smallest move left the dot: independent of
        # which way the image moves with the stage
        origin = points[stepis[0]]
        ds_um = [distance(points[s], origin) for s in stepis]
        reg_d = ds_um[len(ds_um) // 3:]
        reg_x = keys[len(keys) // 3:]
        m, b = linear_fit(reg_x, reg_d)
        backlash = invert_linear(m, b, 0.0)
        # Roundoff at zero must not fail a perfect stage.
        if abs(backlash) < 1e-10:
            backlash = 0.0
        return keys, ds_um, reg_x, m, b, backlash

    def _plot(self,
              ds,
              axis,
              keys,
              ds_um,
              reg_x,
              m,
              b,
              median,
              backlash,
              suffix=""):
        try:
            from matplotlib.figure import Figure
            ax = Figure().subplots()
            fig = ax.figure
            ax.plot(keys, ds_um, label="measured")
            ax.plot(reg_x, [m * x + b for x in reg_x], label="fit")
            ax.set_title("%s%s backlash: median %0.2f um, proposed %0.2f um" %
                         (axis, suffix.replace("_", " "), median, backlash))
            ax.set_xlabel("Commanded (um)")
            ax.set_ylabel("Observed (um)")
            ax.legend()
            fig.savefig(
                os.path.join(ds.path, "backlash_%s%s.png" % (axis, suffix)))
        except Exception:
            pass
