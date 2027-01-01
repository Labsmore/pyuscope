"""Unattended single-objective calibration using taught stage coordinates."""
import math
from pathlib import Path
import shutil
import time
import traceback

from uscope.cal import flat_target, target
from uscope.cal.base import Quality, Result, session_root
from uscope.cal.calibrations.exposure_linearity import MAX_SPREAD, MIN_VALID_FRAMES
from uscope.cal.calibrations.flat_field import (CLIP_MAX_FRAC, auto_expose_target,
                                               restore_exposure)
from uscope.cal.context import CalContext
from uscope.cal.registry import get
from uscope.cal.report import write_report
from uscope.cal.session import CalSession
from uscope.cal.store import CalEntry
from uscope.imager.autofocus import AutofocusError
from uscope.microscope import MicroscopeStop
from uscope.motion.hal import AxisExceeded, MotionAlarm, MotionCritical, MotionHeld
from uscope.objective_eval import compensation, sequence, suite
from uscope.objective_eval.job import ObjectiveEvalJob
from uscope.scripting import ScriptJob, TestAborted, TestFailed
from uscope.util import datetime_file_str, readj, writej

WHITE = ("white_balance", "exposure_linearity", "flat_field", "usable_area")
MOTION = ("scale", "backlash_xy", "repeat_xy", "backlash_z", "z_square",
          "settle", "pushbroom")
STOP = (MicroscopeStop, TestAborted, MotionAlarm, MotionCritical, MotionHeld,
        AxisExceeded, OSError)


def review_reason(result):
    """Additional gates for applying values without a human reviewer."""
    if result.extra.get("warning"):
        return result.extra["warning"]
    if result.name == "exposure_linearity":
        counts = result.stats.get("n_ceiling_frames")
        if counts and min(counts) < 2:
            return "Unverified response ceiling could clip highlights"
    if result.name == "scale":
        x, y = (result.stats[a] for a in "xy")
        if any(a["n"] < 3 or not 0 < a["um_per_pix"] < math.inf or
               not 0 <= a["std"] <= .05 * a["um_per_pix"]
               for a in (x, y)) or abs(x["um_per_pix"] / y["um_per_pix"] - 1) > .05:
            return "Inconsistent scale estimates"
        for dot in result.values.get("fiducial_diameters", ()):
            if not abs(dot["error_pct"]) <= 5:
                return "Measured dot size differs from the registered fiducial"
    if result.name == "backlash_xy":
        # Beyond the reversal deadband the fit should track commanded
        # travel. A shallow slope makes the intercept poorly determined.
        for axis in "xy":
            fit = result.stats.get(axis, {})
            if not .8 <= fit.get("slope", 0) <= 1.2:
                return "%s backlash fit does not track stage travel" % axis.upper()
    if result.name == "pushbroom":
        profile = result.values.get("imager.pushbroom", {})
        if profile.get("sensor", {}).get("kind") == "inconclusive":
            return "Pushbroom readout timing inconclusive"
        motion = profile.get("motion", {})
        widths = [motion.get(a, {}).get("x_view_mm") for a in "xy"]
        if (not all(w and math.isfinite(w) and w > 0 for w in widths)
                or max(widths) > 1.1 * min(widths)):
            return "Pushbroom passes disagree on field width"
        view = profile.get("x_view")
        if view and any(abs(w / view - 1) > .2 for w in widths):
            return "Pushbroom travel disagrees with the objective field width"
    if result.name == "flat_field":
        if result.values.get("saturated_fraction", 0) > CLIP_MAX_FRAC:
            return "Flat field saturated"
        check = result.values.get("shading_check") or {}
        if check.get("warning") or "after_pct" not in check:
            return check.get("warning") or "Insufficient held-out sites"
    if result.name == "settle" and not {"x", "y"} <= result.stats.keys():
        return "Incomplete XY settle measurement"
    if result.name == "backlash_z":
        if result.stats.get("boundary_peaks"):
            return "Focus peak at sweep boundary"
        approach = result.stats.get("approach")
        if approach and approach != result.values.get("compensation"):
            return "Z backlash would reverse the configured approach direction"


