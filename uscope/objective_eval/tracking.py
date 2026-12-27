"""Bounded fiducial focus wobble and closed-loop XY tracking for live alignment."""
import math
import threading
import time

import numpy as np

from uscope.cal.calibrations.z_square import ZSquareCal
from uscope.objective_eval import level
from uscope.scripting import ScriptJob, TestAborted


def sweep_peak(samples):
    """Estimate one directional peak and interpolate halo at the crossing.

    samples are (Z mm, reading) pairs. Return a signed search direction
    instead of a measurement if the maximum is not bracketed.
    """
    if len(samples) < 4:
        raise ValueError("Too few moving frames. Increase Z amplitude or camera frame rate.")
    samples = sorted(samples, key=lambda pair: pair[0])
    z = np.array([p[0] for p in samples])
    scores = np.array([d["sharpness"] for _, d in samples])
    if not np.isfinite(scores).all() or min(scores) <= 0:
        raise ValueError("Invalid sharpness readings")
    i = int(np.argmax(scores))
    if np.ptp(scores) < .03 * max(scores):
        return None, 0
    if i == 0 or i == len(z)-1:
        return None, -1 if i == 0 else 1
    # Fit in microns relative to the best frame for numerical stability.
    # Motion and exposure smear a narrow maximum over multiple frames.
    # Use up to seven neighbors, falling back to the immediate bracket.
    for radius in (3, 1):
        window = slice(max(0, i-radius), i+radius+1)
        x = (z[window] - z[i])*1000
        a, b, _ = np.polyfit(x, scores[window], 2)
        if a < 0:
            peak = z[i] - b/(2*a*1000)
            if z[max(0, i-2)] < peak < z[min(len(z)-1, i+2)]:
                break
    else:
        return None, 0
    j = int(np.searchsorted(z, peak))-1
    weight = (peak-z[j])/(z[j+1]-z[j])
    data = dict(samples[i][1], focus_mm=float(peak), z_um=0.)
    for key in ("vector", "width", "offset"):
        data[key] = (1-weight)*samples[j][1][key] + weight*samples[j+1][1][key]
    return data, 0


def pass_samples(trace, frames):
    """Map exposure times to reported stage Z, discarding stationary duplicates."""
    times, positions = np.asarray(trace).T
    if (not np.isfinite(positions).all() or np.any(np.diff(times) < 0) or
            not (np.all(np.diff(positions) >= 0) or np.all(np.diff(positions) <= 0))):
        raise ValueError("Invalid stage position history")
    samples = []
    for t, data in frames:
        if times[0] <= t <= times[-1]:
            z = float(np.interp(t, times, positions))
            if not samples or z != samples[-1][0]:
                samples.append((z, data))
    return samples


def limited(vector, maximum):
    return vector * min(1., maximum / max(1e-12, np.linalg.norm(vector)))


