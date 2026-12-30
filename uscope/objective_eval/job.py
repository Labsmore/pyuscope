"""
The capture job (ScriptJob, Qt free): docs/objective_eval.md "Capture
sequence". Runs in its own thread against the session's hardware API
"""

from contextlib import ExitStack
import time
import traceback

import numpy as np

from uscope.microscope import MicroscopeStop
from uscope.scripting import ScriptJob, TestAborted
from uscope.cal.context import CAMERA_AUTO_EXPOSURE
from uscope.cal.dataset import microscope_meta
from uscope.cal import target as cal_target
from uscope.objective_eval import (analysis, diagnostics, fiducial, field,
                                   lattice, sequence, suite)
from uscope.objective_eval.run import EvalRun, run_root

# Center frames are scored over this fraction of the frame
CENTER_SCORE_FRACTION = 1.0 / 3
# Z pre-move below a sweep in steps so every sweep move goes the same way
SWEEP_PREMOVE_STEPS = 2
# Allow vibration to decay before tracked triplets. _frame() still enforces
# any longer kinematics delay and performs frame synchronization.
TRACK_SETTLE_S = 1.5


def objective_identity(user, objective_config):
    """
    Manifest "objective": the user entered fields over the pyuscope
    objective config, NA / magnification from the config when not entered
    """
    cfg = objective_config or {}
    ret = {
        "label": (user or {}).get("label") or cfg.get("name") or "",
        "serial": (user or {}).get("serial") or "",
        "na": (user or {}).get("na") or cfg.get("na"),
        "magnification": (user or {}).get("magnification")
        or cfg.get("magnification"),
        "notes": (user or {}).get("notes") or "",
        "pyuscope": {
            k: cfg.get(k)
            for k in ("name", "vendor", "model", "series", "magnification",
                      "na", "um_per_pixel", "x_view", "y_view")
        },
    }
    for k in ("na", "magnification"):
        if ret[k] is not None:
            ret[k] = float(ret[k])
    return ret


def slide_meta(target_name, positions):
    """Manifest "slide": the features and their taught positions"""
    t = cal_target.get_target(target_name)
    points = {}
    if t is not None:
        for point, label in t.points:
            points[point] = {
                "label": label,
                "pitch_mm": PITCH_MM.get(point),
                "diameter_mm": t.diameters.get(point),
            }
    return {
        "target": target_name,
        "title": t.title if t else None,
        "points": points,
        "positions": {
            p: dict(pos)
            for p, pos in (positions or {}).items()
        },
    }


# Ruler division pitch of the MR400 scales
PITCH_MM = {"div_0p1mm": 0.1, "div_0p01mm": 0.01}


