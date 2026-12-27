"""Relative-Z reflection survey. Never teach a position, home, or move XY."""
from contextlib import ExitStack
import json
import math
from pathlib import Path
import time

import cv2
import numpy as np

from uscope.cal.dataset import microscope_meta
from uscope.objective_eval.run import _output_path, slug
from uscope.scripting import ScriptJob, TestAborted
from uscope.microscope import MicroscopeStop

# Empirical offsets from the VMU / OBJ-035 survey. These are stage coordinates,
# not distances to optical surfaces. Never extend the explored envelope.
PLANES = ((-1.50, "Secondary dot"), (-.75, "Slide texture"),
          (-.50, "Rectangular mark"), (.50, "Grain"),
          (1.50, "Dark spots"), (2.50, "Iris outline"))
MIN_Z, MAX_Z = PLANES[0][0], PLANES[-1][0]


def offsets(values):
    values = sorted(values)
    if not values or any(not MIN_Z <= v <= MAX_Z or v == 0 for v in values):
        raise ValueError("Select nonzero offsets between −1.500 and +2.500 mm.")
    if len(set(values)) != len(values):
        raise ValueError("Select distinct Z offsets.")
    return values


def preview(frame, label):
    """Display only. Keep contrast enhancement out of the saved measurements."""
    a = np.asarray(frame.data if frame.data is not None else frame.image)
    g = a[:, :, 1] if a.ndim == 3 else a
    h, w = g.shape
    tile = cv2.resize(g, (480, max(1, round(480*h/w))),
                      interpolation=cv2.INTER_AREA).astype(np.float32)
    base = cv2.GaussianBlur(tile, (0, 0), 9.6)
    tile = np.clip(130 + 600*(tile-base)/np.maximum(base, 1), 0, 255)
    tile = cv2.copyMakeBorder(tile.astype(np.uint8), 34, 0, 0, 0,
                              cv2.BORDER_CONSTANT)
    cv2.putText(tile, label, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, .6, 255, 1,
                cv2.LINE_AA)
    return tile