def ruler_scale(stage, manifest, check):
    """Prefer verified native ruler spacing over commanded stage travel."""
    native = check.get("checked_um_per_pixel")
    imager = manifest.get("imager", {})
    obj = manifest.get("objective", {}).get("label")
    if (not native or not math.isfinite(native) or native <= 0 or
            check.get("warnings") or manifest.get("status") != "ok" or
            imager.get("capture_mode") != "raw" or imager.get("crop") or
            imager.get("stored_wh") != [imager.get("native_width"),
                                        imager.get("native_height")] or
            not obj or len(stage.entries) != 1 or
            stage.entries[0].scope != {"objective": obj}):
        return None
    for name in ("ruler_x", "ruler_y", "dot70", "dot150"):
        if (check.get("samples", {}).get(name, {}).get("endpoint", True) or
                check.get("targets", {}).get(name, {}).get("n", 0) < 3):
            return None
    measured = stage.values["um_per_pixel_native"]
    if not abs(measured / native - 1) <= .05:
        return Result("scale", ok=False, message="Stage and MR400 ruler "
                      "scales disagree by more than 5%")
    processed = stage.values["um_per_pixel"] * native / measured
    entry = CalEntry(key="optics.objective_um_per_pixel", value=native,
                     scope={"objective": obj}, unit="um", n=6,
                     notes="MR400 fine rulers, checked against both dots")
    return Result("scale", entries=[entry], stats=stage.stats,
                  message=("%s MR400 rulers %.6f um/native pixel, "
                           "stage cross-check %.6f" % (obj, native, measured)),
                  values=dict(um_per_pixel_native=native, um_per_pixel=processed,
                              stage_um_per_pixel_native=measured,
                              ruler_axes=check["ruler_um_per_pixel"]))