class ObjectiveEvalJob(ScriptJob):
    """
    Capture one objective evaluation run
    host may implement metric(dict) for live metrics beyond log / progress
    """

    def __init__(self,
                 session,
                 host=None,
                 config=None,
                 objective=None,
                 target=cal_target.DEFAULT,
                 positions=None,
                 clear_pos=None,
                 root=None):
        """
        config: sequence.DEFAULT_CONFIG keys (plus "autofocus": bool)
        objective: user entered {label, serial, na, magnification, notes}
        target: calibration slide name (cal_target.TARGETS)
        positions: {point: {"x", "y"[, "z"]}} taught feature positions
        clear_pos: {"x", "y"} clear glass, else config clear_offset_mm
        root: run directory root (default run_root(microscope))
        """
        super().__init__(session, host=host)
        self.config = dict(config or {})
        self.autofocus_enabled = bool(self.config.pop("autofocus", True))
        self.config = sequence.normalize_config(self.config)
        self.objective = dict(objective or {})
        self.target = target
        self.positions = {p: dict(pos) for p, pos in (positions or {}).items()}
        self.clear_pos = dict(clear_pos) if clear_pos else None
        self.root = root
        # The run directory (EvalRun), not ScriptJob.run()
        self.eval_run = None
        self.z0 = None
        self.origin = None
        self._auto_restore = {}
        self._frames_done = 0
        self._frames_total = 1
        self._sign = {"x": None, "y": None}
        self._wh = None
        self._expected_wh = None
        self._illumination = None

    def log_main(self, msg):
        """Job log and the microscope (main window) log"""
        self.log(msg)
        try:
            self.session.microscope.log("Objective eval: %s" % msg)
        except Exception:
            pass

    def _fail(self, msg):
        """fail() with the reason in the logs (run() replaces the message)"""
        self.log_main("FAILED: %s" % msg)
        self.fail(msg)

    def _metric(self, d):
        fn = getattr(self.host, "metric", None)
        if fn is not None:
            fn(dict(d))

    def _progress(self, text):
        frac = min(1.0, self._frames_done / float(self._frames_total))
        self.host.progress(frac, text)

    """
    Hardware helpers
    """

    def _xyz(self):
        pos = self.position() or {}
        return {a: pos[a] for a in ("x", "y", "z") if pos.get(a) is not None}

    def _frame(self):
        """(CapturedImage, numpy array at native depth)"""
        cap = self.image_captured(mode="raw" if self.config["unprocessed"]
                                  else "processed")
        if cap.data is not None:
            arr = np.asarray(cap.data)
        else:
            arr = np.array(cap.image)
        wh = (arr.shape[1], arr.shape[0])
        if (self._expected_wh and wh != self._expected_wh) or (self._wh and wh != self._wh):
            self._fail(f"Unexpected frame size {wh}, expected {self._expected_wh or self._wh}")
        if self._wh is None:
            self._wh = wh
            if self.eval_run:
                self.eval_run.manifest.setdefault("imager", {})["stored_wh"] = list(wh)
        return cap, arr

    def _hold_auto_exposure_off(self):
        """Camera and software auto exposure off until cleanup()"""
        try:
            props = self.imager_get_disp_properties() or {}
        except Exception:
            props = {}
        for name in CAMERA_AUTO_EXPOSURE:
            if props.get(name):
                self.log("Holding %s off" % name)
                self.imager_set_disp_property(name, False)
                self._auto_restore[name] = True
        try:
            if self.imager_get_auto_exposure():
                self.log("Holding auto exposure off")
                self.imager_set_auto_exposure(False)
                self._auto_restore["__software__"] = True
        except Exception:
            pass

    def _restore_auto_exposure(self):
        for name, value in self._auto_restore.items():
            try:
                if name == "__software__":
                    self.imager_set_auto_exposure(value)
                else:
                    self.imager_set_disp_property(name, value)
            except Exception:
                traceback.print_exc()
        self._auto_restore = {}

    def _imager_meta(self):
        meta = microscope_meta(self.session.microscope, plugin=self)
        imager = meta.get("imager") or {}
        try:
            imager["exposure"] = self.imager_get_exposure()
        except Exception:
            imager["exposure"] = None
        try:
            imager["auto_exposure"] = self.imager_get_auto_exposure()
        except Exception:
            imager["auto_exposure"] = None
        try:
            imager["properties"] = dict(self.imager_get_disp_properties()
                                        or {})
        except Exception:
            imager["properties"] = {}
        try:
            imager["capture_format"] = self.imager_get_capture_format()
        except Exception:
            imager["capture_format"] = None
        try:
            imager["white_balance_gains"] = self.white_balance_gains()
            imager["software_gain"] = self.software_gain()
        except Exception:
            pass
        camera = self.session.usc.imager
        imager["native_pixel_pitch_um"] = camera.native_pixel_pitch_um()
        imager["software_scalar"] = camera.scalar()
        imager["capture_mode"] = ("raw" if self.config["unprocessed"] else "processed")
        meta["imager"] = imager
        motion = meta.get("motion") or {}
        try:
            motion["epsilon"] = self.session.microscope.motion.epsilon()
        except Exception:
            pass
        meta["motion"] = motion
        return meta

    def _objective_config(self):
        try:
            cfg = dict(self.get_objective_config() or {})
            if self.config["unprocessed"] and cfg.get("um_per_pixel"):
                # The normal objective scale is per processed output pixel.
                cfg["um_per_pixel"] *= self.session.usc.imager.scalar()
            return cfg
        except Exception:
            return {}

    """
    Steps
    """

    def run_job(self):
        try:
            with ExitStack() as restore:
                if self.config["unprocessed"]:
                    imager = self.session.usc.imager
                    sizes = self.imager_get_resolutions()
                    if sizes and tuple(imager.raw_wh()) != tuple(sizes[0]):
                        old = self.imager_get_resolution_selection()
                        self.imager_set_resolution(sizes[0])
                        restore.callback(self.imager_set_resolution, old)
                    if imager.crop_tblr():
                        self.imager_set_crop_enabled(False)
                        restore.callback(self.imager_set_crop_enabled, True)
                    self._expected_wh = tuple(imager.raw_wh())
                    if imager.crop_tblr() or (sizes and self._expected_wh != tuple(sizes[0])):
                        self._fail("Camera could not switch to the full sensor")
                    self.log_main("Unprocessed full sensor %u × %u" % self._expected_wh)
                restore.callback(self._restore_auto_exposure)
                self._hold_auto_exposure_off()
                self._acquire()
        finally:
            if self.eval_run:
                from uscope.objective_eval.report import finish_report
                finish_report(self.eval_run, self.log_main)

    def _acquire(self):
        config = self.config
        objcfg = self._objective_config()
        identity = objective_identity(self.objective, objcfg)
        primary = config["primary"]
        if config["stationary"]:
            if self.target != "MR400" or self.autofocus_enabled:
                self._fail("Stationary grid needs MR400 and manual focus")
        elif any((self.positions.get(primary) or {}).get(axis) is None
                 for axis in "xy"):
            self._fail("Primary target %s has no saved XY position" % primary)
        if not objcfg.get("x_view") or not objcfg.get("y_view"):
            self._fail("Objective has no field of view (x_view / y_view)")

        if config["comprehensive"]:
            suite.validate(self)
            if config.get("relative_z"):
                # Check the complete envelope before the first stage move.
                z = self._xyz()["z"]
                for dz in set(suite.focus_offsets(self.positions).values()):
                    levels = sequence.z_list(z + dz, config["z_range_um"],
                                             config["z_step_um"])
                    for limit in (levels[0] - SWEEP_PREMOVE_STEPS * config["z_step_um"] / 1000,
                                  levels[-1]):
                        self.session.motion.check_valid_position({"z": limit})
        meta = self._imager_meta()
        if config["dot_mode"] or config["stationary"]:
            mag = objcfg.get("magnification")
            if not mag or not identity["magnification"] or float(
                    mag) != identity["magnification"]:
                self._fail(
                    "Match the active Argus objective to the entered magnification"
                )
            if not self.objective.get("magnification"):
                self._fail(
                    "Enter the installed magnification for target tracking")
            if "grid" in config["steps"] or config["stationary"]:
                eps = (meta["motion"].get("epsilon") or {}).get("z", 0) * 1000
                if config["z_step_um"] + 1e-6 < eps:
                    self._fail("Z step below stage increment (%.4g um)" % eps)
        if config["stationary"] or config["dot_mode"]:
            meta["tracking_settle_s"] = config.get("tracking_settle_s", TRACK_SETTLE_S)
        meta["objective"] = identity
        meta["slide"] = slide_meta(self.target, self.positions)
        meta["config"] = dict(config, autofocus=self.autofocus_enabled)
        meta["clear_pos"] = self.clear_pos
        root = self.root or run_root(self.session.microscope)
        self.eval_run = EvalRun.create(root, identity["label"], meta)
        self.log_main("run %s" % self.eval_run.path)
        counts = sequence.plan_counts(config)
        self._frames_total = max(1, sum(counts.values()))
        self._frames_done = 0

        try:
            if config["stationary"]:
                self._stationary()
            else:
                self._setup(primary, objcfg)
            steps = config["steps"]
            if "center" in steps:
                self._step_center()
            if "targets" in steps:
                self._step_targets(primary)
            if "grid" in steps:
                self._step_grid(objcfg)
            if config["comprehensive"]:
                suite.collect(self)
            if "clear" in steps:
                self._step_clear(primary)
            self._return_origin()
            self.eval_run.finish("ok", seconds=time.time() - self.tstart)
            self.log_main(
                "done: %u frames in %s" %
                (len(self.eval_run.manifest["captures"]), self.eval_run.path))
        except BaseException as e:
            if self.eval_run.manifest.get("status") == "running":
                failed = not isinstance(e, (TestAborted, MicroscopeStop))
                self.eval_run.manifest["failure"] = str(e) or type(e).__name__
                self.eval_run.finish("failed" if failed else "aborted",
                                     seconds=time.time() - self.tstart)
                self.eval_run.log("%s: %s" % (type(e).__name__, e))
            raise

    def stop_cleanup(self):
        # The STOP path must never issue a return move.
        self.cleanup()

    def cleanup(self):
        self._restore_auto_exposure()
        if self.eval_run is not None and self.eval_run.manifest.get(
                "status") == "running":
            self.eval_run.finish("aborted")

    def _stationary(self):
        """One ascending stack at the current XY, independent of taught points."""
        here = self._xyz()
        if not self.config["comprehensive"]:
            self.origin = here
            self.z0 = here["z"]
        cap, arr = self._frame()
        self.eval_run.add_capture("reference",
                                  captured=cap,
                                  step="reference",
                                  pos=here)
        self._frames_done += 1
        roi = lattice.find_roi(arr, self._objective_config().get("um_per_pixel"))
        if roi is None:
            if self.config["comprehensive"]:
                self.log_main("WARNING: crosshairs not framed, skipping stack")
                self.eval_run.set_result("stationary",dict(reason="grid not framed"))
                return
            self._fail(
                "Center and focus four complete MR400 lines per axis before starting"
            )
        cfg = self.config
        focus = here["z"]
        self.eval_run.manifest["stationary_roi"] = list(roi)
        zs = sequence.z_list(focus, cfg["z_range_um"], cfg["z_step_um"])
        samples = {}
        for j, z in enumerate(zs):
            self.check_running()
            self._progress("Stationary MR400 grid %d/%d" % (j + 1, len(zs)))
            self.move_absolute({"z": z})
            self.sleep(self.config.get("tracking_settle_s", TRACK_SETTLE_S))
            pos = self._xyz()
            dz = round((pos["z"] - focus) * 1000, 6)
            if dz in samples: self._fail("Repeated Z position")
            for attempt in range(cfg["stationary_attempts"]):
                self.check_running()
                frames = [self._frame() for _ in range(3)]
                result = lattice.burst(
                    [lattice.measure(arr, roi) for _, arr in frames],
                    cfg["motion_limit_px"])
                quality = {
                    k: result[k]
                    for k in ("reason", "span_px", "relative_span")
                    if k in result
                }
                for i, (cap, _) in enumerate(frames):
                    self.eval_run.add_capture("stationary_%03d_%d_%d" %
                                              (j, attempt, i),
                                              captured=cap,
                                              step="stationary",
                                              roi=list(roi),
                                              pos=pos,
                                              dz_um=dz,
                                              attempt=attempt,
                                              sample=j,
                                              burst_i=i,
                                              quality=quality)
                    self._frames_done += 1
                if not result["reason"]: break
                if attempt+1 < cfg["stationary_attempts"]:
                    self._frames_total += 3
                    self.sleep(.5)
            samples[dz] = result
        summary = lattice.summarize(samples, len(zs))
        self.eval_run.set_result("stationary", summary)
        self._metric(dict(summary, type="stationary"))
        self.move_absolute({"z": focus})
        if summary["reason"]:
            if self.config["comprehensive"]:
                self.log_main("WARNING: crosshairs: " + summary["reason"])
                return
            self._fail(summary["reason"])
        self.log_main(
            "Stationary focus offset %+.2f um, range %.2f um, residual RMS %.2f um"
            % (summary["focus_um"], summary["range_um"],
               summary["residual_rms_um"]))

    def _setup(self, primary, objcfg):
        pos = self.positions[primary]
        move = {"x": pos["x"], "y": pos["y"]}
        if pos.get("z") is not None and not self.config["dot_mode"]:
            move["z"] = pos["z"]
        self.origin = self._xyz()
        self.eval_run.manifest["origin"] = self.origin
        self._progress("Moving to %s" % primary)
        self.move_absolute(move)
        if self.config["dot_mode"]:
            self._check_dot(primary, objcfg)
        if self.autofocus_enabled:
            if objcfg.get("na"):
                self._progress("Autofocus")
                self.autofocus()
            else:
                self.log("Objective has no NA: autofocus skipped, using the "
                         "current Z")
        here = self._xyz()
        if "z" not in here:
            self._fail("Microscope has no Z axis")
        self.z0 = here["z"]
        self.eval_run.manifest["z0"] = self.z0
        self.eval_run.manifest["start"] = here
        self.eval_run.save()
        self.log("Reference focus z0 = %0.4f mm" % self.z0)

    def _check_dot(self, primary, objcfg):
        """Catch stale objective or slide selections before autofocus/probes."""
        target = cal_target.get_target(self.target)
        diameter = target.diameters.get(primary) if target else None
        if not diameter:
            self._fail("Choose a fiducial with a known diameter")
        _, arr = self._frame()
        dot = fiducial.locate(arr)
        if not dot:
            self._fail("Center a complete bright dot and focus by hand")
        expected = diameter * arr.shape[1] / float(objcfg["x_view"])
        measured = dot["diameter_px"]
        if not .65 * expected <= measured <= 1.5 * expected:
            self._fail("Dot %.0f px, expected %.0f px. Check the selected "
                       "objective, pixel scale and fiducial." %
                       (measured, expected))
        self._illumination = field.illumination(arr, dot)
        if self._illumination:
            self.eval_run.set_result("illumination", self._illumination)
        if measured < 80:
            self.log_main(
                "WARNING: dot too small for circular MTF. Use the larger fiducial."
            )
        clipped = diagnostics.clipped_fraction(arr, dot)
        if clipped is not None and clipped > .001:
            self.log_main(
                "WARNING: saturated pixels. Check exposure before comparing MTF."
            )
        self.eval_run.set_result(
            "dot_check", dict(expected_px=expected, measured_px=measured,
                              clipped_dot_fraction=clipped))

    def _capture(self, basename, step, roi=None, score_center=False, **tags):
        """
        Full frame capture: saved, scored, recorded. Returns (rec, arr)
        Scored over roi, or the center third with score_center
        """
        cap, arr = self._frame()
        pos = self._xyz()
        score_roi = roi
        if score_center and roi is None and (not self.config["dot_mode"] or step == "scale"):
            score_roi = analysis.center_roi(arr.shape[1], arr.shape[0],
                                            CENTER_SCORE_FRACTION)
        raw, norm = analysis.focus_score(arr, score_roi)
        rec = self.eval_run.add_capture(
            basename,
            captured=cap,
            step=step,
            pos=pos,
            dz=(pos.get("z", 0.0) - self.z0) if self.z0 is not None else 0,
            exposure=self._exposure(),
            roi=list(roi) if roi else None,
            focus_score=raw,
            focus_score_norm=norm,
            **tags)
        self._frames_done += 1
        self._metric({"type": "frame", "rec": rec})
        return rec, arr

    def _exposure(self):
        try:
            return self.imager_get_exposure()
        except Exception:
            return None

    def _step_center(self):
        n = self.config["center_n"]
        for i in range(n):
            self._progress("Center frame %u / %u" % (i + 1, n))
            rec, _arr = self._capture("center_%02u" % i,
                                      "center",
                                      score_center=True,
                                      target=self.config["primary"],
                                      field=[0.0, 0.0],
                                      index=i)
            self.log("center %u: focus %0.4g" % (i, rec["focus_score_norm"]))

    def _step_targets(self, primary):
        t = cal_target.get_target(self.target)
        points = [p for p, _l in t.points] if t else list(self.positions)
        for point in points:
            if point == primary:
                continue
            pos = self.positions.get(point) or {}
            if pos.get("x") is None or pos.get("y") is None:
                self.log("%s: no position, skipped" % point)
                continue
            self._progress("Target %s" % point)
            move = {"x": pos["x"], "y": pos["y"]}
            self.move_absolute(move)
            if self.autofocus_enabled and self._objective_config().get("na"):
                self.autofocus()
            rec, _arr = self._capture("target_%s" % point,
                                      "targets",
                                      score_center=True,
                                      target=point,
                                      field=[0.0, 0.0])
            self.log("%s: z %0.4f focus %0.4g" %
                     (point, rec["pos"].get("z", 0), rec["focus_score_norm"]))
        self.log("Returning to %s" % primary)
        self.move_absolute({
            "x": self.positions[primary]["x"],
            "y": self.positions[primary]["y"],
            "z": self.z0,
        })

    def _learn_sign(self, axis, f, measured_px, size):
        """Image direction of a positive stage move from a located feature"""
        if self._sign[axis] is not None or abs(f) < 0.2:
            return
        offset = measured_px - size / 2.0
        if abs(offset) < size * 0.05:
            return
        self._sign[axis] = 1 if (offset > 0) == (f > 0) else -1
        self.eval_run.manifest.setdefault("field",
                                          {})["image_d%s_per_stage_d%s" %
                                              (axis, axis)] = self._sign[axis]
        self.log(
            "Stage +%s moves the feature %s in the image" %
            (axis, "right / down" if self._sign[axis] > 0 else "left / up"))

    def _probe_signs(self, start, x_view, y_view):
        """
        Stage to image direction from a small move on each axis so the grid
        positions land where the manifest says. Nothing is saved
        """
        self._progress("Probing stage direction")
        for axis, view in (("x", x_view), ("y", y_view)):
            f = sequence.PROBE_FIELD
            move = {"x": start["x"], "y": start["y"], "z": self.z0}
            move[axis] += f * view / 2.0
            self.move_absolute(move)
            _cap, arr = self._frame()
            w, h = self._wh
            px, py, contrast = analysis.locate_feature(arr)
            if contrast < 2 * analysis.CLEAR_CONTRAST:
                self.log("WARNING: direction probe %s: feature not found "
                         "(contrast %0.3f)" % (axis, contrast))
                continue
            self._learn_sign(axis, f, px if axis == "x" else py,
                             w if axis == "x" else h)
        self.move_absolute({"x": start["x"], "y": start["y"], "z": self.z0})

    def _stable_probe(self):
        """After motion require two quiet triplets at the same position."""
        self.sleep(self.config.get("tracking_settle_s", TRACK_SETTLE_S))
        previous = None
        limit = self.config["motion_limit_px"]
        for attempt in range(5):
            dots = []
            for _ in range(3):
                self.check_running()
                dots.append(fiducial.locate(self._frame()[1]))
            quality = fiducial.motion_check(dots, limit)
            if not quality["reason"]:
                if not attempt or (previous and not fiducial.motion_check(
                        previous + dots, limit)["reason"]):
                    return {
                        k: float(np.median([d[k] for d in dots]))
                        for k in ("x", "y", "diameter_px")
                    }
                previous = dots
                self.log("Dot probe: confirming stability")
            else:
                previous = None
                self.log("Dot probe: %s" % quality["reason"])
                if quality["reason"] == "dot lost" and attempt:
                    break
            if attempt < 4:
                self.sleep(.5)
        self._fail("Need one stable, complete bright dot. Check position, "
                   "focus, illumination and objective selection.")

    def _dot_probe(self, start, x_view, y_view):
        """Measure signed stage response locally. Don't write calibration."""
        detect = self._stable_probe
        dot = detect()
        w, h = self._wh
        r = dot["diameter_px"] / 2
        scales = {}
        offsets = {}
        for axis, size, view in (("x", w, x_view), ("y", h, y_view)):
            margin = min(dot[axis], size - dot[axis]) - r
            pixels = min(.15 * size, margin * .65)
            if pixels < .04 * size:
                self._fail("Center the fiducial more closely before probing")
            move = {k: start[k] for k in ("x", "y")}
            move[axis] += pixels * view / size
            self.move_absolute(move)
            found = detect()
            delta = found[axis] - dot[axis]
            if not .65 * pixels <= abs(delta) <= 1.5 * pixels:
                self._fail(
                    "Unexpected %s probe response. Check active objective "
                    "and stage motion." % axis)
            self._sign[axis] = 1 if delta > 0 else -1
            scale = (move[axis] - start[axis]) / delta
            scales[axis] = abs(scale) * 1000
            offsets[axis] = scale * (size / 2 - dot[axis])
        center = {k: start[k] + offsets[k] for k in offsets}
        self.move_absolute(center)
        check = detect()
        if any(
                abs(check[a] - n / 2) > .1 * n
                for a, n in (("x", w), ("y", h))):
            self._fail(
                "Dot still off center after correction. Check XY positioning.")
        extent = min(1 - 2 * (r + abs(check[a] - n / 2)) / n - .06
                     for a, n in (("x", w), ("y", h)))
        offset = np.hypot(check["x"] - w / 2, check["y"] - h / 2)
        extent = min(extent, field.safe_extent(self._illumination, r, offset))
        if extent < .1:
            self._fail("Not enough field around the dot. Use the smaller dot.")
        extent = min(extent, self.config["grid_extent"])
        self.eval_run.manifest["field"] = dict(
            image_dx_per_stage_dx=self._sign["x"],
            image_dy_per_stage_dy=self._sign["y"],
            probe_um_per_pixel=scales,
            center=center,
            grid_extent=extent)
        self.eval_run.save()
        self.log_main("Dot probe: X %.4g, Y %.4g um/px, grid extent %.2f" %
                      (scales["x"], scales["y"], extent))
        return center, w * scales["x"] / 1000, h * scales["y"] / 1000, extent

    def _dot_burst(self, name, step, roi, **tags):
        """Save each triplet. Only a stable representative enters analysis."""
        self.sleep(self.config.get("tracking_settle_s", TRACK_SETTLE_S))
        attempt = 0
        while True:
            self.check_running()
            delay = min(3., .5 * attempt)
            if attempt >= 2:
                if self._stability_left <= delay:
                    for failed in self.eval_run.manifest["captures"][-3:]:
                        failed["exhausted"] = True
                    self.eval_run.save()
                    self.log_main("%s: stability retries exhausted" % name)
                    return None
                self._progress("%s: waiting for stability (%.1f s left)" %
                               (name, self._stability_left))
            start = time.monotonic()
            if attempt:
                self.sleep(delay)
                self._frames_total += 3
            chosen = self._dot_triplet(name, step, roi, attempt, tags)
            if attempt >= 2:
                # Charge extra waits, imaging and disk writes to this visit.
                elapsed = max(delay, time.monotonic() - start)
                self._stability_left = max(0., self._stability_left - elapsed)
            if chosen:
                return chosen
            attempt += 1

    def _dot_triplet(self, name, step, roi, attempt, tags):
        frames = []
        dots = []
        scores = []
        pos = self._xyz()
        for i in range(3):
            self.check_running()
            cap, arr = self._frame()
            dot = fiducial.locate(arr)
            if roi is not None and dot:
                x, y, w, h = roi
                r = dot["diameter_px"] / 2
                if min(dot["x"] - x, x + w - dot["x"], dot["y"] - y,
                       y + h - dot["y"]) < r + 2:
                    dot = None
            dots.append(dot)
            raw, norm = analysis.focus_score(arr, roi)
            scores.append(norm)
            frames.append((cap, arr, raw))
        quality = fiducial.select(dots, scores,
                                  self.config["motion_limit_px"])
        chosen = None
        for i, (cap, arr, raw) in enumerate(frames):
            selected = i == quality["index"]
            dot = dots[i]
            save = dict(captured=cap)
            # Auto calibration keeps the exact native pixels used to
            # score each plane. Fixed frames still cover the full field.
            if (roi and self.config["sweep_crop"] < 1 and
                    (not self.config["unprocessed"] or
                     self.config.get("store_sweep_roi"))):
                save = dict(array=analysis.crop(arr, roi),
                            crop_origin=list(roi[:2]))
            rec = self.eval_run.add_capture(
                "%s_a%d_f%d" % (name, attempt, i),
                **save,
                step=step if selected else "burst",
                source_step=step,
                attempt=attempt,
                exhausted=False,
                burst_i=i,
                quality=quality,
                pos=pos,
                dz=pos["z"] - self.z0,
                exposure=self._exposure(),
                roi=list(roi) if roi else None,
                focus_score=raw,
                focus_score_norm=scores[i],
                dot=dot,
                feature_px=[dot["x"], dot["y"]] if dot else None,
                **tags)
            if selected:
                chosen = rec
            self._frames_done += 1
        if not chosen:
            self.log("WARNING: %s %s" % (name, quality["reason"]))
        return chosen

    def _grid_site(self, key, step, site, offset, zs):
        """One fixed exposure and one ascending sweep at the current XY."""
        config = self.config
        tracked = config["dot_mode"]
        step_mm = config["z_step_um"] / 1000.0
        ix, iy, fx, fy = site
        if tracked:
            rec = self._dot_burst("grid_%s_fixed" % key,
                                  step,
                                  None,
                                  target=config["primary"],
                                  field=[fx, fy],
                                  grid=[ix, iy],
                                  offset_mm=offset)
            if not rec:
                self.log_main("WARNING: %s lost or moving" % key)
                self._frames_total -= 3 * len(zs)
                return dict(grid=[ix, iy],
                            field=[fx, fy],
                            best_dz_um=None,
                            excluded=len(zs),
                            issue="no stable fixed frame")
            feature = rec["feature_px"]
            px, py = feature
            w, h = self._wh
            fraction = max(
                config["sweep_crop"],
                min(1, (rec["dot"]["diameter_px"] + 48) / min(w, h)))
            roi = sequence.crop_rect(px, py, w, h, fraction)
        else:
            _cap, arr = self._frame()
            w, h = self._wh
            px, py, contrast = analysis.locate_feature(arr)
            if contrast < 2 * analysis.CLEAR_CONTRAST:
                self.log("WARNING: %s: feature not found (contrast %0.3f), "
                         "using the expected position" % (key, contrast))
                px, py = sequence.expected_feature_px(fx, fy, w, h)
                feature = None
            else:
                feature = [px, py]
                self._learn_sign("x", fx, px, w)
                self._learn_sign("y", fy, py, h)
            roi = sequence.crop_rect(px, py, w, h, config["sweep_crop"])
            rec, _arr = self._capture("grid_%s_fixed" % key,
                                      "grid",
                                      roi=roi,
                                      target=config["primary"],
                                      field=[fx, fy],
                                      grid=[ix, iy],
                                      feature_px=feature,
                                      offset_mm=offset)
        self.log("grid %s (%+0.2f, %+0.2f): feature at (%u, %u) focus "
                 "%0.4g" % (key, fx, fy, px, py, rec["focus_score_norm"]))

        # Z sweep, all moves upward
        self.move_absolute({"z": zs[0] - SWEEP_PREMOVE_STEPS * step_mm})
        dzs = []
        scores = []
        indices = []
        for zi, z in enumerate(zs):
            self._progress("Grid %s: Z sweep %u / %u" % (key, zi + 1, len(zs)))
            self.move_absolute({"z": z})
            tags = dict(sweep=True,
                        sweep_i=zi,
                        target=config["primary"],
                        field=[fx, fy],
                        grid=[ix, iy])
            name = "grid_%s_z%02u" % (key, zi)
            if tracked:
                rec = self._dot_burst(name, step, roi, **tags)
                if not rec:
                    continue
                dz, norm = rec["dz"], rec["focus_score_norm"]
            else:
                cap, arr = self._frame()
                pos = self._xyz()
                dz = pos.get("z", z) - self.z0
                sub = analysis.crop(arr, roi)
                raw, norm = analysis.focus_score(sub)
                save = dict(
                    captured=cap) if config["unprocessed"] or config["sweep_crop"] >= 1 else dict(
                        array=sub, crop_origin=list(roi[:2]))
                self.eval_run.add_capture(name,
                                          **save,
                                          step=step,
                                          pos=pos,
                                          dz=dz,
                                          exposure=self._exposure(),
                                          roi=list(roi),
                                          focus_score=raw,
                                          focus_score_norm=norm,
                                          **tags)
                self._frames_done += 1
            dzs.append(dz * 1000.0)
            scores.append(norm)
            indices.append(zi)
        curve = analysis.focus_curve(dzs, scores)
        result = {
            "grid": [ix, iy],
            "field": [fx, fy],
            "feature_px": feature,
            "best_dz_um": curve["best_z"],
            "width_um": curve["width"],
            "peak": curve["peak"],
            "clipped": curve["clipped"],
        }
        result["excluded"] = len(zs) - len(scores)
        if tracked:
            fiducial.check_sweep(curve, dzs, scores, indices, len(zs))
            if curve.get("issue"):
                result.update(issue=curve["issue"], best_dz_um=None, width_um=None)
            elif curve.get("width_issue"):
                result["width_issue"] = curve["width_issue"]
                self.log_main("%s: focus retained without width. Check Z range and stability." % key)
        return result

    def _step_grid(self, objcfg):
        config = self.config
        x_view = float(objcfg["x_view"])
        y_view = float(objcfg["y_view"])
        start = self.positions[config["primary"]]
        zs = sequence.z_list(self.z0, config["z_range_um"],
                             config["z_step_um"])
        tracked = config["dot_mode"]
        if tracked and config["grid_n"] > 1:
            start, x_view, y_view, extent = self._dot_probe(
                start, x_view, y_view)
            config = dict(config, grid_extent=extent)
        elif config["grid_n"] > 1:
            self._probe_signs(start, x_view, y_view)
        results = {}
        retries = {}
        grid = sequence.visits(config)
        for visit, (ix, iy, fx, fy) in enumerate(grid):
            self.check_running()
            key = "x%uy%u" % (ix, iy)
            repeat = tracked and visit == len(grid) - 1
            step = "center_repeat" if repeat else "grid"
            if repeat:
                key = "repeat"
            dx, dy = sequence.stage_offset_mm(fx, fy, x_view, y_view)
            # Unknown (feature not found): stage +x moves the feature left
            # in the image of an unflipped camera
            sx = self._sign["x"] or -1
            sy = self._sign["y"] or -1
            self._progress("Grid %s: fixed focus frame" % key)
            self.move_absolute({
                "x": start["x"] + sx * dx,
                "y": start["y"] + sy * dy,
                "z": self.z0
            })
            site = (ix, iy, fx, fy)
            offset = [sx * dx, sy * dy]
            first = len(self.eval_run.manifest["captures"])
            self._stability_left = config["stability_timeout_s"]
            result = self._grid_site(key, step, site, offset, zs)
            reason = result.get("issue") or result.get("width_issue")
            if reason and config["retry_sweeps"]:
                self.log_main("%s: %s. Settling and reacquiring once" %
                              (key, reason))
                captures = self.eval_run.manifest["captures"]
                boundary = len(captures)
                self._frames_total += 3 * (1 + len(zs))
                self.move_absolute({"z": self.z0})
                self.sleep(1.)
                retry = self._grid_site(key + "_retry", step, site, offset, zs)
                # Never pool samples across passes. Prefer the first supported
                # peak unless a repeat also supplies the missing width.
                if result.get("width_issue") and retry.get("width_um") is None:
                    discard = captures[boundary:]
                    retries[key] = retry
                    result["retained_first"] = True
                else:
                    discard = captures[first:boundary]
                    retries[key] = result
                    result = retry
                    result["reacquired"] = True
                for rec in discard:
                    if rec["step"] == step:
                        rec["step"] = "superseded"
                self.eval_run.set_result("sweep_retries", retries)
            if result.get("issue"):
                self.log_main("WARNING: %s excluded: %s" %
                              (key, result["issue"]))
            if repeat:
                self.eval_run.set_result("center_repeat", result)
            else:
                results[key] = result
                self.eval_run.set_result("grid", results)
            self._metric(dict(result, type="grid", key=key))
            if result["best_dz_um"] is not None:
                self.log("grid %s: best focus %+.1f um%s" %
                         (key, result["best_dz_um"],
                          " (clipped)" if result["clipped"] else ""))
            self.move_absolute({"z": self.z0})
        summary = grid_summary(results)
        if tracked:
            end = self.eval_run.manifest["results"].get("center_repeat",
                                                        {}).get("best_dz_um")
            first = summary["center_dz_um"]
            summary["sweep_retries"] = len(retries)
            summary["missing_sites"] = len(grid) - 1 - sum(
                r["best_dz_um"] is not None for r in results.values())
            if first is not None and end is not None:
                summary["drift_um"] = end - first
                self.log_main("Return to center: focus shift %+.2f um" %
                              (end - first))
            else:
                self.log_main("WARNING: no valid center repeat comparison")
            if not results or summary["spread_um"] is None:
                self._fail(
                    "No usable grid sweeps. Check dot, focus range and stability."
                )
        self.eval_run.set_result("grid_summary", summary)
        self._metric(dict(summary, type="grid_summary"))
        if summary.get("center_vs_corners_um") is not None:
            self.log_main(
                "field curvature: corners focus %+0.1f um from the "
                "center, spread %0.1f um" %
                (summary["center_vs_corners_um"], summary["spread_um"]))
        self.move_absolute({"x": start["x"], "y": start["y"], "z": self.z0})

    def _step_clear(self, primary):
        start = self.positions[primary]
        if self.clear_pos and self.clear_pos.get(
                "x") is not None and self.clear_pos.get("y") is not None:
            move = {"x": self.clear_pos["x"], "y": self.clear_pos["y"]}
        else:
            dx, dy = self.config["clear_offset_mm"]
            move = {"x": start["x"] + dx, "y": start["y"] + dy}
        move["z"] = self.z0
        self._progress("Moving to clear glass")
        self.move_absolute(move)
        n = self.config["clear_n"]
        for i in range(n):
            self._progress("Clear frame %u / %u" % (i + 1, n))
            rec, arr = self._capture("clear_%02u" % i,
                                     "clear",
                                     target="clear",
                                     index=i)
            if i == 0:
                contrast = analysis.feature_contrast(arr)
                rec["feature_contrast"] = contrast
                self.eval_run.save()
                if contrast >= analysis.CLEAR_CONTRAST:
                    self.log_main("WARNING: clear frame has detail (contrast "
                                  "%0.3f): move the clear position off the "
                                  "slide features" % contrast)
                level = analysis.center_level(arr)
                self.eval_run.set_result("clear_center_level", level)
                self.log("clear: center level %s" %
                         ", ".join("%s %0.1f" % (k, v)
                                   for k, v in sorted(level.items())))
        self.move_absolute({"x": start["x"], "y": start["y"], "z": self.z0})

    def _return_origin(self):
        if not self.origin or self.config["stationary"]:
            return
        self._progress("Returning to the start position")
        move = dict(self.origin)
        if self.z0 is not None:
            move["z"] = self.z0
        self.move_absolute(move)


def grid_summary(results):
    """
    Center vs corner best focus from the per position results:
    {center_dz_um, corners_dz_um, center_vs_corners_um, spread_um}
    """
    center = None
    corners = []
    best = []
    for r in results.values():
        dz = r.get("best_dz_um")
        if dz is None:
            continue
        best.append(dz)
        fx, fy = r["field"]
        if fx == 0 and fy == 0:
            center = dz
        elif abs(fx) > 0 and abs(fy) > 0:
            corners.append(dz)
    ret = {
        "center_dz_um": center,
        "corners_dz_um": corners,
        "center_vs_corners_um": None,
        "spread_um": (max(best) - min(best)) if best else None,
    }
    if center is not None and corners:
        ret["center_vs_corners_um"] = sum(corners) / len(corners) - center
    return ret