class ReflectionJob(ScriptJob):
    def __init__(self, session, host, root, values, label, notes):
        super().__init__(session, host=host)
        self.root = Path(root)
        self.values = offsets(values)
        self.label = label
        self.notes = notes
        self.path = None
        self.error = None
        self.returned = False

    def plan(self):
        motion = self.session.motion
        self.origin = self.session.motion_thread.pos()
        self.eps = motion.epsilon().get("z", 0)
        z = self.origin.get("z")
        if z is None or not math.isfinite(z) or not 0 < self.eps < .01:
            raise ValueError("A calibrated Z stage is required.")
        limits = motion.get_soft_limits()
        bounds = [limits[key].get("z") for key in ("mins", "maxs")]
        if any(v is None or not math.isfinite(v) for v in bounds):
            raise ValueError("Configure both Z soft limits before capturing.")
        for delta in [0] + self.values:
            motion.check_valid_position({"z": z + delta})
        ordered = sorted([0] + self.values)
        if any(b-a < self.eps*.99 for a, b in zip(ordered, ordered[1:])):
            raise ValueError("Offsets are too close for this Z stage.")
        self.z = z

    def move(self, delta):
        # Fixed number of bounded moves. No implicit backlash excursion.
        mt = self.session.motion_thread
        target = self.origin["z"] + delta
        start = self.z
        steps = math.ceil(abs(target-start)/.25)
        for i in range(1, steps+1):
            self.check_running()
            z = start + (target-start)*i/steps
            self.session.motion.check_valid_position({"z": z})
            mt.move_absolute({"z": z}, block=True, backlash=False, velocity=.65)
            self.check_running()
            self.z = mt.pos()["z"]
            if not math.isfinite(self.z) or abs(self.z-z) > self.eps*1.01:
                raise ValueError(f"Z readback {self.z} mm disagrees with {z} mm.")

    def record(self, status):
        self.meta.update(status=status, returned=self.returned)
        tmp = self.path / "manifest.tmp"
        tmp.write_text(json.dumps(self.meta, indent=2, default=str)+"\n")
        tmp.replace(self.path / "manifest.json")

    def capture(self, wh):
        self.path = _output_path(self.root, "reflections_" +
                                 slug(self.label, "slide"))
        self.path.mkdir(parents=True)
        self.meta = dict(microscope_meta(self.session.microscope, plugin=self),
                         kind="reflections", label=self.label, notes=self.notes,
                         origin_mm=self.origin, offsets_mm=self.values,
                         raw_wh=wh, frames=[])
        self.log(f"Reflection capture {self.path}")
        self.record("running")
        tiles = []
        sequence = [("reference", 0)] + [
            (f"z{v:+.3f}mm", v) for v in self.values] + [("return", 0)]
        for i, (name, delta) in enumerate(sequence):
            self.check_running()
            self.host.progress(i/len(sequence), f"{i+1}/{len(sequence)}   {name}")
            if name == "return" and self.values[0] < 0 < self.values[-1]:
                # Finish from below within the confirmed travel envelope.
                self.move(max(-.05, self.values[0]))
            self.move(delta)
            self.returned = name == "return"
            self.sleep(.85)
            self.wait_imaging_ok()
            self.check_running()
            frame = self.imager().get(recover_errors=False, timeout=5.)
            self.check_running()
            size = (frame.data.shape[1::-1] if frame.data is not None
                    else frame.image.size)
            if size != wh:
                raise ValueError("Expected a full sensor frame of %s" % (wh,))
            pos = self.session.motion_thread.pos()
            if not abs(pos["z"] - self.origin["z"] - delta) <= self.eps*1.01:
                raise ValueError("Stage moved during exposure.")
            filename = f"{i:02d}_{name}.png"
            entry = dict(file=filename, offset_mm=delta, position_mm=pos,
                         timestamp=time.time(),
                         settings=self.imager_get_disp_properties(),
                         pixel_format=getattr(frame, "pixel_format", None),
                         bit_depth=getattr(frame, "bit_depth", None),
                         bayer_pattern=getattr(frame, "bayer_pattern", None))
            frame.save(str(self.path / filename))
            self.meta["frames"].append(entry)
            self.record("running")
            tiles.append(preview(frame, name))
        if len(tiles) % 2:
            tiles.append(np.zeros_like(tiles[0]))
        sheet = np.vstack([np.hstack(tiles[i:i+2]) for i in range(0, len(tiles), 2)])
        if not cv2.imwrite(str(self.path / "contrast-preview.png"), sheet):
            raise IOError("Could not save the contrast preview.")

    def run_job(self):
        try:
            self.check_running()
            self.plan()
            with ExitStack() as restore:
                imager = self.session.usc.imager
                sizes = self.imager_get_resolutions()
                if sizes and tuple(imager.raw_wh()) != tuple(sizes[0]):
                    old = self.imager_get_resolution_selection()
                    self.imager_set_resolution(sizes[0])
                    restore.callback(self.imager_set_resolution, old)
                if imager.crop_tblr():
                    self.imager_set_crop_enabled(False)
                    restore.callback(self.imager_set_crop_enabled, True)
                wh = tuple(imager.raw_wh())
                if imager.crop_tblr() or (sizes and wh != tuple(sizes[0])):
                    raise ValueError("Could not switch to the full sensor.")
                if self.session.imager_properties.auto_exposure_enabled():
                    raise ValueError("Turn off auto exposure before capture.")
                self.capture(wh)
            self.record("complete")
        except (MicroscopeStop, TestAborted):
            if self.path and hasattr(self, "meta"):
                self.record("stopped")
            raise
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
            self.log(f"Reflection capture failed: {self.error}")
            if self.path and hasattr(self, "meta"):
                self.meta["error"] = self.error
                self.record("failed")
            self.fail(self.error)