class XYController:
    """Frame-rate XY velocity feedback, executed as coordinated XYZ moves."""

    def __init__(self, origin, eps, band, travel, jac):
        self.origin = np.array([origin[k] for k in "xy"])
        self.position = self.origin.copy()
        self.step = np.array([eps[k] for k in "xy"])
        self.band = band
        self.travel = travel
        self.jac = jac
        self.calibrated = jac.copy()
        self.pause_reason = None
        self.reset()

    def reset(self):
        self.filtered = None
        self.stamp = None
        self.velocity = np.zeros(2)
        self.residual = np.zeros(2)
        self.active = False
        self.reference = None

    def confirm_center(self, offset):
        """Only a centered, in-focus dot can clear a response fault."""
        if self.pause_reason and np.linalg.norm(offset) <= .75*self.band:
            self.reset()
            self.pause_reason = None
            self.jac = self.calibrated.copy()

    def observe(self, offset, stamp):
        if self.pause_reason:
            return
        if offset is None or not np.isfinite(offset).all():
            self.reset()
            return
        if self.stamp is None or stamp-self.stamp > .5:
            self.reset()
            self.filtered = offset.copy()
            self.stamp = stamp
            return
        dt = min(.25, max(0., stamp-self.stamp))
        self.stamp = stamp
        self.filtered = self.filtered + (offset-self.filtered)*(1-math.exp(-dt/.18))
        distance = np.linalg.norm(self.filtered)
        # Hysteresis prevents oscillation when a dot sits near the boundary.
        if distance <= self.band*(.75 if self.active else 1.):
            self.velocity[:] = 0
            self.residual[:] = 0
            self.active = False
            self.reference = None
            return
        self.active = True
        error = self.filtered*(1-.55*self.band/distance)
        desired = limited(np.linalg.solve(self.jac, -error)*.9, .004)
        # mm/s, ramped at 6 µm/s². No stored integral on direction changes.
        self.velocity += limited(desired-self.velocity, .006*dt)

    def command(self, duration):
        if not self.active or duration > 1.8 or duration <= 0:
            return {}
        if self.reference is None:
            self.reference = self.position.copy(), self.filtered.copy()
        base, offset = self.reference
        delta = self.position-base
        # Learn camera rotation from normal corrections, without probe moves.
        if np.linalg.norm(delta) >= 2*max(self.step):
            predicted = self.jac @ delta
            observed = self.filtered-offset
            ratio = np.linalg.norm(observed)/np.linalg.norm(predicted)
            if .55 < ratio < 1.55:
                angle = (math.atan2(observed[1], observed[0]) -
                         math.atan2(predicted[1], predicted[0]))
                c, s = math.cos(angle), math.sin(angle)
                self.jac = np.array([[c, -s], [s, c]]) @ self.jac
                self.reference = self.position.copy(), self.filtered.copy()
                if c < .5:
                    self.velocity[:] = 0
                    self.residual[:] = 0
                    return {}
            elif np.linalg.norm(delta) > max(.012, 5*max(self.step)):
                # Tip/tilt adjustments and screw play also move the image.
                # Don't infer stage failure or keep driving on a bad mapping.
                self.pause_reason = (f"XY paused: dot moved {np.linalg.norm(observed):.1f} px, "
                                     f"expected {np.linalg.norm(predicted):.1f} px")
                self.reset()
                return {}
        request = self.velocity*duration + self.residual
        move = np.rint(request/self.step)*self.step
        self.residual = request-move
        target = self.position+move
        if np.any(abs(target-self.origin) > self.travel+1e-9):
            raise ValueError("XY tracking travel limit. Recenter the dot.")
        return {k: float(target[i]) for i, k in enumerate("xy") if move[i]}


