"""Post-move capture stability. Never used by autofocus or the preview loop."""
from collections import deque
from dataclasses import dataclass
import time

import cv2
import numpy as np

from uscope.imager.imager import ImageTimeout


@dataclass(frozen=True)
class CaptureSettling:
    mode: str = "hybrid"
    minimum: float = 0.4
    timeout: float = 7.0
    tolerance: float = 3.0
    on_timeout: str = "capture"


class StabilityWindow:
    """Register distributed features against one anchor to avoid chained drift."""

    def __init__(self, tolerance):
        self.tolerance = tolerance
        self.anchor = None
        self.positions = deque()

    def _start(self, gray, stamp):
        self.anchor = None
        self.positions.clear()
        # Absolute contrast floor prevents tracking read noise on blank fields.
        # Give each region a feature budget so a single busy corner
        # cannot crowd out the rest of the field.
        h, w = gray.shape
        if min(h, w) < 48:
            return False
        features = []
        for j in range(3):
            for i in range(3):
                x, y = i * w // 3, j * h // 3
                tile = gray[y:(j + 1) * h // 3, x:(i + 1) * w // 3]
                corners = cv2.goodFeaturesToTrack(tile, 12, 0.02, 9,
                                                  blockSize=5)
                if corners is None:
                    continue
                for point in corners[:, 0]:
                    patch = cv2.getRectSubPix(tile, (11, 11), tuple(point))
                    if patch.std() >= 6:
                        features.append(point + (x, y))
        pts = np.array(features, dtype=np.float32)
        if len(pts) < 6:
            return False
        self.anchor = gray
        self.points = pts
        self.positions.append((stamp, np.zeros(2)))
        return False

    def add(self, image, stamp):
        # Keep the threshold in incoming camera pixels at every resolution.
        scale = max(1, (max(image.size) + 959) // 960)
        gray = np.asarray(image.reduce(scale).convert("L"))
        if self.anchor is None or self.anchor.shape != gray.shape:
            return self._start(gray, stamp)

        tracked, status, error = cv2.calcOpticalFlowPyrLK(
            self.anchor, gray, self.points, None, winSize=(19, 19), maxLevel=2)
        ok = (status.ravel() == 1) & (error.ravel() < 15)
        delta = (tracked - self.points) * scale
        if ok.sum() < 6:
            return self._start(gray, stamp)
        shift = np.median(delta[ok], axis=0)
        inliers = ok & (np.linalg.norm(delta - shift, axis=1) <= self.tolerance)
        if (inliers.sum() < max(6, 0.7 * len(self.points))
                or np.ptp(self.points[inliers], axis=0).max() < 24
                or np.linalg.norm(shift) > 2 * self.tolerance):
            return self._start(gray, stamp)

        self.positions.append((stamp, shift))
        # Include the frame just before the window for low frame rate cameras.
        while len(self.positions) > 4 and self.positions[1][0] <= stamp - 0.4:
            self.positions.popleft()
        if len(self.positions) < 4 or stamp - self.positions[0][0] < 0.4:
            return False
        offsets = np.array([p for _, p in self.positions])
        return np.max(np.linalg.norm(offsets - offsets.mean(0),
                                     axis=1)) <= self.tolerance


def wait_stable(imager, settings, poll):
    """Return None on success or a reason for applying the timeout policy."""
    get_frame = getattr(imager, "settling_frame", None)
    if get_frame is None:
        return "camera does not provide live frames"
    tracker = StabilityWindow(settings.tolerance)
    deadline = time.monotonic() + settings.timeout
    previous = None
    received = False
    while time.monotonic() < deadline:
        poll()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            frame = get_frame(timeout=min(remaining, 1.0))
        except ImageTimeout:
            tracker = StabilityWindow(settings.tolerance)
            continue
        poll()
        stamp = time.monotonic()
        if stamp >= deadline:
            break
        arrival = getattr(frame, "t_arrival", None)
        if arrival is not None and previous is not None and arrival <= previous:
            continue
        previous = arrival
        received = True
        if tracker.add(frame.image, stamp) and time.monotonic() <= deadline:
            return None
    if not received:
        return "no fresh frames"
    if tracker.anchor is None:
        return "no reliable image features"
    return "image did not stabilize"
