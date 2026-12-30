"""Bidirectional passes across one centered MR400 dot."""

import time
from types import SimpleNamespace

import numpy as np

from uscope.cal.analysis import pushbroom as analysis
from uscope.cal.base import Calibration, Check, Quality, Result, ScopeKind
from uscope.cal.pushbroom import KEY, LABELS, active_encoding, recommendations
from uscope.cal.store import CalEntry
from uscope.minimap import PositionTimeline
from uscope.pushbroom import Sweeper, sweep_direction, sweep_velocity


class DotSweeper(Sweeper):
    """Use the same continuous motion and cancellation path as panoramas."""

    def __init__(self, ctx, velocity, view):
        super().__init__(ctx.plugin.session, dict(velocity=velocity,
                                                  bidirectional=True),
                         log=ctx.log)
        self.ctx = ctx
        # Avoid retaining hundreds of large images during slow traversals.
        self.interval = view / (20 * velocity)

    def grab(self, frames):
        cap = self.ctx.image_captured(wait_imaging_ok=False)
        t = cap.t_arrival or time.time()
        if frames and t - frames[-1][0] < self.interval:
            return
        gray = cap.image.convert("L")
        frames.append((t, gray))
        if len(frames) * gray.width * gray.height > 384 * 1024**2:
            raise ValueError("Reduce camera resolution for calibration")

    def still(self, frames, latency):
        # The reference was collected separately. Discard in-flight frames.
        if not frames:
            self.ctx.sleep(.2)
            self.grab(frames)


def collect_pass(ctx, axis, sign, origin, view, rate):
    motion = ctx.plugin.session.motion_thread.motion
    v = sweep_velocity(motion, view, rate, axes=(axis,))
    accel = motion.get_max_accelerations()[axis]
    # Reach speed before the dot enters the middle of the frame.
    distance = .55 * view + v * v / (2 * accel)
    if distance > 5.0:
        return None
    start = origin[axis] - sign * distance
    end = origin[axis] + sign * distance
    for pos in (start, end):
        motion.check_valid_position({axis: pos})
    ctx.move_absolute({axis: start})
    row = dict(start=start, end=end, axis=axis)
    sweep = DotSweeper(ctx, v, view)
    before = time.monotonic()
    timeline = PositionTimeline()

    def status(update):
        pos = update.get("pos", {})
        if "x" in pos and "y" in pos:
            timeline.add(time.time(), pos)

    motion.register_status_cb(status)
    try:
        frames = sweep.sweep(SimpleNamespace(poll=ctx.check_running), row, 0.,
                             timeline)
    finally:
        motion.unregister_status_cb(status)
    crossing = None
    if len(timeline.ts) >= 3:
        distance = sign * (np.array(timeline.xys)[:, "xy".index(axis)] -
                           origin[axis])
        if distance.min() < 0 < distance.max() and np.all(np.diff(distance) >= 0):
            crossing = float(np.interp(0., distance, timeline.ts) - frames[0][0])
    trace = [[t - frames[0][0], sign * (xy["xy".index(axis)] - start)]
             for t, xy in zip(timeline.ts, timeline.xys)]
    span = abs(end - start)
    telemetry = dict(position_samples=trace, span_mm=span, acceleration=accel,
                     cruise_mm_s=analysis.cruise_velocity(trace, span, v, accel))
    return frames, time.monotonic() - before, v, crossing, telemetry


