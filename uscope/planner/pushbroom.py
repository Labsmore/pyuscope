"""Continuous X sweeps, retiled onto the ordinary panorama grid."""

from itertools import groupby
import math
import time

import numpy as np
import psutil
from PIL import Image

from uscope.imager import pixel_format
from uscope.imager.image_sequence import CapturedImage
from uscope.minimap import PositionTimeline, PushbroomRow, fit_latency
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
    if not 0 < speed <= 2:
        raise ValueError("Invalid pushbroom speed")
    cfg = pc.get("points-xy3p", {})
    if cfg.get("refocus"):
        raise ValueError("Turn off corner autofocus for pushbroom")
    if "corners" in cfg:
        a, b = (cfg["corners"][k] for k in ("ll", "lr"))
        if any(abs((a.get(k) or 0) - (b.get(k) or 0)) > 1e-6
               for k in ("y", "z")):
            raise ValueError("Pushbroom needs horizontal rows with equal left "
                             "and right Y and Z")


def patch_shift(prev, gray):
    """Horizontal motion of an unambiguous patch, in preview pixels."""
    import cv2

    h, w = gray.shape
    x, y = w // 20, h // 12
    # With a slow camera the first patch can move partially out of view.
    # Allow a narrower template in that case.
    for right in (w // 2, w // 3):
        patch = prev[y:h - y, x:right]
        if patch.std() < 3:
            continue
        score = cv2.matchTemplate(gray, patch, cv2.TM_CCOEFF_NORMED)
        _, best, _, (u, v) = cv2.minMaxLoc(score)
        if best < .4 or abs(v - y) > h / 20 or u < x - .02 * w:
            continue
        if not 0 < u < score.shape[1] - 1:
            continue
        a, b, c = map(float, score[v, u - 1:u + 2])
        delta = .5 * (c - a) / max(1e-8, 2 * b - a - c)
        # Blurred patches need a clearer lead over the runner-up.
        score[:, max(0, u - 5):u + 6] = -1
        if score.max() <= best - (.02 if best >= .65 else .08):
            return u + delta - x
    return None


def optical_positions(proxy, row, view, log=None):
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
            track.append(track[-1] + shift)
        prev = gray
    expected = abs(end - start) * w / view
    if abs(track[-1] - expected) > .035 * expected:
        if log:
            log("WARNING: measured image travel differs from stage travel "
                "by %.1f%%. Check the objective scale and motion blur." %
                (100 * abs(track[-1] / expected - 1)))
        return None
    return [start + (end - start) * x / track[-1] for x in track]


def render(frames, xs, row, tiles, view):
    """Paint the same center strips as minimap, at full scan resolution."""
    start, end = row["start"], row["end"]
    direction = 1 if end > start else -1
    left = min(start, end)
    w, h = frames[0][1].image.size
    scale = w / view
    width = w + round(abs(end - start) * scale)
    canvas = Image.new("RGB", (width, h))
    covered = np.zeros(width, dtype=bool)
    # Discard duplicate or backwards estimates near the stationary ends.
    placed = [(start, frames[0][1])]
    for x, (_, frame) in zip(xs[1:-1], frames[1:-1]):
        if x is not None and direction * (x - placed[-1][0]) > 0 and (
                end - x) * direction > 0:
            placed.append((x, frame))
    placed.append((end, frames[-1][1]))
    strips = PushbroomRow(start, end, direction)
    for i, lo, hi in strips.strips([x for x, _ in placed], w, 1 / scale):
        x, frame = placed[i]
        offset = round((x - left) * scale)
        canvas.paste(frame.image.crop((lo, 0, hi, h)), (offset + lo, 0))
        covered[offset + lo:offset + hi] = True
    if not covered.all():
        raise PlacementError("Gap in pushbroom coverage. Reduce sweep speed.")
    for pos, _, _ in tiles:
        x = round((pos["x"] - left) * scale)
        yield CapturedImage(canvas.crop((x, 0, x + w, h)),
                            meta=dict(frames[0][1].meta or {}),
                            microscope=frames[0][1].microscope)


class PanoramaSweeper(Sweeper):
    """Use the planner's resolution and corrections throughout the sweep."""

    def __init__(self, planner):
        # The planner already owns camera geometry. Only the motion thread
        # and imager are needed from the shared sweep interface.
        session = planner.microscope
        pc = planner.pc.j
        view = pc["imager"]["x_view"]
        motion = session.motion_thread.motion
        velocity = sweep_velocity(motion, view,
                                  pc["pushbroom"].get("fovs", DEFAULT_FOVS))
        super().__init__(session, dict(velocity=velocity, x_view=view),
                         log=planner.log)
        self.planner = planner
        self.direction = sweep_direction(motion)
        self.latency = session.usc.imager.frame_latency()
        self.size = tuple(planner.imager.wh())
        self.limit = frame_limit(self.size)
        self.interval = view / (velocity * SAMPLES)
        self.log("Pushbroom %.3f mm/s, %u x %u" % (velocity, *self.size))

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
        self.log("Pushbroom r%d, c%d to c%d" %
                 (tiles[0][2][1], tiles[0][2][0], tiles[-1][2][0]))
        planner.motion.move_absolute(first)
        row = dict(start=first["x"], end=tiles[-1][0]["x"], y=first["y"])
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
            frames = self.sweep(planner.se, row, self.latency, timeline)
            if len(timeline.ts) < 3:
                raise ValueError("No position feedback during pushbroom sweep")
            timeline.hold(time.time())
        finally:
            motion.unregister_status_cb(status)
        w, h = self.size
        pw = min(w, 512)
        proxy = [(t, np.asarray(cap.image.resize((pw, round(h * pw / w)),
                                                  Image.Resampling.BILINEAR)))
                 for t, cap in frames]
        view = self.args["x_view"]
        self.args["mm_per_pix"] = view / pw
        xs = optical_positions(proxy, row, view, self.log)
        if xs is not None:
            # Seed the next row with the measured latency even if this
            # row was placed optically. A poor initial guess can alias by
            # a whole strip when the next row has little texture.
            scale = self.args["mm_per_pix"]
            fit = fit_latency([t for t, _ in proxy], -np.diff(xs) / scale,
                              timeline, scale, row["start"], row["end"])
            if fit is not None and fit[1] < .05 * view:
                self.latency = fit[0]
            method = "optical"
        else:
            xs, self.latency, _fit, dropped = self.place(
                proxy, timeline, row, self.latency)
            method = "fused, %s rejected shifts" % dropped
            if dropped and dropped > len(frames) / 4:
                raise PlacementError("Uncertain strip placement (%d of %d "
                                     "shifts rejected). Check exposure, "
                                     "objective scale and speed." %
                                     (dropped, len(frames) - 1))
        self.log("Pushbroom r%d: %d frames, %.3f s latency, %s" %
                 (tiles[0][2][1], len(frames), self.latency, method))
        yield from render(frames, xs, row, tiles, view)

    def iterate(self, points):
        count = (self.limit - 4) // SAMPLES + 1
        if count < 2:
            raise ValueError("Resolution too large for pushbroom buffer")
        position = self.planner.motion.pos()
        for _, group in groupby(points.gen_pos_ll_ul(), key=lambda t: t[2][1]):
            tiles = sorted(group, key=lambda t: self.direction * t[0]["x"])
            for i in range(0, len(tiles), count):
                chunk = tiles[i:i + count]
                for (pos, _, (col, row)), image in zip(chunk, self.capture(chunk)):
                    points.itered_xy_points += 1
                    yield ({"filename_part": points.filename_part(col, row)},
                           dict(col=col, row=row, sweep_image=image,
                                sweep_position={**position, **pos}))
