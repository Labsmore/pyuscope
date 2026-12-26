"""Run a set of calibrations: collect, analyze, optionally apply."""

import contextlib
import os
import time

from uscope.cal.base import (ALL_RESOLUTIONS, Quality, Result, ScopeKind,
                             session_root)
from uscope.cal.dataset import Dataset, microscope_meta
from uscope.cal.registry import get as get_cal
from uscope.microscope import MicroscopeStop
from uscope.util import datetime_file_str, writej


def flush_frames(ctx):
    """After a camera restart: the frame in flight may predate it"""
    ctx.wait_imaging_ok()
    ctx.image()


@contextlib.contextmanager
def full_sensor(ctx):
    """Crop off within the block, then back to how it was. Nests"""
    was = ctx.crop_enabled()
    if was:
        try:
            ctx.log("Disabling camera ROI to measure the full sensor")
            ctx.set_crop_enabled(False)
        except ValueError as e:
            # Source can't change it: analyze rejects it if a crop is in use
            ctx.log("WARNING: couldn't disable camera ROI: %s" % (e, ))
            was = False
    try:
        if was:
            flush_frames(ctx)
        yield
    finally:
        if was:
            ctx.log("Restoring camera ROI")
            ctx.set_crop_enabled(True)


def order_names(names):
    """Topological order honoring Calibration.requires. Detects cycles."""
    incoming = {n: set() for n in names}
    for n in names:
        cal = get_cal(n)
        for req in cal.requires:
            if req in incoming:
                incoming[n].add(req)
    ordered = []
    ready = [n for n, deps in incoming.items() if not deps]
    while ready:
        n = ready.pop(0)
        ordered.append(n)
        for m, deps in incoming.items():
            if n in deps:
                deps.remove(n)
                if not deps and m not in ordered and m not in ready:
                    ready.append(m)
    if len(ordered) != len(names):
        leftover = [n for n in names if n not in ordered]
        raise ValueError("Cyclic or missing calibration requires: %s" % leftover)
    return ordered


SETUP_PROMPTS = {
    "dark_frame": ("Block the light",
                   "Cap the objective or turn the illumination fully off and "
                   "shade the sample from room light."),
    "flat_field": ("Flat field target",
                   "Turn the illumination on and position the stage over the "
                   "lower left of the uniform calibration target."),
    "usable_area": ("Usable sensor area",
                    "Keep the illumination on and a uniform target in view."),
}


def calibrate_all_resolutions(ctx,
                              microscope,
                              names=("dark_frame", "flat_field"),
                              quality=Quality.QUICK,
                              objectives=None,
                              apply=True,
                              store=None):
    """
    Run calibrations at every camera resolution so that each has its own
    names: in order. Darks only need the light blocked once for all of them
    objectives: for calibrations scoped by objective (flat field), default
        the active one. Others run once
    apply: save results that passed to the calibration store
    Returns {name: [Result, one per objective]}
    """
    session = CalSession(microscope, [], quality=quality)
    ctx.log("Session %s" % session.path)
    active = ctx.active_objective()
    objectives = list(objectives or [active])
    results = {}
    try:
        for name in order_names(list(names)):
            cal = get_cal(name)
            ctx.options.setdefault(name, {})[ALL_RESOLUTIONS] = True
            per_objective = cal.scope_kind in (ScopeKind.OBJECTIVE,
                                               ScopeKind.OBJECTIVE_IMAGER)
            for objective in objectives if per_objective else [None]:
                title, text = SETUP_PROMPTS.get(name, (cal.title, cal.description))
                if name == "flat_field" and ctx.option(name, "use_rectangle", False):
                    text = ("Turn the illumination on and verify clearance "
                            "to the saved flat-field rectangle at current Z.")
                if objective and objective != ctx.active_objective():
                    ctx.select_objective(objective)
                    text = "Change to objective %s and focus. %s" % (objective,
                                                                     text)
                if ctx.prompt(title, text, buttons=("OK", "Cancel")) != "OK":
                    raise RuntimeError("User cancelled")
                # Same directory as other calibrations of this objective
                sub = session
                if per_objective and len(objectives) > 1:
                    safe = "".join(c if c.isalnum() else "_" for c in objective)
                    sub = CalSession(microscope, [],
                                     quality=quality,
                                     path=os.path.join(session.path, safe))
                result = sub.collect_analyze_all_resolutions(ctx, name)
                ctx.log("%s: %s %s" %
                        (name, "PASS" if result.ok else "FAIL", result.message))
                if apply:
                    sub.apply_one(name, store=store)
                results.setdefault(name, []).append(result)
    finally:
        if active and active != ctx.active_objective():
            ctx.select_objective(active)
            ctx.log("Restored objective selection %s" % (active, ))
    return results