class PushbroomCal(Calibration):
    name = "pushbroom"
    title = "Pushbroom performance"
    description = (
        "Center a focused MR400 dot (0.15 or 0.07 mm) against a contrasting "
        "background. Use a short manual exposure and the intended scan "
        "resolution. Allow 5 mm of XY travel around the dot plus backlash. "
        "Measures both axes and directions. Apply to enable Auto levels 1–5.")
    scope_kind = ScopeKind.OBJECTIVE_IMAGER
    cal_keys = (KEY,)
    cal_scope_fields = ("objective", "wh", "pixel_format", "encoding")
    can_disable = True
    select_objective = True
    xy_sleep = False

    def estimate_seconds(self, ctx, quality=Quality.QUICK):
        return 90 if quality == Quality.QUICK else 270

    def preflight(self, ctx):
        return [Check("Objective", bool(ctx.active_objective()),
                      "Select the installed objective")]

    def collect(self, ctx, ds, quality=Quality.QUICK):
        with ctx.camera_auto_exposure_off():
            self._collect(ctx, ds, quality)

    def _collect(self, ctx, ds, quality):
        origin = ctx.pos()
        obj = ctx.objective_config()
        motion = ctx.plugin.session.motion_thread.motion
        still = ctx.image().convert("L")
        wh = still.size
        target = analysis.dot(np.asarray(still))
        if target is None or max(abs(np.array(target["center"]) / wh - .5)) > .15:
            ds.manifest["params"] = dict(error="Center a focused, high-contrast MR400 dot")
            ds.add_capture("reference.png", image=still)
            return
        ds.add_capture("reference.png", image=still)
        view = obj["x_view"]
        times = []
        for _ in range(7):
            ctx.check_running()
            frame = ctx.image_captured(wait_imaging_ok=False)
            times.append(frame.t_arrival or time.time())
        period = float(np.median(np.diff(times)))
        if period <= 0:
            raise ValueError("Camera frame times did not advance")
        fps = 1 / period
        # At 5 fps a 4 fields/s pass might see the target only once.
        # Test five usable rates instead, with at least four frames/field.
        if fps < 8:
            rates = (.125, .25, .5, .75, 1.)
        elif fps < 15:
            rates = (.25, .5, .75, 1., 1.5, 2.)
        else:
            rates = (.5, 1, 2, 4, 6, 8, 12)
        rates = tuple(ctx.option(self.name, "rates", rates))
        if not rates or any(not (0 < rate <= 12) for rate in rates):
            raise ValueError("Invalid pushbroom test speeds")
        ctx.log("Measured %.1f frames/s. Testing %s fields/s" % (fps, rates))
        repeats = 1 if quality == Quality.QUICK else 3
        props = ctx.get_disp_properties() or {}
        params = ds.manifest["params"] = dict(
            scope=self.default_scope(ctx), processed_wh=wh, fps=fps,
            flip=ctx.microscope.usc.imager.videoflip_method(),
            encoding=active_encoding(ctx.plugin.session),
            exposure=ctx.exposure(), target=target, x_view=view,
            gain=props.get("Gain", props.get("expoagain")),
            preferred={a: sweep_direction(motion, a) for a in "xy"},
            passes=[])
        params["scope"]["objective"] = ctx.active_objective()
        if params["encoding"]:
            params["scope"]["encoding"] = params["encoding"]
        if not params["scope"].get("pixel_format"):
            params["scope"]["pixel_format"] = ctx.microscope.usc.imager.active_format()
        total = repeats * 4 * len(rates)
        n = 0
        for rep in range(repeats):
            for axis in "xy":
                width = view if axis == "x" else view * wh[1] / wh[0]
                for rate in rates:
                    for sign in (-1, 1):
                        ctx.check_running()
                        label = "%s%+d at %g fields/s" % (axis.upper(), sign, rate)
                        ctx.progress(n / total, label)
                        n += 1
                        result = collect_pass(ctx, axis, sign, origin, width, rate)
                        if result is None:
                            ctx.log("Skipped pass outside 5 mm travel envelope")
                            continue
                        frames, duration, velocity, crossing, telemetry = result
                        samples = []
                        for t, gray in frames:
                            ctx.check_running()
                            obs = analysis.dot(np.asarray(gray), target["diameter"])
                            samples.append(dict(t=t - frames[0][0], **(obs or {})))
                        params["passes"].append(dict(
                            axis=axis, sign=sign, repeat=rep, fovs=rate,
                            velocity=velocity, expected=velocity / width,
                            crossing=crossing,
                            duration=duration, samples=samples, **telemetry))
                        ds.save_manifest()
                ctx.move_absolute({axis: origin[axis]})

    def analyze(self, ds, log=None):
        p = ds.manifest["params"]
        if p.get("error"):
            return Result(self.name, ok=False, message=p["error"])
        wh = p["processed_wh"]
        runs = [analysis.measure(p["target"], row, wh) for row in p["passes"]]
        runs = [r for r in runs if r]
        sensor = analysis.readout(runs, wh)
        runs = analysis.calibrated_rates(runs, sensor, wh)
        modes = recommendations(runs, sensor, wh, p["preferred"], p["passes"])
        if not modes or len({(r["axis"], r["sign"]) for r in runs}) != 4:
            message = ("Insufficient dot tracking on both axes. Check focus, "
                       "lighting and frame rate.")
            if not modes and len({(r["axis"], r["sign"]) for r in runs}) == 4:
                message = "No reliable sweep speed. Check tracking and delivered feed."
            return Result(self.name, ok=False, stats=dict(runs=runs),
                          message=message)
        delays = {a: analysis.rate_delays(runs, a) for a in "xy"}
        for mode in modes:
            delay = delays[mode["axis"]].get(mode["fovs"])
            if delay is not None:
                mode["latency_s"] = delay
        profile = dict(version=1, sensor=sensor, modes=modes,
                       processed_wh=wh, flip=p["flip"], exposure=p["exposure"],
                       x_view=p["x_view"], gain=p.get("gain"), fps=p.get("fps"),
                       motion=analysis.motion_summary(runs, wh))
        scope = dict(p["scope"])
        if p.get("encoding"):
            scope["encoding"] = p["encoding"]
        entry = CalEntry(KEY, profile, scope=scope, n=len(runs))
        message = "%s, %d/%d passes tracked" % (
            sensor["kind"], len(runs), len(p["passes"]))
        if sensor["kind"] == "rolling":
            message += ", %+.2f ms along image %s" % (
                sensor["readout_ms"], sensor["axis"].upper())
        if log:
            for axis, data in profile["motion"].items():
                log("%s stage movement, image angle %+.1f degrees, %d passes" %
                    (axis.upper(), data["angle_deg"], data["tracked"]))
        lines = ["%s, %d x %d processed, %s, exposure %s" %
                 (scope["objective"], *wh, scope.get("encoding", "native"),
                  p["exposure"])]
        for title, columns, rows in self.result_tables({KEY: profile},
                                                        {"runs": runs}, p):
            lines.append("  ".join([title] + columns))
            lines.extend("  ".join([label] + cells) for label, cells, _ in rows)
        return Result(self.name, entries=[entry], values={KEY: profile},
                      message=message, stats=dict(runs=runs),
                      extra=dict(report_lines=lines))

    def result_tables(self, values, stats, params):
        profile = values.get(KEY)
        if not profile:
            return []
        rows = [(str(i) + " " + label,
                 [m["axis"].upper(), "%g" % m["fovs"],
                  "Both" if m["bidirectional"] else "One"], "")
                for i, (label, m) in enumerate(zip(LABELS, profile["modes"]), 1)]
        sensor = profile["sensor"]
        timing = sensor["kind"]
        if timing == "rolling":
            timing += " · %+.2f ms along %s" % (
                sensor["readout_ms"], sensor["axis"].upper())
        summary = [("Readout", [timing], "Signed in displayed image coordinates")]
        for axis in "xy":
            runs = [r for r in stats.get("runs", []) if r["axis"] == axis]
            if not runs:
                continue
            motion = profile.get("motion", {}).get(axis, {})
            if motion.get("latency_s") is not None:
                summary.append((axis.upper() + " delay",
                                ["%.1f ms" % (motion["latency_s"] * 1000)],
                                "Frame arrival relative to stage feedback"))
            if motion.get("jitter_px") is not None:
                summary.append((axis.upper() + " jitter",
                                ["%.2f px" % motion["jitter_px"]],
                                "Median cross-track residual, 3+ frames per pass"))
            best = max(r["actual"] for r in runs)
            summary.append((axis.upper() + " peak", ["%.2f fields/s" % best],
                            "%d passes tracked" % len(runs)))
        return [("Auto", ["Axis", "Fields/s", "Direction"], rows),
                ("Measurements", ["Result"], summary)]
