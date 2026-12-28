"""Shared IR ring recipe. Callers provide a planner-gated raw frame reader."""
from contextlib import contextmanager
import json
from pathlib import Path

import cv2
import numpy as np

from uscope.imagep.ir_die import ir_plane, led_pairs
from uscope.imager.ir_guard import guard


class IRPairCapture:
    def __init__(self, ring, imager, recipe, read_frame, poll, *,
                 pattern=None, progress=None):
        self.ring = ring
        self.imager = imager
        self.recipe = recipe
        self.read_frame = read_frame
        self.poll = poll
        self.pattern = pattern
        self.progress = progress
        self.restore_pending = False
        self.pairs = led_pairs(recipe["die_axis"])

    @contextmanager
    def powered(self):
        self.poll()
        old = self.ring.iref() if self.recipe["die_current"] else None
        with guard(self.ring, old), self._drive(old):
            yield

    @contextmanager
    def _drive(self, old):
        try:
            if old is not None:
                self.ring.off()
                self.restore_pending = True
                self.ring.set_current_ma(24)
            self.current_ma = self.ring.current_ma()
            yield
        finally:
            try:
                self.ring.off()
            finally:
                if old is not None:
                    self.ring.set_iref(old)
                    self.restore_pending = False
                self.imager.properties_changed()
                if self.pattern:
                    self.pattern(set(), [0] * 24, 0)

    def illuminate(self, lit):
        self.poll()
        level = self.recipe["brightness"]
        pixels = [level if i in lit else 0 for i in range(1, 25)]
        self.ring.set_pwms(pixels)
        self.ring.enable()
        # Stamp only after the USB reply, as for an HDR property change.
        self.imager.properties_changed()
        if self.pattern:
            self.pattern(set(lit), pixels, level)
        self.expected = pixels

    def plane(self):
        self.poll()
        frame = self.read_frame()
        if frame.has_data() or frame.image.mode != "RGB":
            raise ValueError("IR capture requires 8-bit RGB, not a native depth preview")
        st = self.ring.status()
        if st["fault"] != "none" or not st["en"] or self.ring.pwms() != self.expected:
            raise RuntimeError("Unexpected IR ring state during capture")
        return ir_plane(np.asarray(frame.image))

    def capture(self, directory, camera, *, position=None):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=False)
        means = []
        n = self.recipe["die_frames"]
        for axis, lit in enumerate(self.pairs):
            self.illuminate(lit)
            for i in range(n):
                plane = self.plane()
                if i == 0:
                    total = plane
                else:
                    total += plane
                if self.progress:
                    self.progress((axis * n + i + 1) / (2 * n + 1),
                                  "LEDs %u + %u, frame %u / %u" % (*lit, i + 1, n))
            means.append(total / n)
        # Write the manifest last. An interrupted pair is never a complete tile.
        for i, mean in enumerate(means, 1):
            self.poll()
            path = directory / f"pair_{i}.png"
            if not cv2.imwrite(str(path), np.rint(mean * 257).astype(np.uint16)):
                raise OSError(f"Could not write {path}")
        meta = dict(pairs=self.pairs, pwm=self.recipe["brightness"], frames=n,
                    current_ma=self.current_ma, camera=camera,
                    strong_mask=self.recipe.get("strong_mask", False),
                    plane="2x2 mean of red and blue, PNG pair values / 257")
        if position is not None:
            meta["position"] = position
        tmp = directory / ".capture.json"
        tmp.write_text(json.dumps(meta, indent=2, default=str))
        tmp.replace(directory / "capture.json")
        return means
