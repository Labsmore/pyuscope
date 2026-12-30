"""Resolve measured pushbroom profiles for scans and the Argus controls."""

import math

KEY = "imager.pushbroom"
LABELS = ("Fastest", "Fast", "Balanced", "Fine", "High quality")


def active_encoding(session):
    """The stream actually opened, including automatic selection/fallback."""
    selector = getattr(session, "encoding_selector", lambda: None)()
    return selector.active() if selector else None


def lookup(microscope, objective, pixel_format, encoding=None, wh=None):
    """Prefer an exact objective, then a model default, then a recent peer.

    Never borrow timing from another sensor mode or image orientation.
    """
    store = getattr(microscope, "cal_store", None)
    if not store:
        return None
    imager = microscope.usc.imager
    wh = list(wh or imager.raw_wh())
    pixel_format = pixel_format or imager.active_format()
    matches = []
    for entry in store.entries(include_disabled=False):
        if entry.key != KEY or not isinstance(entry.value, dict):
            continue
        scope = entry.scope
        if scope.get("wh") != wh or scope.get("pixel_format") != pixel_format:
            continue
        profile = entry.value
        if (scope.get("encoding") != encoding or
                profile.get("flip") != imager.videoflip_method() or
                profile.get("version") != 1 or len(profile.get("modes", [])) != 5):
            continue
        name = scope.get("objective")
        priority = 2 if name == objective else 1 if not name else 0
        matches.append((priority, entry.measured_at, entry))
    if matches:
        return max(matches, key=lambda v: v[:2])[2]


def choose_profile(session, level):
    """Rank only calibrated modes the connected camera actually offers."""
    microscope = session.microscope
    objective = microscope.get_active_objective()
    fmt = session.imager.get_capture_format()
    current = tuple(microscope.usc.imager.raw_wh())
    res = session.resolution_selector()
    sizes = {current}
    if res and res.can_select():
        sizes.update((r["width"], r["height"]) for r in res.resolutions)
    stream = session.encoding_selector()
    choices = []
    for wh in sorted(sizes):
        encodings = stream.available(wh) if stream else [None]
        if not encodings and wh == current:
            encodings = [active_encoding(session)]
        for enc in encodings:
            entry = lookup(microscope, objective, fmt, enc, wh)
            if entry is None:
                continue
            profile = entry.value
            name = entry.scope.get("objective")
            priority = 2 if name == objective else 1 if not name else 0
            pixels = math.prod(wh)
            rate = profile["modes"][level - 1]["fovs"]
            # Favor throughput through Balanced. Fine favors sampling
            # density, then speed. High quality favors lossless input.
            if level <= 3:
                rank = (rate, pixels, enc != "mjpeg")
            elif level == 4:
                rank = (pixels, rate, enc != "mjpeg")
            else:
                rank = (pixels, enc != "mjpeg", rate)
            choices.append(((priority, *rank), entry))
    if choices:
        return max(choices, key=lambda item: item[0])[1]


def camera_mode(entry):
    return dict(wh=list(entry.scope["wh"]), encoding=entry.scope.get("encoding"))


def mode_label(mode):
    w, h = mode["wh"]
    enc = mode.get("encoding")
    return ("%d × %d" % (w, h) +
            ({"raw": " YUYV", "mjpeg": " MJPEG"}.get(enc, "")))


def settings(entry, level, processed_wh):
    """Freeze the resolved settings so queued scans are reproducible."""
    if not 1 <= level <= 5:
        raise ValueError("Pushbroom quality must be 1 to 5")
    profile = entry.value
    mode = dict(profile["modes"][level - 1])
    if entry.scope.get("wh"):
        mode["camera"] = camera_mode(entry)
    info = profile["sensor"]
    delay = profile.get("motion", {}).get(mode["axis"], {}).get("latency_s")
    if delay is not None:
        mode.setdefault("latency_s", delay)
    mode.update(auto=level, calibrated_objective=entry.scope.get("objective"),
                calibrated_at=entry.measured_at)
    if info["kind"] == "global-like":
        mode["readout_ms"] = 0.
    if info["kind"] == "rolling":
        dim = "xy".index(info["axis"])
        mode["readout_axis"] = info["axis"]
        mode["readout_ms"] = (info["readout_ms"] * processed_wh[dim] /
                              profile["processed_wh"][dim])
    return mode


