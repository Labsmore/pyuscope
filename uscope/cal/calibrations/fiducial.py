"""
Fiducial check: verify the tracking target before the fiducial based
calibrations (imager scale, XY backlash, XY repeatability)

Target (option "track"):
  fiducial: bright dot on a dark background (default)
  features: stage / sample texture, when no fiducial is available or to
    check against the raw stage

Optionally sets exposure for the target and autofocuses on it. Nothing is
applied to the calibration store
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
                   "size, centering, focus) or stage features (texture, "
                   "exposure, no repeating pattern). A 20x objective is "
                   "generally recommended.")
    scope_kind = ScopeKind.UNIT
    needs_fiducial = True
    evaluate_only = True
    options = (
        CalOption(
            "auto_exposure", "Exposure", True,
            "Fiducial: set exposure so the dot is (just) saturated and the "
            "background stays dark. Stage features: expose bright but not "
            "clipped. Turns off the camera's auto exposure"),
        CalOption("autofocus", "Focus", True,
                  "Autofocus on the target before checking (needs Z)"),
    )

    def estimate_seconds(self, ctx, quality=Quality.FULL):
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
        """
        Adjust exposure until the dot is saturated (or as bright as the
        background allows). Returns the final exposure or None
        """
        exp = self._manual_exposure(ctx)
        if exp is None:
            return None
        rng = ctx.exposure_range()
        for i in range(max_iter):
            ctx.check_running()
            dot, bg, peak = fid.dot_levels(self._settled_image(ctx))
            ctx.log("  exposure %s: dot %s, background %0.0f" %
                    (exp, "-" if dot is None else "%0.0f" % dot, bg))
            if dot is None:
                factor = min(4.0, max(1.5, fid.DOT_TARGET / max(peak, 1.0)))
            elif dot >= fid.DOT_SATURATED:
                if bg <= fid.BG_MAX:
                    break
                factor = max(0.25, 0.7 * fid.BG_MAX / max(bg, 1.0))
            else:
                factor = min(4.0, max(0.25, fid.DOT_TARGET / max(dot, 1.0)))
                if bg > 0 and factor > 0.9 * fid.BG_MAX / bg:
                    # Background limited: as bright as it can go
                    factor = 0.9 * fid.BG_MAX / bg
                    if abs(factor - 1.0) < 0.05:
                        ctx.log("  background limits exposure: improve "
                                "target contrast")
                        break
            new = int(round(_clamp(exp * factor, rng)))
            if new == exp:
                ctx.log("  exposure limit reached")
                break
            ctx.set_exposure(new)
            exp = new
        else:
            ctx.log("  exposure did not converge")
        return exp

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

    def collect(self, ctx, ds, quality=Quality.FULL):
        opts = self.option_values(ctx)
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
            expose(ctx)
        if opts["autofocus"]:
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
