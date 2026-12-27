"""Continuous X or Y sweeps, retiled onto the ordinary panorama grid."""

from collections import defaultdict
import math
import time

import numpy as np
import psutil
from PIL import Image

from uscope.imager import pixel_format
from uscope.imager.image_sequence import CapturedImage
from uscope.minimap import (PositionTimeline, PushbroomRow, canonical_frame,
                            fit_latency, row_axis, row_across)
from uscope.motion.hal import trapezoid_time
from uscope.pushbroom import TSETTLE, Sweeper, sweep_direction, sweep_velocity

DEFAULT_FOVS = 0.5
# Keep about eight frames per field. Bound the number of full-size frames
# retained even on long wafer chords or if the stage stalls.
SAMPLES = 8
BUFFER_BYTES = 384 * 1024**2


def frame_limit(size):
    # At 4K the default fits only a single pair of tiles. Use spare RAM
    # for longer sweeps, leaving room for the camera pipeline and mosaic.
    budget = min(4 * BUFFER_BYTES, psutil.virtual_memory().available // 6)
    return min(100, budget // (4 * math.prod(size)))


class PlacementError(ValueError):
    """A complete section was acquired but cannot be placed reliably."""


def validate(pc, camera=None):
    if "pushbroom" not in pc:
        return
    if camera is not None:
        if camera.remote():
            raise ValueError("Pushbroom requires a local camera")
        fmt = camera.get_capture_format()
        if pixel_format.is_valid(fmt) and (pixel_format.is_raw(fmt)
                                           or pixel_format.is_16bit(fmt)):
            raise ValueError("Select 8-bit RGB before using pushbroom")
    imager = pc["imager"]
    if ("hdr" in imager or any(k in pc for k in (
            "points-stacker", "stacker-drift", "image-stabilization"))):
        raise ValueError("Turn off HDR, focus stacking and image stabilization "
                         "before using pushbroom")
    if imager.get("get_mode", "processed") != "processed":
        raise ValueError("Pushbroom needs processed RGB capture")
    speed = pc["pushbroom"].get("fovs", DEFAULT_FOVS)
    if not 0 < speed <= 12:
        raise ValueError("Invalid pushbroom speed")
    latency = pc["pushbroom"].get("latency_s", 0.)
    if not isinstance(latency, (int, float)) or not -.1 <= latency <= .5:
        raise ValueError("Invalid pushbroom frame latency")
    readout = pc["pushbroom"].get("readout_ms", 0.)
    if not isinstance(readout, (int, float)) or not abs(readout) <= 1000:
        raise ValueError("Invalid pushbroom readout time")
    axis = pc["pushbroom"].get("axis", "x")
    if not isinstance(pc["pushbroom"].get("bidirectional", False), bool):
        raise ValueError("Invalid bidirectional setting")
    if axis not in ("x", "y"):
        raise ValueError("Pushbroom axis must be x or y")
    sensor_axis = pc["pushbroom"].get("readout_axis", "y")
    if sensor_axis not in ("x", "y"):
        raise ValueError("Invalid sensor readout axis")
    if speed > 2 and axis != sensor_axis and not (
            pc["pushbroom"].get("auto") and readout == 0):
        label = "Y columns" if sensor_axis == "y" else "X rows"
        raise ValueError("For speeds above 2 fields/s select " + label)
    cfg = pc.get("points-xy3p", {})
    if cfg.get("refocus"):
        raise ValueError("Turn off corner autofocus for pushbroom")
    if "corners" in cfg:
        other, across = ("lr", "y") if axis == "x" else ("ul", "x")
        a, b = (cfg["corners"][k] for k in ("ll", other))
        if any(abs((a.get(k) or 0) - (b.get(k) or 0)) > 1e-6
               for k in (across, "z")):
            raise ValueError(f"Pushbroom {axis.upper()} sweeps need equal "
                             f"{across.upper()} and Z at LL and {other.upper()}")


def peak_delta(values):
    """Parabolic interpolation around a local correlation maximum."""
    a, b, c = map(float, values)
    return .5 * (c - a) / max(1e-8, 2 * b - a - c)


def patch_shift(prev, gray):
    """Along and transverse motion of a distinct patch in preview pixels."""
    import cv2

    h, w = gray.shape
    x, y = w // 20, h // 12
    # With a slow camera the first patch can move partially out of view.
    # Allow a narrower template in that case.
    for right in (w // 2, w // 3):
        patch = prev[y:h - y, x:right]
        if patch.std() < 1:
            continue
        score = cv2.matchTemplate(gray, patch, cv2.TM_CCOEFF_NORMED)
        _, best, _, (u, v) = cv2.minMaxLoc(score)
        if best < .4 or abs(v - y) > h / 20 or u < x - .02 * w:
            continue
        if not 0 < u < score.shape[1] - 1:
            continue
        delta = peak_delta(score[v, u - 1:u + 2])
        # Blurred patches need a clearer lead over the runner-up.
        vertical = score[max(0, v-1):v+2, u].tolist()
        score[:, max(0, u - 5):u + 6] = -1
        if score.max() <= best - (.02 if best >= .65 else .08):
            dy = 0.
            if 0 < v < score.shape[0] - 1:
                dy = peak_delta(vertical)
            return u + delta - x, v + dy - y
    return None


def optical_positions(proxy, row, view, log=None, transverse=None):
    """Check placement independently of stage latency during acceleration.

    Match a patch in the trailing half of each frame against the next.
    Trust a chain only if all matches are distinct and the integrated travel
    agrees with the known endpoints. Otherwise retain minimap placement.
    """
    import cv2

    start, end = row["start"], row["end"]
    w = proxy[0][1].shape[1]
    if w < 96 or abs(end - start) < .25 * view:
        return None
    track = [0.]
    cross = [0.]
    prev = None
    for _, rgb in proxy:
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        # Normalize to a sample moving right.
        if start < end:
            gray = np.ascontiguousarray(gray[:, ::-1])
        if prev is not None:
            shift = patch_shift(prev, gray)
            if shift is None:
                return None
            track.append(track[-1] + shift[0])
            cross.append(cross[-1] - shift[1])
        prev = gray
    expected = abs(end - start) * w / view
    if abs(track[-1] - expected) > .035 * expected:
        if log:
            log("WARNING: measured image travel differs from stage travel "
                "by %.1f%%. Check the objective scale and motion blur." %
                (100 * abs(track[-1] / expected - 1)))
        return None
    if transverse is not None:
        # A small angle between camera and stage axes is real motion.
        # Center the track while retaining its slope.
        offsets = np.array(cross) - np.median(cross)
        if np.max(np.abs(offsets)) < .06 * proxy[0][1].shape[0]:
            transverse.extend(offsets * view / w)
    return [start + (end - start) * x / track[-1] for x in track]


def seam_shift(a, b, step):
    """Subpixel displacement at the proposed strip join in two gray previews.

    Search near the predicted overlap, where distortion matters to the
    output. Require distinct peaks agreeing across multiple patches. A
    single repetitive line or a dust speck must not steer the sweep.
    """
    import cv2

    h, w = a.shape
    margin = min(30, w // 16, h // 10)
    x = round((w + step) / 2)
    target = x - round(step)
    radius = min(w // 8, x, w - x, target - margin, w - target - margin)
    if radius < 10 or margin < 3:
        return None
    hits = []
    bounds = np.linspace(margin, h - margin, 6, dtype=int)
    for lo, hi in zip(bounds, bounds[1:]):
        patch = a[lo:hi, x-radius:x+radius]
        if patch.std() < 1.4:
            continue
        search = b[lo-margin:hi+margin, target-radius-margin:target+radius+margin]
        scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, (u, v) = cv2.minMaxLoc(scores)
        if score < .55 or max(abs(u-margin), abs(v-margin)) >= margin-1:
            continue
        du = peak_delta(scores[v, u-1:u+2])
        dv = peak_delta(scores[v-1:v+2, u])
        scores[max(0, v-5):v+6, max(0, u-5):u+6] = -1
        if score - scores.max() >= .02:
            hits.append((x - target + margin - u - du, margin - v - dv))
    if len(hits) < 2:
        return None
    hits = np.array(hits)
    distance = np.linalg.norm(hits[:, None] - hits[None, :], axis=2)
    cluster = distance < 1.4
    good = cluster[cluster.sum(axis=1).argmax()]
    if good.sum() < max(2, len(hits) / 2):
        return None
    return hits[good].mean(axis=0)


def refine_positions(proxy, row, view, xs):
    """Refine both axes without changing the planned length or direction."""
    import cv2

    if len(xs) < 2 or row["end"] == row["start"] or any(x is None for x in xs):
        return xs, []
    h, w = proxy[0][1].shape[:2]
    scale = w / view
    shifts = []
    count = 0
    prev = cv2.cvtColor(proxy[0][1], cv2.COLOR_RGB2GRAY)
    for step, (_, rgb) in zip(np.diff(xs) * scale, proxy[1:]):
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        shift = seam_shift(prev, gray, step)
        if shift is None:
            shift = (step, 0.)
        else:
            count += 1
        shifts.append(shift)
        prev = gray
    # Keep the stage estimate when most matches are ambiguous or the
    # integrated displacement is inconsistent with the planned travel.
    if count < len(shifts) * .7:
        return xs, []
    track = np.vstack(((0., 0.), np.cumsum(shifts, axis=0)))
    length = row["end"] - row["start"]
    if abs(track[-1, 0] / (length * scale) - 1) > .05:
        return xs, []
    centers = row["start"] + length * track[:, 0] / track[-1, 0]
    # A small angle between camera and stage axes is real motion.
    # Center the track while retaining its slope.
    offsets = track[:, 1] - np.median(track[:, 1])
    if np.max(np.abs(offsets)) > .06 * h:
        return xs, []
    return centers.tolist(), (offsets / scale).tolist()


def readout_fractions(proxy, timeline, latency, readout, view, axis="y"):
    """Fraction of a field traversed while the sensor reads it.

    Average over a short window to suppress stage timestamp jitter. The
    two endpoint exposures are stationary, regardless of arrival lag.
    """
    times = np.array([t for t, _ in proxy]) - latency
    positions = np.array(timeline.xys)[:, "xy".index(axis)]
    before = np.interp(times - .05, timeline.ts, positions)
    after = np.interp(times + .05, timeline.ts, positions)
    fractions = (after - before) * readout / (.1 * view)
    fractions[[0, -1]] = 0.
    if np.max(abs(fractions)) > .25:
        raise PlacementError("Excessive rolling shutter distortion")
    return fractions


def rectify_preview(rgb, fraction, axis="y"):
    """Undo compression before correlating parallel sweeps."""
    import cv2

    if abs(fraction) < .0001:
        return rgb
    h, w = rgb.shape[:2]
    matrix = np.float32([[1., 0., 0.], [0., 1 - fraction, fraction * h / 2]])
    if axis == "x":
        matrix = np.float32([[1 + fraction, 0., -fraction * w / 2], [0., 1., 0.]])
    return cv2.warpAffine(rgb, matrix, (w, h),
                          borderMode=cv2.BORDER_REPLICATE)


def corrected_strip(image, lo, hi, offset, across, travel, axis):
    """Sample a center strip once, with subpixel alignment.

    travel is signed stage travel in pixels during top-to-bottom readout
    of the displayed frame. After rotating a Y sweep clockwise, later
    sensor rows are on the left. This changes scale instead of shear.
    """
    import cv2

    w, h = image.size
    x = np.arange(lo, hi, dtype=np.float32) - offset
    y = np.arange(h, dtype=np.float32)
    # Fade transverse correction at the outer edges. Never invent a
    # band of pixels by shifting the sensor footprint off the sample.
    if across:
        edge = np.minimum(y, h - 1 - y)
        y -= across * np.minimum(1, edge / (.1 * h))
    if axis == "y":
        x = (x - w / 2) / (1 - travel / w) + w / 2
    mx, my = np.meshgrid(x.astype(np.float32, copy=False), y)
    if axis == "x" and travel:
        mx -= travel * (my / h - .5)
    return Image.fromarray(cv2.remap(np.asarray(image), mx, my,
                                     cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_REPLICATE))


def render(frames, xs, row, tiles, view, transverse=None, readout=0.,
           fractions=None, readout_axis="y"):
    """Paint minimap center strips in sweep coordinates. Return upright tiles."""
    start, end = row["start"], row["end"]
    axis = row_axis(row)
    direction = 1 if end > start else -1
    left = min(start, end)
    w, h = frames[0][1].image.size
    if axis == "y":
        w, h = h, w
    scale = w / view
    width = w + round(abs(end - start) * scale)
    canvas = Image.new("RGB", (width, h))
    covered = np.zeros(width, dtype=bool)
    # Discard duplicate or backwards estimates near the stationary ends.
    # The fitted positions are soft constraints. The two still frames,
    # however, cover the exact endpoints even when the fit drifts.
    xs = [start, *xs[1:-1], end]
    placed = [0]
    for i, x in enumerate(xs[1:-1], 1):
        if x is not None and direction * (x - xs[placed[-1]]) > 0 and (
                end - x) * direction > 0:
            placed.append(i)
    placed.append(len(frames) - 1)
    strips = PushbroomRow(start, end, direction)
    centers = [xs[i] for i in placed]
    for j, lo, hi in strips.strips(centers, w, 1 / scale):
        i = placed[j]
        image = frames[i][1].image
        if axis == "y":
            image = image.transpose(Image.Transpose.ROTATE_270)
        x = (xs[i] - left) * scale
        offset = round(x)
        travel = 0.
        if fractions is not None:
            travel = w * fractions[i]
        elif readout and 0 < j < len(placed) - 1:
            # Centered difference gives the local velocity, including
            # acceleration. The two endpoint frames were taken at rest.
            dt = frames[placed[j+1]][0] - frames[placed[j-1]][0]
            if dt > 0:
                travel = readout * scale * (centers[j+1] - centers[j-1]) / dt
                if abs(travel) > .15 * w:
                    travel = 0.
        across = transverse[i] * scale if transverse else 0.
        if travel or abs(across) > .01:
            # In canonical coordinates parallel readout causes scale,
            # perpendicular readout causes shear. X increases rightward,
            # while Y increases upward in the original frame.
            parallel = axis == readout_axis
            if parallel and axis == "x":
                travel = -travel
            strip = corrected_strip(image, lo, hi, x - offset, across, travel,
                                    "y" if parallel else "x")
        else:
            strip = image.crop((lo, 0, hi, h))
        canvas.paste(strip, (offset + lo, 0))
        covered[offset + lo:offset + hi] = True
    if not covered.all():
        raise PlacementError("Gap in pushbroom coverage. Reduce sweep speed.")
    for pos, _, _ in tiles:
        x = round((pos[axis] - left) * scale)
        tile = canvas.crop((x, 0, x + w, h))
        if axis == "y":
            tile = tile.transpose(Image.Transpose.ROTATE_90)
        yield CapturedImage(tile, meta=dict(frames[0][1].meta or {}),
                            microscope=frames[0][1].microscope)


class PanoramaSweeper(Sweeper):
    """Use the planner's resolution and corrections throughout the sweep."""

    def __init__(self, planner):
        # The planner already owns camera geometry. Only the motion thread
        # and imager are needed from the shared sweep interface.
        session = planner.microscope
        pc = planner.pc.j
        self.axis = pc["pushbroom"].get("axis", "x")
        self.size = tuple(planner.imager.wh())
        view = pc["imager"]["x_view"]
        if self.axis == "y":
            view *= self.size[1] / self.size[0]
        motion = session.motion_thread.motion
        velocity = sweep_velocity(motion, view,
                                  pc["pushbroom"].get("fovs", DEFAULT_FOVS),
                                  axes=(self.axis,))
        super().__init__(session, dict(velocity=velocity, x_view=view),
                         log=planner.log)
        self.planner = planner
        self.args["min_contrast"] = 20
        self.direction = sweep_direction(motion, self.axis)
        self.args["bidirectional"] = pc["pushbroom"].get("bidirectional", False)
        self.latency = session.usc.imager.frame_latency()
        self.readout = pc["pushbroom"].get("readout_ms", 0.) * .001
        self.readout_axis = pc["pushbroom"].get("readout_axis", "y")
        if self.axis == self.readout_axis and self.readout:
            self.latency = max(session.usc.imager.pushbroom_latency(),
                               .5 * abs(self.readout))
        self.latency = pc["pushbroom"].get("latency_s", self.latency)
        self.initial_latency = self.latency
        self.extended = velocity / view > 2 or pc["pushbroom"].get("long_swath", False)
        if self.extended:
            self.acceleration = motion.get_max_accelerations()[self.axis]
        self.limit = frame_limit(self.size)
        self.interval = view / (velocity * SAMPLES)
        self.log("Pushbroom %s %.3f mm/s, %u x %u, readout %.2f ms" %
                 (self.axis.upper(), velocity, *self.size, self.readout * 1000))

    def read_frame(self):
        self.planner.se.poll()
        self.planner.check_running()
        cap = self.planner.imager.get_processed(recover_errors=False,
                                                 snapshot_timeout=5.0)
        if cap.has_data() or cap.image.size != self.size or cap.image.mode != "RGB":
            raise ValueError("Pushbroom needs fixed resolution 8-bit RGB")
        return cap.t_arrival or time.time(), cap

    def grab(self, frames):
        t, cap = self.read_frame()
        if frames and t - frames[-1][0] < self.interval:
            return
        if len(frames) >= self.limit:
            raise ValueError("Pushbroom frame buffer full. Check stage speed.")
        frames.append((t, cap))

    def still(self, frames, latency):
        # Always include the settled endpoints regardless of sample interval.
        deadline = time.time() + TSETTLE + max(0, latency)
        while True:
            frame = self.read_frame()
            if time.time() > deadline + 5:
                raise TimeoutError("No fresh pushbroom frame")
            if frame[0] >= deadline:
                frames.append(frame)
                return

    def capture(self, tiles):
        # Only retry registration failures. These arise after the stage
        # stopped and before a single tile in this section has been emitted.
        try:
            yield from self.capture_once(tiles)
            return
        except PlacementError as exc:
            self.log("Pushbroom: %s Retrying section once at half speed." % exc)
        velocity, interval = self.args["velocity"], self.interval
        try:
            self.args["velocity"] = velocity / 2
            self.interval = interval * 2
            yield from self.capture_once(tiles)
        except PlacementError as exc:
            # A featureless patch on a large wafer must not invalidate hours
            # of previous rows. Only placement can trigger this path. Never
            # resume after a motion, stop, or camera exception.
            if not tiles or not self.planner.pc.j.get("points-xy3p", {}).get("wafer"):
                raise
            self.log("WARNING: %s Using stationary captures for %d wafer "
                     "tiles." % (exc, len(tiles)))
            for tile in tiles:
                yield from self.capture_once([tile])
        finally:
            self.args["velocity"], self.interval = velocity, interval

    def capture_once(self, tiles):
        planner = self.planner
        planner.check_yield()
        first = tiles[0][0]
        self.log("Pushbroom c%d r%d to c%d r%d" %
                 (*tiles[0][2], *tiles[-1][2]))
        planner.motion.move_absolute(first)
        row = dict(axis=self.axis, start=first[self.axis],
                   end=tiles[-1][0][self.axis])
        row[row_across(row)] = first[row_across(row)]
        if len(tiles) == 1:
            frames = []
            self.still(frames, self.latency)
            yield frames[0][1]
            return
        motion = self.session.motion_thread.motion
        timeline = PositionTimeline()

        def status(s):
            pos = s.get("pos", {})
            if "x" in pos and "y" in pos:
                timeline.add(time.time(), pos)

        motion.register_status_cb(status)
        try:
            status({"pos": first})
            if self.extended:
                # Allow for acceleration and status polling. A fixed
                # fields/s interval can fill the buffer before top speed.
                velocity = self.args["velocity"]
                duration = trapezoid_time(row["end"] - row["start"],
                                          velocity, self.acceleration)
                self.interval = max(self.args["x_view"] / (velocity * SAMPLES),
                                    (duration + .35) / (self.limit - 4))
            frames = self.sweep(planner.se, row, self.latency, timeline)
            if len(timeline.ts) < 3:
                raise ValueError("No position feedback during pushbroom sweep")
            timeline.hold(time.time())
        finally:
            motion.unregister_status_cb(status)
        w, h = self.size
        import cv2
        along = w if self.axis == "x" else h
        pw = min(along, 320 if self.axis == "y" and self.readout else 512)
        factor = pw / along
        size = round(w * factor), round(h * factor)
        proxy = [(t, cv2.resize(np.asarray(cap.image), size,
                               interpolation=cv2.INTER_LINEAR))
                 for t, cap in frames]
        view = self.args["x_view"]
        self.args["mm_per_pix"] = view / pw
        fractions = None
        if (self.axis == self.readout_axis and
                abs(self.readout * self.args["velocity"] / view) > .02):
            # At 4 fields/s the uncorrected optical travel differs by
            # ~6% from the stage, even with perfect frame matches.
            fractions = readout_fractions(proxy, timeline, self.latency,
                                          self.readout, view, self.axis)
            proxy = [(t, rectify_preview(rgb, fraction, self.axis))
                     for (t, rgb), fraction in zip(proxy, fractions)]
        canonical = [(t, canonical_frame(rgb, self.axis)) for t, rgb in proxy]
        cross = []
        xs = optical_positions(canonical, row, view, self.log, cross)
        if xs is not None:
            # Seed the next row with the measured latency even if this
            # row was placed optically. A poor initial guess can alias by
            # a whole strip when the next row has little texture.
            scale = self.args["mm_per_pix"]
            fit = fit_latency([t for t, _ in proxy], -np.diff(xs) / scale,
                              timeline, scale, row["start"], row["end"],
                              axis=self.axis)
            if fit is not None and fit[1] < .05 * view:
                self.latency = fit[0]
            method = "optical"
        else:
            # An isolated feature crossing an otherwise blank slide
            # cannot establish latency from acceleration at the ends.
            # Keep stage timing through blank regions instead of fitting
            # a delay to the fixed camera shading pattern.
            blank = 0
            for _, image in canonical:
                gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
                # Suppress pixel noise and ignore broad lighting gradients.
                smooth = cv2.blur(gray.astype(np.float32), (7, 7))
                detail = smooth - cv2.blur(smooth, (31, 31))
                if np.ptp(smooth) < self.args["min_contrast"] or (
                        smooth.std() < 7 and detail.std() < 1.25):
                    blank += 1
            if blank > len(frames) * .4:
                dim = "xy".index(self.axis)
                xs = np.interp([t - self.initial_latency for t, _ in frames],
                               timeline.ts, np.asarray(timeline.xys)[:, dim]).tolist()
                self.latency = self.initial_latency
                method = "sparse field, stage placement"
                dropped = 0
            else:
                xs, self.latency, _fit, dropped = self.place(
                    proxy, timeline, row, self.latency)
                method = "fused, %s rejected shifts" % dropped
            if dropped and dropped > len(frames) / 4:
                raise PlacementError("Uncertain strip placement (%d of %d "
                                     "shifts rejected). Check exposure, "
                                     "objective scale and speed." %
                                     (dropped, len(frames) - 1))
            # When a full optical chain fails, match only near the
            # predicted seams. Never replace an intact chain this way.
            xs, cross = refine_positions(canonical, row, view, xs)
        label = "r%d" % tiles[0][2][1] if self.axis == "x" else "c%d" % tiles[0][2][0]
        self.log("Pushbroom %s: %d frames, %.3f s latency, %s%s" %
                 (label, len(frames), self.latency, method,
                  ", aligned strips" if cross else ""))
        yield from render(frames, xs, row, tiles, view, cross, self.readout,
                          fractions, self.readout_axis)

    def iterate(self, points):
        # Fast and long-swath modes use more tiles per stage move.
        # Keep at least four exposures per field in the buffer budget.
        samples = SAMPLES // 2 if self.extended else SAMPLES
        count = (self.limit - 4) // samples + 1
        if count < 2:
            raise ValueError("Resolution too large for pushbroom buffer")
        position = self.planner.motion.pos()
        # Wafer masks can omit either end of every row or column.
        lines = defaultdict(list)
        for tile in points.gen_pos_ll_ul():
            lines[tile[2][1 if self.axis == "x" else 0]].append(tile)
        # On a circular mask the first row may start in the middle of
        # the wafer. First-seen column order would repeatedly cross the
        # whole disk. Preserve the first row's intended X direction.
        if self.axis == "y":
            keys = list(lines)
            reverse = len(keys) > 1 and keys[1] < keys[0]
            groups = (lines[k] for k in sorted(keys, reverse=reverse))
        else:
            groups = lines.values()
        for index, group in enumerate(groups):
            # Reverse whole lines, never individual buffer sections.
            direction = self.direction
            if self.args.get("bidirectional") and index % 2:
                direction *= -1
            tiles = sorted(group, key=lambda t: direction * t[0][self.axis])
            # At ~1.6% sensor tilt, six transverse fields of travel
            # consume +/-5% of the height. Keep the cross-track fit
            # within its margin even on a wide, uncropped sensor.
            if self.readout:
                w, h = self.size
                aspect = h / w if self.axis == "x" else w / h
                span = (11 if self.extended else 6) * aspect * self.args["x_view"]
            i = 0
            while i < len(tiles):
                chunk = tiles[i:i + count]
                if self.readout:
                    start = chunk[0][0][self.axis]
                    while len(chunk) > 2 and abs(
                            chunk[-1][0][self.axis] - start) > span:
                        chunk.pop()
                i += len(chunk)
                for (pos, _, (col, row)), image in zip(chunk, self.capture(chunk)):
                    points.itered_xy_points += 1
                    yield ({"filename_part": points.filename_part(col, row)},
                           dict(col=col, row=row, sweep_image=image,
                                sweep_position={**position, **pos}))
