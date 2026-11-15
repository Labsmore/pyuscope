"""
The capture job (ScriptJob, Qt free): docs/objective_eval.md "Capture
sequence". Runs in its own thread against the session's hardware API
"""

import time
import traceback

import numpy as np

from uscope.microscope import MicroscopeStop
from uscope.scripting import ScriptJob, TestAborted
from uscope.cal.context import CAMERA_AUTO_EXPOSURE
from uscope.cal.dataset import microscope_meta
from uscope.cal import target as cal_target
from uscope.objective_eval import analysis, sequence
from uscope.objective_eval.run import EvalRun, run_root

# Center frames are scored over this fraction of the frame
CENTER_SCORE_FRACTION = 1.0 / 3
# Z pre-move below a sweep in steps so every sweep move goes the same way
SWEEP_PREMOVE_STEPS = 2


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
        cap = self.image_captured()
        if cap.data is not None:
            arr = np.asarray(cap.data)
        else:
            arr = np.array(cap.image)
        if self._wh is None:
            self._wh = (arr.shape[1], arr.shape[0])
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
            return self.get_objective_config() or {}
        except Exception:
            return {}

    """
    Steps
    """

    def run_job(self):
        config = self.config
        objcfg = self._objective_config()
        identity = objective_identity(self.objective, objcfg)
        primary = config["primary"]
        if primary not in self.positions or self.positions[primary].get(
                "x") is None or self.positions[primary].get("y") is None:
            self._fail("Primary target %s has no saved XY position" % primary)
        if not objcfg.get("x_view") or not objcfg.get("y_view"):
            self._fail("Objective has no field of view (x_view / y_view)")

        meta = self._imager_meta()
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
            self._hold_auto_exposure_off()
            self._setup(primary, objcfg)
            steps = config["steps"]
            if "center" in steps:
                self._step_center()
            if "targets" in steps:
                self._step_targets(primary)
            if "grid" in steps:
                self._step_grid(objcfg)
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
                self.eval_run.finish("failed" if failed else "aborted",
                                     seconds=time.time() - self.tstart)
                self.eval_run.log("%s: %s" % (type(e).__name__, e))
            raise

    def cleanup(self):
        self._restore_auto_exposure()
        if self.eval_run is not None and self.eval_run.manifest.get(
                "status") == "running":
            self.eval_run.finish("aborted")

    def _setup(self, primary, objcfg):
        pos = self.positions[primary]
        move = {"x": pos["x"], "y": pos["y"]}
        if pos.get("z") is not None:
            move["z"] = pos["z"]
        self.origin = self._xyz()
        self.eval_run.manifest["origin"] = self.origin
        self._progress("Moving to %s" % primary)
        self.move_absolute(move)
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

    def _capture(self, basename, step, roi=None, score_center=False, **tags):
        """
        Full frame capture: saved, scored, recorded. Returns (rec, arr)
        Scored over roi, or the center third with score_center
        """
        cap, arr = self._frame()
        pos = self._xyz()
        score_roi = roi
        if score_center:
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

    def _step_grid(self, objcfg):
        config = self.config
        x_view = float(objcfg["x_view"])
        y_view = float(objcfg["y_view"])
        start = self.positions[config["primary"]]
        zs = sequence.z_list(self.z0, config["z_range_um"],
                             config["z_step_um"])
        step_mm = config["z_step_um"] / 1000.0
        grid = sequence.grid_positions(config["grid_n"], config["grid_extent"])
        if config["grid_n"] > 1:
            self._probe_signs(start, x_view, y_view)
        results = {}
        for ix, iy, fx, fy in grid:
            self.check_running()
            key = "x%uy%u" % (ix, iy)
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
                                      offset_mm=[sx * dx, sy * dy])
            self.log("grid %s (%+0.2f, %+0.2f): feature at (%u, %u) focus "
                     "%0.4g" % (key, fx, fy, px, py, rec["focus_score_norm"]))

            # Z sweep, all moves upward
            self.move_absolute({"z": zs[0] - SWEEP_PREMOVE_STEPS * step_mm})
            dzs = []
            scores = []
            for zi, z in enumerate(zs):
                self._progress("Grid %s: Z sweep %u / %u" %
                               (key, zi + 1, len(zs)))
                self.move_absolute({"z": z})
                cap, arr = self._frame()
                pos = self._xyz()
                dz = pos.get("z", z) - self.z0
                sub = analysis.crop(arr, roi)
                raw, norm = analysis.focus_score(sub)
                if config["sweep_crop"] >= 1.0:
                    self.eval_run.add_capture("grid_%s_z%02u" % (key, zi),
                                              captured=cap,
                                              step="grid",
                                              sweep=True,
                                              sweep_i=zi,
                                              pos=pos,
                                              dz=dz,
                                              exposure=self._exposure(),
                                              roi=list(roi),
                                              target=config["primary"],
                                              field=[fx, fy],
                                              grid=[ix, iy],
                                              focus_score=raw,
                                              focus_score_norm=norm)
                else:
                    self.eval_run.add_capture("grid_%s_z%02u" % (key, zi),
                                              array=sub,
                                              step="grid",
                                              sweep=True,
                                              sweep_i=zi,
                                              pos=pos,
                                              dz=dz,
                                              exposure=self._exposure(),
                                              roi=list(roi),
                                              crop_origin=[roi[0], roi[1]],
                                              target=config["primary"],
                                              field=[fx, fy],
                                              grid=[ix, iy],
                                              focus_score=raw,
                                              focus_score_norm=norm)
                self._frames_done += 1
                dzs.append(dz * 1000.0)
                scores.append(norm)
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
            results[key] = result
            self.eval_run.set_result("grid", results)
            self._metric(dict(result, type="grid", key=key))
            self.log(
                "grid %s: best focus %+0.1f um, width %s um%s" %
                (key, curve["best_z"]
                 or 0.0, "%0.1f" % curve["width"] if curve["width"] else "?",
                 " (CLIPPED: widen the Z range)" if curve["clipped"] else ""))
            self.move_absolute({"z": self.z0})
        summary = grid_summary(results)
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
        if not self.origin:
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
