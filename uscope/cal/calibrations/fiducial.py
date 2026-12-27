"""
Fiducial check: verify the tracking target before the fiducial based
calibrations (imager scale, XY backlash, XY repeatability)

Target (option "track"):
  fiducial: bright dot on a dark background (default)
  features: stage / sample texture, when no fiducial is available or to
    check against the raw stage

Optionally sets exposure for the target, centers the dot (backlash
compensated stage moves, verified) and autofocuses on it. Nothing is applied
to the calibration store
"""

import os

import cv2
import numpy as np

from uscope.cal.analysis import features as feat
from uscope.cal.analysis import fiducial as fid
from uscope.cal.analysis import track
from uscope.cal.base import CalOption, Calibration, Check, Quality, Result, ScopeKind

TARGET_HINT = ("White dot on a black background, about 1/6 to 1/3 of the "
               "image width, centered in view")
FEATURES_HINT = ("Textured area (stage surface, sample) with fine detail "
                 "across the whole view and no regular pattern")
# Frame to frame shift of a static target
JITTER_WARN_PX = 0.5
# Centering: probe moves (fraction of the field of view) measure how the
# stage moves the image, then up to this many corrections
CENTER_PROBE_FRAC = 0.05
CENTER_MAX_ITER = 4


def _analyze_image(im, mode):
    if mode == track.FEATURES:
        return feat.analyze_image(im)
    return fid.analyze_image(im)


def fiducial_preflight(ctx, mode=track.FIDUCIAL):
    """
    Preflight check for calibrations that track the fiducial / features
    Without a live image (GUI preflight) recommend running the Fiducial check
    """
    if not ctx.can_image():
        return Check(
            "Fiducial", False,
            "Not checked here. Run Fiducial check first: it verifies "
            "the target and can set exposure / focus",
            blocking=False)
    try:
        metrics = _analyze_image(ctx.image(), mode)
    except Exception as e:
        return Check("Fiducial", False, str(e))
    if metrics["ok"]:
        if mode == track.FEATURES:
            hint = "texture %0.1f, coverage %0.0f%%" % (
                metrics["texture"], metrics["coverage"] * 100)
        else:
            hint = "dot %0.0f, background %0.0f, centroid %0.1f, %0.1f" % (
                metrics["dot_level"], metrics["bg_level"],
                *metrics["centroid"])
        return Check("Fiducial", True, hint)
    fatal = [i for i in metrics["issues"] if i.fatal]
    return Check("Fiducial", False,
                 "%s. Run Fiducial check for details" % fatal[0].text)


def _clamp(v, rng):
    if rng is None:
        return max(1, v)
    return max(rng[0], min(rng[1], v))