class FiducialTracker(ScriptJob):
    def __init__(self, session, host, amplitude_um, travel_um=20.):
        super().__init__(session, host=host)
        self.amplitude_um = amplitude_um
        if not 20 <= travel_um <= 5000:
            raise ValueError("Invalid focus search limit")
        self.travel = travel_um / 1000
        self.error = None
        self.radius = None
        self.xy = None
        self.finish = threading.Event()
        self.last_offset = None
        self.scan_rate = 1/60
        self.pass_summary = ""

    def run_job(self):
        try:
            self.track()
        except ValueError as e:
            self.error = str(e)
            self.log(f"Tracking stopped: {e}")
            self.fail(self.error)

    def sample(self, moving=False):
        self.check_running()
        frame = self.imager().get(recover_errors=False, timeout=3.)
        self.check_running()
        if getattr(frame, "bayer_pattern", None):
            raise ValueError("Select RGB capture for tracking")
        image = np.asarray(frame.data if frame.data is not None else frame.image)
        if moving:
            # Restrict detection to the previous dot neighborhood. Restore
            # full sensor offsets before applying the XY controller.
            h, w = image.shape[:2]
            x, y = np.rint(self.last_offset + [w/2, h/2]).astype(int)
            pad = int(1.6*self.radius+50)
            if self.scan_rate > 1/60:
                pad = max(pad, int(.22*min(h, w)))
            left, top = max(0, x-pad), max(0, y-pad)
            crop = image[top:y+pad, left:x+pad]
            arrival = getattr(frame, "t_arrival", None) or time.time()
            stamp = arrival - self.latency
            if image.shape[:2] != self.size:
                raise ValueError("Camera size changed during tracking")
            try:
                data = level.measure(crop, self.upp, mode="Fiducial")
            except ValueError:
                # During an adjustment the dot may vanish completely.
                # Keep the timestamp, but never publish a failed halo fit.
                return dict(time=stamp, missing=True)
            data["offset"] += [left+(crop.shape[1]-w)/2, top+(crop.shape[0]-h)/2]
            data["time"] = stamp
            if abs(data["radius"]/self.radius - 1) > .12:
                return dict(time=stamp, missing=True)
        else:
            data = level.measure(image, self.upp, mode="Fiducial")
        self.last_offset = data["offset"]
        if data["clipped"]:
            raise ValueError("Dot clipped. Reduce exposure before tracking.")
        if self.radius is None:
            self.radius = data["radius"]
            self.size = image.shape[:2]
        if image.shape[:2] != self.size or abs(data["radius"]/self.radius - 1) > .12:
            raise ValueError("Fiducial size changed. Check the target.")
        return data

    def stable_dot(self):
        a = self.sample()
        for _ in range(3):
            b = self.sample()
            if np.linalg.norm(b["offset"] - a["offset"]) < self.tolerance:
                return b
            a = b
        raise ValueError("Dot moving. Wait for the stage to settle.")

    def sweep(self, target, frames):
        """One direct Z move. Camera capture overlaps the motion thread."""
        self.check_running()
        if not math.isfinite(target) or abs(target-self.origin["z"]) > self.travel + 1e-9:
            raise ValueError("Tracking travel limit. Refocus before restarting.")
        pos = {"z": target}
        warning = ""
        if self.xy is not None:
            was_paused = self.xy.pause_reason
            duration = abs(target-self.z)/self.scan_rate
            pos.update(self.xy.command(duration))
            if self.xy.pause_reason:
                warning = " · XY paused: recenter dot or restart tracking"
                if not was_paused:
                    self.log(self.xy.pause_reason + ". Continuing Z autofocus.")
        self._check_move(pos)
        self.session.motion.check_valid_position(pos)
        mt = self.session.motion_thread
        done = threading.Event()
        result = []
        trace = [(time.time(), self.z)]

        def status(update):
            z = update.get("pos", {}).get("z")
            if z is not None:
                trace.append((time.time(), z))

        rate = self.scan_rate
        if len(pos) > 1:
            lateral = np.array([pos.get(k, v)-v for k, v in zip("xy", self.xy.position)])
            rate = math.hypot(rate, np.linalg.norm(lateral)/duration)
            self.log(f"Tracking XY {lateral*1000} µm during {duration:.3f} s Z pass")
        deadline = time.monotonic() + 5 + 2*abs(target-self.z)/rate
        next_status = 0.
        mt.motion.register_status_cb(status)
        try:
            self.check_running()
            mt.move_absolute(pos, velocity=rate, backlash=False, done=done,
                             callback=lambda c, a, ret: result.append(ret))
            try:
                while not done.is_set():
                    data = self.moving_frame()
                    frames.append((data["time"], data))
                    if self.finish.is_set() and abs(target-self.z) > .030:
                        raise TestAborted()
                    now = time.monotonic()
                    if now >= next_status:
                        self.host.progress(0., f"Sweeping Z {trace[-1][1]:.5f} → {target:.5f} mm"
                                           + self.pass_summary + warning)
                        next_status = now + .2
                    if now > deadline:
                        raise ValueError("Z sweep stalled")
            except BaseException:
                if not done.is_set():
                    mt.halt_move(block=True)
                raise
        finally:
            mt.motion.unregister_status_cb(status)
        if isinstance(result[0], BaseException):
            raise result[0]
        self.check_running()
        reached = mt.pos()
        if self.xy is not None:
            for i, axis in enumerate("xy"):
                if abs(reached[axis]-pos.get(axis, self.xy.position[i])) > self.eps[axis]:
                    raise ValueError("Unexpected XY position during tracking")
                self.xy.position[i] = reached[axis]
        actual = reached["z"]
        if not math.isfinite(actual) or abs(actual-target) > self.eps["z"]:
            raise ValueError("Unexpected Z step. Check the stage.")
        self.z = actual
        if len(trace) < 3 or not any(min(trace[0][1], target) < z <
                                    max(trace[0][1], target) for _, z in trace):
            raise ValueError("No intermediate Z positions. Increase wobble amplitude.")
        return trace

    def direct_z(self, z):
        self.check_running()
        pos = {"z": z}
        self._check_move(pos)
        if abs(z-self.origin["z"]) > self.travel + 1e-9:
            raise ValueError("Tracking travel limit")
        self.session.motion.check_valid_position(pos)
        mt = self.session.motion_thread
        # Keep a return to the measured peak interruptible on long passes.
        while abs(z-self.z) > .25:
            self.check_running()
            if self.finish.is_set():
                raise TestAborted()
            step = self.z + math.copysign(.2, z-self.z)
            self.session.motion.check_valid_position({"z": step})
            mt.move_absolute({"z": step}, block=True, backlash=False)
            self.z = mt.pos()["z"]
            if not math.isfinite(self.z) or abs(self.z-step) > self.eps["z"]:
                raise ValueError("Unexpected Z position")
        mt.move_absolute(pos, block=True, backlash=False)
        self.check_running()
        self.z = mt.pos()["z"]
        if not math.isfinite(self.z) or abs(self.z-z) > self.eps["z"]:
            raise ValueError("Unexpected Z position")

    def track(self):
        if self.session.imager_properties.auto_exposure_enabled():
            raise ValueError("Turn off auto exposure before tracking.")
        self.origin = self.session.motion_thread.pos()
        self.eps = self.session.motion.epsilon()
        if not all(k in self.origin and self.eps.get(k, 0) > 0 for k in "xyz"):
            raise ValueError("Tracking needs an XYZ stage")
        cfg = self.session.objective_config() or {}
        self.upp = (cfg.get("um_per_pixel") or 0) * self.session.usc.imager.scalar()
        if not math.isfinite(self.upp) or self.upp <= 0:
            raise ValueError("Select an objective with a valid pixel scale")
        self.mm_per_pixel = self.upp / 1000
        self.tolerance = max(3., 1.25*max(self.eps["x"], self.eps["y"])/self.mm_per_pixel)
        eps = self.eps["z"]
        span = round(self.amplitude_um/1000/eps)*eps
        if span <= 0 or span > .010:
            raise ValueError("Choose a wobble span supported by the Z stage")
        focus = self.origin["z"]
        initial = self.stable_dot()
        self.center_band = max(self.tolerance, .04 * min(self.size))
        self.xy_limit = min(.1, .2*min(self.size)*self.mm_per_pixel)
        if np.linalg.norm(initial["offset"])*self.mm_per_pixel > .8*self.xy_limit:
            raise ValueError("Move the dot closer to image center before tracking.")
        jac = ZSquareCal.calibrated_jacobian(self.upp, self.session.usc.motion.origin())
        self.xy = XYController(self.origin, self.eps, self.center_band, self.xy_limit, jac)
        self.z = focus
        self.latency = float(self.session.usc.imager.frame_latency())
        if not 0 <= self.latency <= 1:
            raise ValueError("Check camera frame latency")
        self.follow(focus, span)

    def moving_frame(self):
        data = self.sample(moving=True)
        if self.xy is not None:
            self.xy.observe(data.get("offset"), data["time"])
        return data

    def measure_pass(self, target):
        """Fit the peak of this traverse. Missing frames don't stop the sweep."""
        frames = []
        trace = self.sweep(target, frames)
        deadline = time.monotonic()+2.
        while not frames or frames[-1][0] < trace[-1][0]:
            if self.finish.is_set():
                return []
            if time.monotonic() > deadline:
                raise ValueError("Camera timestamps stalled")
            data = self.moving_frame()
            frames.append((data["time"], data))
        return pass_samples(trace, frames)

    def follow(self, focus, span):
        """Feed each pass back into the center, extent and speed of the next.

        span is the requested half-amplitude at focus. The expanding sweep
        always stays inside the original travel envelope, even after drift.
        """
        eps = self.eps["z"]
        limit = math.floor(self.travel/eps + 1e-6)*eps
        origin = self.origin["z"]
        low, high = origin-limit, origin+limit
        for z in (low, high):
            self.session.motion.check_valid_position({"z": z})

        def bounded(z):
            return float(np.clip(origin + round((z-origin)/eps)*eps, low, high))

        radius = span
        direction = 1
        previous = None
        best_score = 0.
        self.log(f"Tracking from {origin:.6f} mm, sweep ±{span*1000:g} µm, "
                 f"travel ±{limit:g} mm")
        while not self.finish.is_set():
            target = bounded(focus + direction*radius)
            if direction*(target-self.z) < span*.75:
                direction *= -1
                target = bounded(focus + direction*radius)
            # One control loop at every scale. Keep at least several frames
            # across a narrow pass and limit blur on millimeter traverses.
            distance = abs(target-self.z)
            self.scan_rate = min(10, max(1, round(60*distance/1.6)))/60
            samples = self.measure_pass(target)
            if self.finish.is_set():
                break
            valid = [(z, data) for z, data in samples if not data.get("missing")]
            winner = max(valid, key=lambda item: item[1]["sharpness"], default=None)
            score = winner[1]["sharpness"] if winner else 0.
            peak, edge = sweep_peak(valid) if len(valid) >= 4 else (None, 0)
            # With a sharpness history, don't lock onto weak, defocused ripples.
            # Fast sweeps can blur even the best frame, so use its position
            # to steer the next pass even if the halo cannot be reported.
            if peak is not None and score >= .65*best_score:
                z = peak["focus_mm"]
                # Opposing passes cancel camera delay and screw play. Use
                # the new peak alone after a large change in the focus plane.
                if previous and previous[0] != direction and abs(previous[1]-z) <= span:
                    focus = bounded((previous[1]+z)/2)
                else:
                    focus = bounded(z)
                previous = (direction, z)
                best_score = max(best_score, score)
                radius = span if self.scan_rate == 1/60 else min(
                    limit, max(span, 2*self.scan_rate*self.latency))
                if self.xy is not None and self.xy.pause_reason:
                    self.xy.confirm_center(peak["offset"])
                    if not self.xy.pause_reason:
                        self.log("Dot centered. XY tracking enabled again.")
                self.host.sample.emit(self, dict(peak, focus_mm=focus, direction=direction))
            else:
                previous = None
                # Don't apply lateral corrections from a defocused pass.
                if self.xy is not None:
                    self.xy.reset()
                self.host.sample.emit(self, None)
                # No evidence of a crossing: widen on each reversal. Once
                # at the limit, continue from one end to the other indefinitely.
                radius = min(limit, 2*radius)
                if winner and (self.scan_rate > 1/60 or score > .25*best_score):
                    focus = bounded(winner[0])
                    # A fast traverse may yield only one recognizable frame.
                    # Use it to steer the return, never as a fitted peak.
                    if self.scan_rate > 1/60 and (peak or len(valid) < 4 or
                                                   abs(focus-target) > .025):
                        radius = min(radius, max(2*span, 2*self.scan_rate*self.latency))
                focus = float(np.clip(focus, low+radius, high-radius))
            last = f"Sharpness {score:.4f}" if winner else "No dot"
            self.pass_summary = f" · {last} · Next ±{radius*1000:.0f} µm"
            self.log(f"Z pass {target:.6f} mm, {len(valid)}/{len(samples)} frames, "
                     f"sharpness {score:.5f}, center {focus:.6f} mm, "
                     f"±{radius*1000:.1f} µm")
            # Continue beyond a rising endpoint when possible. Otherwise
            # reverse immediately toward the opposite side of the new center.
            if not (edge == direction and direction*(focus+direction*radius-target) >= span):
                direction *= -1
        if previous is not None:
            self.direct_z(focus)