class CalSession:
    def __init__(self, microscope, names, quality=Quality.QUICK, path=None):
        self.microscope = microscope
        self.names = order_names(list(names))
        self.quality = quality
        if path:
            self.path = path
        else:
            self.path = os.path.join(session_root(microscope),
                                     datetime_file_str())
        os.makedirs(self.path, exist_ok=True)
        self.results = {}
        self.datasets = {}
        self._write_session()

    def _write_session(self):
        writej(os.path.join(self.path, "session.json"), {
            "schema_version": 1,
            "quality": self.quality,
            "calibrations": self.names,
            "microscope": {
                "model": self.microscope.model(),
                "serial": self.microscope.serial(),
            },
        })

    def estimate_seconds(self, ctx):
        total = 0.0
        for name in self.names:
            total += get_cal(name).estimate_seconds(ctx, self.quality)
        return total

    def preflight(self, ctx):
        checks = {}
        for name in self.names:
            checks[name] = get_cal(name).preflight(ctx)
        return checks

    def collect_one(self, ctx, name):
        cal = get_cal(name)
        ctx.check_running()
        ctx.progress(0.0, "Collecting %s" % cal.title)
        crop_ctx = (full_sensor(ctx)
                    if cal.needs_full_sensor else contextlib.nullcontext())
        with crop_ctx:
            # After the crop change: the manifest records what's captured
            meta = microscope_meta(self.microscope, plugin=ctx.plugin)
            meta["quality"] = self.quality
            meta["params"] = {}
            enabled_was = ctx.xy_sleep_enabled
            ctx.xy_sleep_enabled = cal.xy_sleep
            meta["xy_sleep_s"] = ctx.xy_sleep_active()
            ds = Dataset.create(self.path, name, meta=meta)
            t0 = time.time()
            ctx.save_origin()
            try:
                cal.collect(ctx, ds, quality=self.quality)
            finally:
                ctx.restore_origin()
                ctx.xy_sleep_enabled = enabled_was
        ds.finish(seconds=int(time.time() - t0))
        self.datasets[name] = ds
        return ds

    def _mode_session(self, wh):
        """Datasets of one camera resolution: see each other as siblings"""
        return CalSession(self.microscope, [],
                          quality=self.quality,
                          path=os.path.join(self.path,
                                            "%ux%u" % (wh[0], wh[1])))

    def collect_analyze_all_resolutions(self, ctx, name):
        """
        Run name once per camera resolution, leaving the camera as it was
        A resolution that fails doesn't stop the rest. Sessions per resolution
        keep each dataset next to the same resolution's dark / flat
        Result holds the combined entries, see apply_one()
        """
        modes = [tuple(wh) for wh in ctx.resolutions()]
        selectable = bool(modes)
        if not selectable:
            ctx.log("Camera can't change resolution: using the current one")
            modes = [tuple(ctx.imager_wh())]
        selection = ctx.resolution_selection() if selectable else None
        results = []
        failed = []
        with full_sensor(ctx):
            try:
                for i, wh in enumerate(modes):
                    ctx.check_running()
                    ctx.progress(i / len(modes), "%s at %ux%u" %
                                 (get_cal(name).title, wh[0], wh[1]))
                    try:
                        if tuple(ctx.imager_wh()) != wh:
                            ctx.set_resolution(wh)
                            flush_frames(ctx)
                        sub = self._mode_session(wh)
                        sub.collect_one(ctx, name)
                        results.append(sub.analyze_one(name, log=ctx.log))
                    except MicroscopeStop:
                        raise
                    except Exception as e:
                        # Stop requested: not a problem with this resolution
                        ctx.check_running()
                        ctx.log("WARNING: %s failed at %ux%u: %s" %
                                (name, wh[0], wh[1], e))
                        failed.append(wh)
            finally:
                if selectable:
                    ctx.set_resolution(selection)
        entries = [e for r in results for e in r.entries]
        message = "%u of %u resolutions" % (len(results), len(modes))
        if failed:
            message += ", failed: " + ", ".join("%ux%u" % wh for wh in failed)
        result = Result(name,
                        ok=not failed and all(r.ok for r in results),
                        message=message,
                        entries=entries,
                        extra={"mode_results": results})
        self.results[name] = result
        return result

    def analyze_one(self, name, log=None, ds=None):
        cal = get_cal(name)
        if ds is None:
            ds = self.datasets.get(name)
        if ds is None:
            ds = Dataset.load(os.path.join(self.path, name))
        result = cal.analyze(ds, log=log)
        self.results[name] = result
        ds.write_processed({
            "ok": result.ok,
            "message": result.message,
            "values": result.values,
            "stats": result.stats,
        })
        if result.message or result.values:
            ds.write_analysis_log(result.summary_lines())
        return result

    def apply_one(self, name, store=None):
        result = self.results.get(name)
        if result is None:
            raise ValueError("No result for %s" % name)
        store = store or self.microscope.cal_store
        source = os.path.relpath(self.path, store.dir) if store.dir else self.path
        if "mode_results" in result.extra:
            applied = []
            for r in result.extra["mode_results"]:
                # Unlike the GUI nobody looked at it. Ex: FF over 8:1 falloff
                if not r.entries or not r.ok:
                    continue
                wh = r.entries[0].scope.get("wh") or ("", "")
                r_source = os.path.join(source, "%sx%s" % tuple(wh), name)
                applied += get_cal(name).apply(r, store, source=r_source)
            return applied
        if not result.ok:
            return []
        return get_cal(name).apply(result, store, source=os.path.join(source, name))

    def run_collect_analyze(self, ctx, on_result=None):
        n = len(self.names)
        for i, name in enumerate(self.names):
            ctx.check_running()
            ctx.progress(i / max(n, 1), "Starting %s" % name)
            if ctx.option(name, ALL_RESOLUTIONS, False):
                result = self.collect_analyze_all_resolutions(ctx, name)
            else:
                self.collect_one(ctx, name)
                result = self.analyze_one(name, log=ctx.log)
            if on_result:
                on_result(name, result)
        ctx.progress(1.0, "Done")
        return self.results