class AutoCalibrationJob(ScriptJob):
    def __init__(self, session, host=None, update=False, path=None,
                 quality=Quality.QUICK, xy_sleep=0):
        super().__init__(session, host=host)
        self.update = update
        self.path = path
        self.quality = quality
        self.xy_sleep = xy_sleep
        self.outcomes = {}

    def check_running(self):
        super().check_running()
        if self.path and shutil.disk_usage(self.path).free < 1024**3:
            raise OSError("Less than 1 GiB available for calibration")

    def record(self, name, state, message="", applied=()):
        self.outcomes[name] = dict(state=state, message=message,
                                   applied=[e.key for e in applied])
        self.log("%s %s %s" % (name, state, message))
        if state == "running":
            self.host.progress(0, name.replace("_", " ").capitalize())
        writej(self.path / "summary.json", self.summary)

    def measure(self, name, action):
        self.check_running()
        if self.ctx.active_objective() != self.summary["objective"]:
            raise RuntimeError("Objective changed during auto calibration")
        self.record(name, "running")
        try:
            result = action()
            if not result.ok:
                self.record(name, "failed", result.message)
                return False
            reason = review_reason(result)
            if reason:
                self.record(name, "review", reason)
                return False
            self.record(name, "passed", result.message)
            return True
        except STOP:
            self.record(name, "interrupted", traceback.format_exc())
            raise
        except (ValueError, TestFailed, AutofocusError) as e:
            self.log(traceback.format_exc())
            self.record(name, "failed", str(e) or type(e).__name__)
            return False
        except Exception as e:
            self.record(name, "interrupted", str(e) or type(e).__name__)
            raise

    def test(self, name):
        def collect():
            # The untuned image can fail the dot check before auto exposure.
            checks = [] if name == "fiducial" else get(name).preflight(self.ctx)
            for check in checks:
                if check.blocking and not check.ok:
                    raise ValueError(check.hint or check.name)
            self.cal.collect_one(self.ctx, name)
            self.check_running()
            self.log("Analyzing %s" % get(name).title)
            try:
                return self.cal.analyze_one(name, log=self.log)
            except STOP:
                raise
            except Exception as e:
                # Offline analysis failure does not invalidate the stage.
                self.log(traceback.format_exc())
                return Result(name, ok=False, message=str(e))

        return self.measure(name, collect)

    def visit(self, pos):
        # A retracted starting position supplies clearance between fixtures.
        here = self.pos()
        z = here.get("z")
        if any(pos[a] != here[a] for a in "xy"):
            if "z" in pos:
                travel = max(z, pos["z"], self.summary["start"].get("z", z))
                if travel > z:
                    self.move_absolute({"z": travel})
                    z = travel
            self.move_absolute({a: pos[a] for a in "xy"})
        if "z" in pos and pos["z"] != z:
            self.move_absolute({"z": pos["z"]})

    def white(self):
        try:
            center = flat_target.center(self.store, self.session.motion)
            height = self.summary["white_z"]
            if height is not None:
                center["z"] = height
                self.session.motion.check_valid_position(center)
        except ValueError as e:
            for name in WHITE:
                self.record(name, "skipped", str(e))
            return
        self.visit(center)
        response = "exposure_linearity"
        if not self.test(response):
            first = self.cal.results.get(response)
            retry = {}
            if first and (first.values.get("consistency") or 0) > MAX_SPREAD:
                retry["frames_per_repeat"] = 8
            if first and 1 < first.values.get("n_well_exposed", 0) < MIN_VALID_FRAMES:
                retry["dense_sweep"] = True
            if retry:
                # Keep both attempts. The flat-field loader looks for the
                # last response in the normal sibling folder.
                original = "exposure_linearity_initial"
                (self.path / response).rename(self.path / original)
                self.record(original, "failed", first.message)
                self.cal.results.pop(response)
                if retry.get("dense_sweep"):
                    self.log("Retrying with more closely spaced exposure levels")
                if retry.get("frames_per_repeat"):
                    self.log("Retrying noisy exposure sweep with 8-frame averages")
                self.ctx.options.setdefault(response, {}).update(retry)
                self.test(response)
        if self.test("flat_field"):
            self.test("usable_area")
        else:
            self.record("usable_area", "skipped", "No validated flat field")

        # Even grids have no center sample. Use a screened site, including
        # when a separate issue (e.g. shading) prevents applying the flat.
        flat = self.cal.results.get("flat_field")
        if flat and "rejected" in flat.values:
            rejected = set(flat.values["rejected"])
            if flat.values.get("too_few_clean"):
                self.record("white_balance", "skipped",
                            "Insufficient clean white target sites")
                return
            sites = self.cal.datasets["flat_field"].captures()
            clean = [r["pos"] for r in sites if r["fn"] not in rejected]
            if not clean:
                self.record("white_balance", "skipped", "No clean white site")
                return
            center = min(clean, key=lambda p: math.hypot(
                p["x"] - center["x"], p["y"] - center["y"]))
        if self.summary["white_z"] is not None:
            center = dict(center, z=self.summary["white_z"])
        self.summary["white_balance_site"] = center
        self.visit(center)
        props = self.ctx.get_disp_properties() or {}
        if any(props.get(k) for k in ("Auto white balance (AWB)",
                                      "Auto white balance",
                                      "Auto White Balance Temperature")):
            self.record("white_balance", "skipped", "Camera auto WB active")
        else:
            self.test("white_balance")

    def characterize(self):
        cfg = self.ctx.objective_config()
        args = cfg.get("na"), self.ctx.motion_epsilon().get("z", 0) * 1000
        mag = cfg["magnification"]
        config = sequence.dot_preset(*args)
        config["primary"] = self.primary
        job = ObjectiveEvalJob(self.session, host=self.host, config=config,
                               positions=self.positions,
                               objective=dict(magnification=mag),
                               root=str(self.path / "objective_eval"))
        if mag == 20 and self.primary == suite.DOT:
            job.config = sequence.comprehensive_preset(*args)
            try:
                suite.validate(job)
            except ValueError as e:
                self.log("Using dot grid only: %s" % e)
                job.config = config
            else:
                job.config["relative_z"] = all(
                    self.positions[p].get("z") is not None
                    for p in (suite.DOT, suite.DIV, suite.BIG))
                # Ascending stacks on the 20x can peak 10–15 µm above
                # manually taught focus. Leave room for the far shoulder.
                job.config["z_range_um"] = max(24., job.config["z_range_um"])
        job.config["store_sweep_roi"] = True
        if self.quality == Quality.QUICK:
            intervals = 8 if job.config["comprehensive"] else 5
            job.config["z_step_um"] = max(job.config["z_step_um"],
                                          job.config["z_range_um"] / intervals)
        # Share the operation and stop event. Nested ScriptJob.run would
        # swallow hardware exceptions and turn them into a generic failure.
        job.se = self.se
        job.check_running = self.check_running
        job.tstart = time.time()
        warnings = []

        def objective_log(message):
            self.log(message)
            if message.startswith("WARNING:"):
                warnings.append(message)

        job.log = objective_log
        auto_expose_target(self.ctx, roi_fraction=.5, target=.82)
        job.run_job()
        message = str(job.eval_run.path)
        if job.config.get("dot_mode") and (Path(message) / "manifest.json").is_file():
            try:
                profile = compensation.fit(job.eval_run)
            except (ValueError, KeyError, TypeError) as exc:
                warnings.append("WARNING: Registration profile unavailable (%s)" % exc)
            else:
                path = self.path / "objective_eval" / "registration.json"
                writej(path, profile)
                self.summary["registration_profile"] = str(path)
        diagnostics = Path(message) / "diagnostics.json"
        if (job.config["comprehensive"] and diagnostics.is_file() and
                self.outcomes.get("scale", {}).get("state") == "passed"):
            check = readj(str(diagnostics)).get("scale") or {}
            proposal = ruler_scale(self.cal.results["scale"],
                                   job.eval_run.manifest, check)
            if proposal is not None:
                writej(self.path / "scale" / "ruler_check.json",
                       dict(source=str(diagnostics), check=check,
                            proposed=proposal.values))
                self.cal.results["scale"] = proposal
                self.record("scale", "passed" if proposal.ok else "review",
                            proposal.message)
        if warnings:
            self.summary["objective_warnings"] = warnings
            message += "\n" + "\n".join(dict.fromkeys(warnings))
        return Result("objective_eval", message=message)

    def retry_pushbroom(self):
        """Retry a slow ToupCam acquisition in the tested 20x video mode."""
        name = "pushbroom"
        mode = (1824, 1216)
        props = self.ctx.get_disp_properties()
        if ("expoagain" not in props or "expotime" not in props or
                self.ctx.objective_config().get("magnification") != 20 or
                mode not in self.imager_get_resolutions()):
            return
        gain = self.session.imager_properties.get_property_config("expoagain")
        if gain.get("max", 0) < 3000:
            return
        previous = self.imager_get_resolution_selection()
        initial = "pushbroom_initial"
        if (self.path / name).exists():
            (self.path / name).rename(self.path / initial)
        self.record(initial, self.outcomes[name]["state"],
                    self.outcomes[name]["message"])
        self.cal.results.pop(name, None)
        self.cal.datasets.pop(name, None)
        self.ctx.options[name] = dict(rates=(.5, 1., 1.5, 2., 2.5, 3.))
        self.log("Retrying pushbroom at 1824 × 1216, 8 ms, gain 3000")
        try:
            if previous != mode:
                self.imager_set_resolution(mode)
            self.ctx.set_auto_exposure(False)
            self.imager_set_disp_property("expoagain", 3000)
            self.ctx.set_exposure(8000)
            self.sleep(1.)
            self.ctx.image_captured(mode="raw")
            if (self.ctx.exposure() != 8000 or
                    self.ctx.get_disp_properties().get("expoagain") != 3000):
                self.record(name, "failed", "Video settings unavailable")
                return
            self.test(name)
        finally:
            # Temporary switches leave the saved selector unchanged.
            if previous != mode:
                self.imager_set_resolution(previous)
            self.imager_set_disp_properties(props)

    def slide(self):
        self.positions = target.positions(self.store)
        reason = "Teach an MR400 fiducial first"
        if target.selected(self.store) == "MR400":
            for point in (suite.DOT, suite.BIG):
                pos = self.positions.get(point, {})
                if not all(pos.get(a) is not None and math.isfinite(pos[a])
                           for a in "xy"):
                    continue
                dest = {a: pos[a] for a in "xyz" if pos.get(a) is not None}
                if "z" not in dest and "z" in self.summary["start"]:
                    self.log("No slide Z taught, using starting height")
                    dest["z"] = self.summary["start"]["z"]
                self.visit(dest)
                self.primary = point
                if self.test("fiducial"):
                    self.positions[point] = self.pos()
                    for name in MOTION:
                        if name == "repeat_xy" and self.outcomes["scale"]["state"] != "passed":
                            self.record(name, "skipped", "Scale failed")
                        elif not self.test(name) and name == "pushbroom":
                            self.retry_pushbroom()
                    self.visit(self.positions[point])
                    self.measure("objective_eval", self.characterize)
                    return
                reason = "Fiducial check failed"
                # Keep the failed attempt separate from the next dataset.
                if point == suite.DOT and self.positions.get(suite.BIG):
                    failed = self.path / "fiducial"
                    self.cal.results.pop("fiducial", None)
                    if failed.exists():
                        failed.rename(self.path / "fiducial_70_failed")
                    self.record("fiducial_70", "failed",
                                self.outcomes["fiducial"]["message"])
        else:
            reason = "Select MR400 first"
        if "fiducial" not in self.outcomes:
            self.record("fiducial", "skipped", reason)
        for name in (*MOTION, "objective_eval"):
            self.record(name, "skipped", reason)

    def apply_results(self):
        for name, result in self.cal.results.items():
            if self.outcomes[name]["state"] != "passed" or not result.applicable():
                continue
            self.check_running()
            try:
                applied = self.cal.apply_one(name)
            except ValueError as exc:
                self.record(name, "update failed", str(exc))
                continue
            if applied:
                self.record(name, "updated", result.message, applied)
            else:
                self.record(name, "update failed", "No entries written")

    def log(self, msg):
        super().log(msg)
        if self.path and Path(self.path).is_dir():
            with (Path(self.path) / "run.log").open("a") as f:
                print(time.strftime("%F %T"), msg, file=f)

    def run_job(self):
        scope = self.session.microscope
        self.store = scope.cal_store
        self.path = (Path(self.path) if self.path else
                     Path(session_root(scope)) / (datetime_file_str() + "_auto"))
        self.path.mkdir(parents=True)
        self.log("Auto calibration %s" % self.path)
        self.cal = CalSession(scope, (*WHITE, "fiducial", *MOTION),
                              quality=self.quality, path=str(self.path))
        self.ctx = ctx = CalContext(plugin=self, quality=self.quality,
                                    progress_fn=self.host.progress,
                                    strict_restore=True, xy_sleep=self.xy_sleep)
        obj = ctx.active_objective()
        if not obj:
            raise ValueError("Select the installed objective")
        ctx.options = dict(white_balance=dict(auto_exposure=True),
                           flat_field=dict(use_rectangle=True, reject_dirty=True,
                                           require_measured_ceiling=True),
                           usable_area=dict(per_objective=True),
                           settle=dict(sensor_frames=True),
                           scale=dict(objective=obj, all_sites=False,
                                      matched_approach=True),
                           backlash_xy=dict(all_sites=False),
                           repeat_xy=dict(all_sites=False))
        # The field width can increase substantially after a crop update.
        # Keep the 20x alignment sweep local to the freshly focused dot.
        if (ctx.objective_config() or {}).get("magnification") == 20:
            ctx.options["z_square"] = dict(autofocus=False, max_range_mm=.025)
        start = self.pos()
        self.summary = dict(objective=obj, update=self.update, start=start,
                            quality=self.quality,
                            target=target.selected(self.store),
                            slide=target.positions(self.store),
                            white=flat_target.positions(self.store),
                            white_z=flat_target.focus_z(self.store, obj),
                            results=self.outcomes, status="running")
        self.record("dark_frame", "skipped", "Requires blocked light")
        self.record("parfocal", "skipped", "Requires objective swaps")
        exp, ae = ctx.exposure(), ctx.get_auto_exposure()
        try:
            try:
                with ctx.camera_auto_exposure_off():
                    self.white()
                    self.slide()
            finally:
                restore_exposure(ctx, exp, ae)
            self.check_running()
            if self.pos() != start:
                self.visit(start)
            if self.update:
                if ctx.active_objective() != obj:
                    raise RuntimeError("Objective changed before update")
                self.apply_results()
            self.summary["status"] = "finished"
        finally:
            if self.summary["status"] == "running":
                self.summary["status"] = "interrupted"
            writej(self.path / "summary.json", self.summary)
            if self.summary["status"] == "finished":
                self.log("Writing calibration report")
                write_report(self.cal, outcomes=self.outcomes)