class FiducialCal(Calibration):
    name = "fiducial"
    title = "Fiducial check"
    description = ("Set up and verify the target used by imager scale and "
                   "XY backlash / repeatability: a fiducial dot (contrast, "
                   "size, focus; optionally moves the stage to center it) "
                   "or stage features (texture, "
                   "exposure, no repeating pattern). A 20x objective is "
                   "generally recommended.")
    scope_kind = ScopeKind.UNIT
    needs_fiducial = True
    select_target = True
    evaluate_only = True
    options = (
        CalOption(
            "auto_exposure", "Exposure", True,
            "Fiducial: set exposure so the dot is (just) saturated and the "
            "background stays dark. Stage features: expose bright but not "
            "clipped. Turns off the camera's auto exposure"),
        CalOption(
            "center", "Center", True,
            "Fiducial: move the stage so the dot is in the center of the "
            "image (backlash compensated), then verify it"),
        CalOption("autofocus", "Focus", True,
                  "Autofocus on the target before checking (needs Z)"),
    )

    def estimate_seconds(self, ctx, quality=Quality.QUICK):
        return 10 if quality == Quality.QUICK else 30

    def preflight(self, ctx):
        mode = track.ctx_mode(ctx, self.name)
        checks = [
            Check("Target", True,
                  FEATURES_HINT if mode == track.FEATURES else TARGET_HINT,
                  blocking=False)
        ]
        obj = ctx.objective_config()
        checks.append(
            Check("Objective selected", bool(obj),
                  obj.get("name") if obj else
                  "Select an objective (needed by the dependent calibrations)",
                  blocking=False))
        if self.option(ctx, "autofocus") and not ctx.has_z():
            checks.append(
                Check("Z axis", False, "Autofocus selected but no Z axis",
                      blocking=False))
        if ctx.can_image():
            checks.append(fiducial_preflight(ctx, mode))
        return checks

    def _settled_image(self, ctx):
        ctx.wait_imaging_ok()
        ctx.sleep(0.3)
        # The frame in flight may predate the last setting change
        ctx.image()
        return ctx.image()

    def _manual_exposure(self, ctx):
        """Current exposure with camera auto exposure off, None if no control"""
        exp = ctx.exposure()
        if exp is None:
            if ctx.get_auto_exposure() is not None:
                ctx.log("Camera has no manual exposure: using its auto "
                        "exposure (the target may be blown out)")
                ctx.set_auto_exposure(True)
                ctx.sleep(2.0)
            else:
                ctx.log("Camera has no exposure control: skipping")
            return None
        if ctx.get_auto_exposure():
            ctx.log("Turning off camera auto exposure")
            ctx.set_auto_exposure(False)
        return exp

    def auto_expose(self, ctx, max_iter=8):
        """Keep the field dark and choose a measured, usable exposure."""
        exp = self._manual_exposure(ctx)
        if exp is None:
            return None
        start = exp
        rng = ctx.exposure_range()
        seen = set()
        best = None
        for i in range(max_iter):
            ctx.check_running()
            dot, bg, peak = fid.dot_levels(self._settled_image(ctx))
            ctx.log("  exposure %s: dot %s, background %0.0f" %
                    (exp, "-" if dot is None else "%0.0f" % dot, bg))
            seen.add(exp)
            # A saturated field must always drive exposure DOWN, even
            # when the dot cannot be distinguished from the background.
            limit = .9 * fid.BG_MAX / max(bg, 1.)
            if bg > fid.BG_MAX:
                factor = max(.25, limit)
            else:
                if dot is not None and dot >= fid.DOT_MIN:
                    best = exp
                    if dot >= fid.DOT_SATURATED or limit < 1.10:
                        return exp
                if dot is None and peak - bg < 8 and exp >= start * 4:
                    break
                factor = min(4., limit, fid.DOT_TARGET / max(peak, 1.))
                if dot is None and factor < 1:
                    break
            new = int(round(_clamp(exp * factor, rng)))
            if new in seen or i + 1 == max_iter:
                break
            ctx.set_exposure(new)
            exp = new
        chosen = best if best is not None else start
        if exp != chosen:
            ctx.set_exposure(chosen)
        if best is None:
            ctx.log("No usable dot exposure. Restored %s. Check illumination "
                    "and target contrast." % start)
        return best

    def auto_expose_features(self, ctx, max_iter=8):
        """
        Adjust exposure so the bright end of the image sits just below
        clipping. Returns the final exposure or None
        """
        exp = self._manual_exposure(ctx)
        if exp is None:
            return None
        rng = ctx.exposure_range()
        for i in range(max_iter):
            ctx.check_running()
            p99, sat = feat.levels(self._settled_image(ctx))
            ctx.log("  exposure %s: 99th percentile %0.0f, saturated %0.1f%%" %
                    (exp, p99, sat * 100))
            if sat > feat.SATURATED_WARN:
                factor = 0.6
            elif abs(p99 - feat.LEVEL_TARGET) <= 0.1 * feat.LEVEL_TARGET:
                break
            else:
                factor = min(4.0,
                             max(0.25, feat.LEVEL_TARGET / max(p99, 1.0)))
            new = int(round(_clamp(exp * factor, rng)))
            if new == exp:
                ctx.log("  exposure limit reached")
                break
            ctx.set_exposure(new)
            exp = new
        else:
            ctx.log("  exposure did not converge")
        return exp

    def _dot(self, ctx):
        """Dot metrics of a settled image, None if no usable dot"""
        m = fid.analyze_image(self._settled_image(ctx))
        if "centroid" not in m or any(i.name == "in_frame"
                                      for i in m["issues"]):
            return None
        return m

    def _log_offset(self, ctx, what, m):
        dx, dy = m["center_offset_px"]
        ctx.log("  %s: dot offset %+0.1f, %+0.1f px (%0.1f%% of width)" %
                (what, dx, dy, m["center_offset_frac"] * 100))

    def _probe(self, ctx, base, axis, step):
        """
        Move axis from base by +step (else -step if the dot leaves the view)
        Returns (stage delta mm, dot metrics) or (None, None)
        """
        for sign in (+1, -1):
            ctx.check_running()
            ctx.move_absolute({axis: base[axis] + sign * step})
            ctx.wait_xy_sleep()
            m = self._dot(ctx)
            if m is not None:
                self._log_offset(ctx, "probe %s %+0.4f mm" % (axis, sign * step),
                                 m)
                return sign * step, m
        return None, None

    def center(self, ctx):
        """
        Move the stage so the dot is in the center of the image
        Moves are absolute with backlash compensation on, so every axis
        finishes approaching from the same side as the calibrations will
        Returns a summary dict (also saved in the manifest)
        """
        ret = {"ok": False}
        start = ctx.pos()

        def fail(message):
            ctx.log("Centering failed: " + message)
            ret["message"] = message
            # Don't leave the stage at a probe position
            ctx.move_absolute({axis: start[axis] for axis in "xy"})
            return ret

        ctx.backlash_enable()
        comp = ctx.backlash_compensation()
        ret["backlash_compensation"] = comp
        if not any(comp.get(axis) for axis in "xy"):
            ctx.log("WARNING: no XY backlash compensation configured: the "
                    "final position may be off by the backlash")

        obj = ctx.objective_config() or {}
        fov_mm = obj.get("x_view")
        if not fov_mm:
            return fail("field of view unknown (select an objective)")
        step = fov_mm * CENTER_PROBE_FRAC

        # The start may not have been reached from the compensated side:
        # move off and back so the probes measure true stage motion
        ctx.move_absolute({axis: start[axis] - step for axis in "xy"})
        ctx.move_absolute({axis: start[axis] for axis in "xy"})
        ctx.wait_xy_sleep()
        m = self._dot(ctx)
        if m is None:
            return fail("no dot fully in view")
        self._log_offset(ctx, "start", m)
        w = m["width"]
        ret["start_offset_frac"] = m["center_offset_frac"]
        # Probes measure image pixels per stage mm (handles any camera
        # rotation / flip), so the scale doesn't need to be calibrated
        prev = np.array(m["center_offset_px"])
        jac = np.zeros((2, 2))
        base = dict(start)
        for col, axis in enumerate("xy"):
            delta, m = self._probe(ctx, base, axis, step)
            if delta is None:
                return fail("dot lost during %s probe move" % axis)
            cur = np.array(m["center_offset_px"])
            jac[:, col] = (cur - prev) / delta
            prev = cur
            base[axis] += delta
        px_per_mm = np.sqrt(abs(np.linalg.det(jac)))
        if px_per_mm < 0.2 * w / fov_mm:
            return fail("the dot barely moves with the stage (%0.0f px/mm, "
                        "expected ~%0.0f)" % (px_per_mm, w / fov_mm))
        ctx.log("  image moves %0.0f px/mm (~%0.3f um/pixel)" %
                (px_per_mm, 1000.0 / px_per_mm))
        jac_inv = np.linalg.inv(jac)

        pos = base
        for i in range(CENTER_MAX_ITER):
            if m["center_offset_frac"] <= fid.CENTER_TOL / 2:
                break
            move = -jac_inv @ np.array(m["center_offset_px"])
            if max(abs(move)) > fov_mm:
                return fail("correction %0.3f, %0.3f mm is larger than the "
                            "field of view" % tuple(move))
            pos = {"x": pos["x"] + move[0], "y": pos["y"] + move[1]}
            ctx.check_running()
            ctx.move_absolute(pos)
            ctx.wait_xy_sleep()
            m = self._dot(ctx)
            if m is None:
                return fail("dot lost after centering move")
            self._log_offset(ctx, "move %u" % (i + 1), m)

        # Verify from a fresh image at the final position
        m = self._dot(ctx)
        if m is None:
            return fail("dot lost after centering")
        self._log_offset(ctx, "verify", m)
        ret["offset_px"] = list(m["center_offset_px"])
        ret["offset_frac"] = m["center_offset_frac"]
        ret["px_per_mm"] = float(px_per_mm)
        ret["moved_mm"] = {
            axis: ctx.pos()[axis] - start[axis]
            for axis in "xy"
        }
        if m["center_offset_frac"] > fid.CENTER_TOL:
            return fail("dot still %0.1f%% of the width from center" %
                        (m["center_offset_frac"] * 100))
        ret["ok"] = True
        ret["message"] = "centered to %0.1f%% of the width" % (
            m["center_offset_frac"] * 100)
        ctx.log("Centering: " + ret["message"])
        return ret

    def collect(self, ctx, ds, quality=Quality.QUICK):
        opts = self.option_values(ctx)
        if not opts["auto_exposure"] or track.ctx_mode(ctx, self.name) != track.FIDUCIAL:
            return self._collect(ctx, ds, quality, opts)
        start = ctx.exposure()
        auto = ctx.get_auto_exposure()
        completed = False
        try:
            self._collect(ctx, ds, quality, opts)
            completed = not ds.manifest.get("exposure_failed")
        finally:
            if not completed:
                if start is not None:
                    ctx.set_exposure(start)
                if auto is not None:
                    ctx.set_auto_exposure(auto)

    def _collect(self, ctx, ds, quality, opts):
        mode = track.ctx_mode(ctx, self.name)
        expose = (self.auto_expose_features
                  if mode == track.FEATURES else self.auto_expose)
        n = 3 if quality == Quality.QUICK else 10
        ds.manifest["params"] = {
            "n_images": n,
            "options": opts,
            track.OPTION: mode,
        }
        ds.manifest["objective"] = ctx.objective_config()
        ds.manifest["exposure_start"] = ctx.exposure()
        ds.save_manifest()

        if opts["auto_exposure"]:
            ctx.progress(0.1, "Auto exposure")
            tuned = expose(ctx)
            if (mode == track.FIDUCIAL and tuned is None and
                    ds.manifest["exposure_start"] is not None):
                ds.manifest["exposure_failed"] = True
                ctx.log("Skipping centering and focus without a usable dot")
                self._settled_image(ctx)
        if opts["center"] and not ds.manifest.get("exposure_failed"):
            if mode == track.FIDUCIAL:
                ctx.progress(0.25, "Centering")
                ds.manifest["centering"] = self.center(ctx)
                ds.save_manifest()
                if ds.manifest["centering"]["ok"]:
                    # Keep the centered position when the session restores
                    # the origin
                    ctx.origin = ctx.pos()
            else:
                ctx.log("Stage features: nothing to center")
        if opts["autofocus"] and not ds.manifest.get("exposure_failed"):
            if ctx.has_z():
                ctx.progress(0.4, "Autofocus")
                ctx.autofocus(block=True)
                # Keep the new focus when the session restores the origin
                ctx.origin = ctx.pos()
                if opts["auto_exposure"]:
                    # A focused target is brighter / has more contrast
                    ctx.progress(0.6, "Auto exposure (refine)")
                    expose(ctx, max_iter=4)
            else:
                ctx.log("No Z axis: skipping autofocus")

        if opts["center"]:
            ctx.wait_xy_sleep()
        ctx.wait_imaging_ok()
        for i in range(n):
            ctx.check_running()
            ctx.progress(0.7 + 0.3 * i / n, "Image %u/%u" % (i + 1, n))
            basename = "fiducial_%03u.tif" % i
            cap = ctx.image_captured()
            cap.save(ds.capture_path(basename))
            ds.manifest["captures"].append({
                "fn": "images/%s" % basename,
                "i": i
            })
            if i == 0:
                metrics = _analyze_image(cap.image, mode)
                ctx.show_image(self._annotate(cap.image, metrics, mode),
                               title="Fiducial check")
        ds.manifest["exposure"] = ctx.exposure()
        ds.save_manifest()

    @staticmethod
    def _annotate(im, metrics, mode):
        if mode == track.FEATURES:
            return feat.annotate(im, metrics)
        return fid.annotate(im, metrics)

    def analyze(self, ds, log=None):
        log = log or (lambda s: None)
        mode = track.ds_mode(ds)
        frames = []
        images = []
        for rec in ds.captures():
            im = cv2.imread(ds.capture_abspath(rec), cv2.IMREAD_GRAYSCALE)
            if im is None:
                continue
            frames.append(_analyze_image(im, mode))
            images.append(im)
        if not frames:
            return Result(self.name, ok=False, message="No images")
        im0, m0 = images[0], frames[0]

        issues = {}
        if ds.manifest.get("exposure_failed"):
            issues["exposure"] = fid.Issue(
                "exposure", True, "Could not isolate a bright dot on a dark field",
                "Original exposure restored. Check lighting and target contrast")
        for m in frames:
            for issue in m["issues"]:
                issues.setdefault(issue.name, issue)
        values = {
            "track": mode,
            "exposure": ds.manifest.get("exposure"),
        }
        if mode == track.FEATURES:
            keys = ("mean_level", "p99_level", "saturated_fraction",
                    "texture", "coverage", "periodicity")
        else:
            keys = ("dot_level", "bg_level", "contrast", "diameter_frac",
                    "edge_width_px")
        for k in keys:
            vals = [m[k] for m in frames if m.get(k) is not None]
            if vals:
                values[k] = float(np.median(vals))

        if mode == track.FEATURES:
            self._feature_jitter(images, values, issues)
        else:
            cents = np.array(
                [m["centroid"] for m in frames if "centroid" in m])
            if len(cents) >= 2:
                values["centroid_jitter_px"] = float(
                    np.max(np.std(cents, axis=0)))
            if "centroid" in m0:
                values["centroid_x"], values["centroid_y"] = m0["centroid"]
            self._check_centered(ds, frames, values, issues)
        jitter = values.get("centroid_jitter_px")
        if jitter is not None and jitter > JITTER_WARN_PX:
            issues.setdefault(
                "jitter",
                fid.Issue(
                    "jitter", False,
                    "Target moves %0.2f px between frames" % jitter,
                    "Check for vibration, flicker or a noisy image"))

        ok = not any(i.fatal for i in issues.values())
        m0 = dict(m0, ok=ok)
        try:
            cv2.imwrite(os.path.join(ds.path, "fiducial.png"),
                        self._annotate(im0, m0, mode))
        except Exception:
            pass

        if mode == track.FEATURES:
            summary = ("stage features: texture %0.1f, coverage %0.0f%%, "
                       "99th percentile %0.0f, self match %0.2f" %
                       (values["texture"], values["coverage"] * 100,
                        values["p99_level"], values["periodicity"]))
        elif "dot_level" in values:
            summary = ("dot %0.0f, background %0.0f (threshold %u), "
                       "contrast %0.2f, diameter %0.0f%% of width" %
                       (values["dot_level"], values["bg_level"],
                        fid.THRESHOLD, values["contrast"],
                        values["diameter_frac"] * 100))
        else:
            summary = "no dot found"
        log("Fiducial: " + summary)
        for issue in sorted(issues.values(), key=lambda i: not i.fatal):
            log("  " + issue.line())
        if ok:
            msg = "Ready: " + summary
            if issues:
                msg += " (%u warning(s))" % len(issues)
        else:
            fatal = [i for i in issues.values() if i.fatal]
            msg = "Not ready: %s. %s" % (fatal[0].text, fatal[0].hint)
        return Result(self.name,
                      values=values,
                      ok=ok,
                      message=msg,
                      extra={"issues": [i.line() for i in issues.values()]})

    @staticmethod
    def _check_centered(ds, frames, values, issues):
        """Verify the dot ended up in the center of the captured frames"""
        centering = ds.manifest.get("centering")
        offsets = [
            m["center_offset_frac"] for m in frames
            if m.get("center_offset_frac") is not None
        ]
        if centering is not None:
            values["centered"] = bool(centering.get("ok"))
            if not centering.get("ok"):
                issues.setdefault(
                    "centering",
                    fid.Issue("centering", True,
                              "Centering failed: %s" %
                              centering.get("message", "unknown error"),
                              "Move the dot closer to the center by hand "
                              "and run Evaluate + tune again"))
                return
        if not offsets:
            return
        offset = float(np.median(offsets))
        values["center_offset_frac"] = offset
        if offset <= fid.CENTER_TOL:
            return
        text = "Dot %0.1f%% of the width from center" % (offset * 100)
        if centering is not None:
            issues.setdefault(
                "centering",
                fid.Issue("centering", True, text + " after centering",
                          "Check for stage drift or vibration"))
        else:
            issues.setdefault(
                "centering",
                fid.Issue("centering", False, text,
                          "Run Evaluate + tune with Center selected"))

    @staticmethod
    def _feature_jitter(images, values, issues):
        """Static frames should track to the same place, with a strong match"""
        if len(images) < 2:
            return
        tracker = track.FeatureTracker(images[0])
        shifts = []
        responses = []
        for im in images[1:]:
            shift, response = tracker.shift(im)
            shifts.append(shift)
            responses.append(response)
        values["match_response"] = float(min(responses))
        if min(responses) < 2 * track.MIN_RESPONSE:
            issues.setdefault(
                "match",
                fid.Issue(
                    "match", True, "Frames don't match each other "
                    "(response %0.3f)" % min(responses),
                    "The detail is mostly noise: focus, increase "
                    "illumination or move to a textured area"))
            return
        shifts = np.array([(0.0, 0.0)] + shifts)
        values["centroid_jitter_px"] = float(np.max(np.std(shifts, axis=0)))