def recommendations(runs, sensor, wh, preferred, passes):
    """Rank tested directions by throughput, tracking and optical error."""
    candidates = []
    for axis, rate in sorted({(r["axis"], r["requested"]) for r in runs}):
        group = [r for r in runs if r["axis"] == axis and r["requested"] == rate]
        # A single lucky match must not qualify an unreliable rate.
        attempts = sum(p["axis"] == axis and p["fovs"] == rate for p in passes)
        if len(group) < .8 * attempts or {r["sign"] for r in group} != {-1, 1}:
            continue
        # Reject a speed floor even if motion blur biases the optical
        # estimate toward the requested rate.
        if any(r.get("mm_s") and r.get("commanded_mm_s") and
               abs(r["mm_s"] / r["commanded_mm_s"] - 1) > .15 for r in group):
            continue
        parallel = sensor.get("axis") if sensor["kind"] == "rolling" else "y"
        if rate > 2 and axis != parallel and sensor["kind"] != "global-like":
            continue
        # Penalize a full strip of readout shear more than residual
        # compression within a narrow strip parallel to the scan.
        perpendicular = sensor.get("axis") != axis
        skew = 0.
        if sensor["kind"] == "rolling":
            travel = abs(sensor["readout_ms"]) * .001 * group[0]["expected"]
            if travel > .22:
                continue
            skew = travel * wh["xy".index(axis)]
            skew *= .2 if perpendicular else .025

        def cost(r):
            return (r["jitter"] + r["blur"] + skew +
                    abs(r["actual"] / r["expected"] - 1) + 1 / r["frames"])

        good = [r for r in group if r["sign"] == preferred[axis]]
        # One-way scans always follow backlash compensation. A clean
        # reverse direction cannot rescue misses on that primary pass.
        if not good or len(good) < .8 * (attempts / 2):
            continue
        speed = sum(r["actual"] for r in group) / len(group)
        expected = group[0]["expected"]
        if not .65 * expected <= speed <= 1.45 * expected:
            continue
        error = sum(map(cost, good)) / len(good)
        reverse = (len(group) == attempts and
                   max(map(cost, group)) < 2 * error + 1.5)
        # Near-identical achieved rates differ slightly from timestamp
        # noise. Break nominal speed ties by image quality.
        throughput = expected if abs(speed / expected - 1) < .05 else speed
        candidates.append((throughput, error, axis, rate, reverse))
    if not candidates:
        return []
    fastest = max(c[0] for c in candidates)
    modes = []
    previous = float("inf")
    for level, weight in enumerate((0., .25, .7, 1.5, 4.), 1):
        def score(c):
            speed, error, axis, rate, reverse = c
            return (math.log(fastest / speed) + weight * math.log1p(error),
                    error, -speed)
        # Bound quality targets even when all observed errors are small.
        ceiling = fastest * (1, .85, .65, .4, .2)[level-1]
        # Avoid selecting the same nominal speed twice merely because a
        # pair of measurements on different axes straddled the cutoff.
        slower = [c for c in candidates if c[3] < previous]
        options = [c for c in slower if c[0] <= ceiling + .01]
        if not options:
            pool = slower or candidates
            lowest = min(c[3] for c in pool)
            options = [c for c in pool if c[3] == lowest]
        speed, error, axis, rate, reverse = min(options, key=score)
        previous = rate
        modes.append(dict(axis=axis, fovs=rate, bidirectional=reverse and level < 4,
                          long_swath=level == 5))
    return modes
