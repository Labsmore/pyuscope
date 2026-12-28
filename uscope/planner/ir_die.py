"""ILR-USB panorama plugin. One planner image is one registered pair bundle."""
from contextlib import ExitStack
import json
from pathlib import Path

import numpy as np

from uscope.imagep import ir_focus
from uscope.imager.ir import IRPairCapture
from uscope.planner.plugins import PlannerKinematics


def validate(pc, imager):
    recipe = pc["ir_die"]
    if sum(key in pc for key in ("points-xy3p", "points-xy2p")) != 1 or imager.remote():
        raise ValueError("IR die capture requires a local XY scan")
    if ("hdr" in pc["imager"] or any(k in pc for k in
            ("pushbroom", "points-stacker", "image-stabilization", "stacker-drift"))
            or pc.get("points-xy3p", {}).get("refocus")):
        raise ValueError("Turn off HDR, stacking, stabilization, pushbroom and "
                         "corner autofocus for IR die capture")
    for key, lo, hi in [("brightness", 1, 255), ("die_frames", 1, 32),
                        ("die_axis", 1, 6), ("focus_radius_um", 0, 200)]:
        v = recipe.get(key)
        if type(v) is not int or not lo <= v <= hi:
            raise ValueError(f"IR die {key} must be an integer in {lo}..{hi}")
    for key in ("flip_x", "die_current", "strong_mask"):
        if key == "strong_mask" and key not in recipe:
            continue
        if type(recipe.get(key)) is not bool:
            raise ValueError(f"IR die {key} must be a boolean")


class PlannerIRDie(PlannerKinematics):
    def __init__(self, planner):
        super().__init__(planner)
        self.recipe = self.pc.j["ir_die"]
        self.files = {}
        self.focus = []
        self.count = 0
        self.cleanup = ExitStack()
        self.wh = None

    def frame(self):
        self.kinematics.wait_imaging_ok(capture_settings=self.capture_settings,
                                       poll=self.planner.check_yield)
        self.planner.check_yield()
        return self.imager.get_by_mode(mode="raw")

    def scan_begin(self, state):
        if self.dry:
            return
        device = getattr(self.microscope, "ir_ring", None)
        if device is None:
            raise ValueError("Connect the IR ring before starting the scan")
        ring, lock = device
        if not lock.acquire(blocking=False):
            raise RuntimeError("IR ring is busy")
        self.cleanup.callback(lock.release)
        if device is not self.microscope.ir_ring:
            raise RuntimeError("IR ring connection changed")
        props = self.pc.j["imager"].get("properties")
        if props:
            self.imager.set_properties(props)
        if self.imager.properties().auto_exposure_enabled():
            raise ValueError("IR die capture requires manual exposure and gain")
        self.camera = self.imager.get_properties()
        self.pair = IRPairCapture(ring, self.microscope.imager, self.recipe,
                                  self.frame, self.planner.check_yield)
        self.cleanup.callback(self.check_restore)
        self.cleanup.enter_context(self.pair.powered())
        self.root = Path(self.planner.out_dir) / "ir_pairs"
        self.root.mkdir()
        if self.recipe["focus_radius_um"]:
            self.map_focus()

    def check_restore(self):
        # Called after powered() exits and before releasing the device lock.
        if self.pair.restore_pending:
            self.microscope.ir_ring = None
            self.log("IR ring current restoration failed. Check current before reconnecting.")

    def map_focus(self):
        grid = next(iter(self.planner.pipeline.values()))
        base = self.motion.pos()["z"]
        points, indices = {}, {}
        for pos, ll, key in grid.gen_pos_ll_ul():
            points[key] = dict(pos, z=pos.get("z", base))
            indices[key] = ll
        radius = self.recipe["focus_radius_um"] / 1000
        offsets = np.linspace(radius, -radius, 9)
        measured = {}
        # One opposing pair avoids clipping surface marks under four LEDs.
        self.pair.illuminate(self.pair.pairs[1])
        sites = ir_focus.sample_grid(points)
        for index, key in enumerate(sites, 1):
            self.log(f"IR focus site {index}/{len(sites)} at {key}")
            self.planner.check_yield()
            pos = points[key]
            scores = []
            for offset in offsets:
                self.planner.check_yield()
                self.motion.move_absolute(dict(pos, z=pos["z"] + float(offset)))
                scores.append(ir_focus.texture(self.pair.plane(), self.pair.plane()))
            dz = ir_focus.peak(offsets, scores)
            valid = np.logical_and.reduce([v for v, _ in scores])
            curves = [np.percentile(values[valid], [50, 70, 85]).tolist()
                      for _, values in scores] if valid.any() else []
            self.focus.append(dict(col=key[0], row=key[1], position=pos, dz=dz,
                                   offsets_mm=offsets.tolist(), cells=int(valid.sum()),
                                   texture_p50_p70_p85=curves))
            tmp = self.root / ".focus.json"
            tmp.write_text(json.dumps(self.focus, indent=2))
            tmp.replace(self.root / "focus.json")
            self.log(f"IR focus {key}: offset {dz} mm")
            if dz is not None:
                measured[key] = dz
        fitted = ir_focus.fit(points, measured, radius)
        grid.focus_map = {indices[k]: points[k]["z"] + v for k, v in fitted.items()}

    def iterate(self, state):
        stem = f'c{state["col"]:03d}_r{state["row"]:03d}'
        name = stem + ".tif"
        if not self.dry:
            position = self.motion.pos()
            means = self.pair.capture(self.root / stem, self.camera, position=position)
            wh = means[0].shape[::-1]
            if self.wh is not None and self.wh != wh:
                raise ValueError("Camera geometry changed during IR scan")
            self.wh = wh
            self.files[name] = dict(position=position, col=state["col"],
                                    row=state["row"])
        self.count += 1
        yield {}, dict(images_captured=self.count,
                       image_filename_rel=f"ir_pairs/{stem}/capture.json")

    def scan_abort(self, state):
        self.cleanup.close()

    def scan_end(self, state):
        self.cleanup.close()
        state["images_captured"] = self.count

    def gen_meta(self, meta):
        meta["ir_die"] = dict(self.recipe, focus_samples=self.focus)
        meta["files"] = self.files
        meta["image-capture"] = dict(mode="raw", captured=self.count,
                                     exposures=self.count * 2 * self.recipe["die_frames"])
        if self.wh:
            grid = meta.get("points-xy3p") or meta["points-xy2p"]
            for axis, pixels in zip("xy", self.wh):
                info = grid["axes"][axis]
                info["view_pixels"] = pixels
                info["pixels_per_mm"] = pixels / info["view_mm"]
                for data in (info, info["requested"]):
                    data["delta_pixels"] = round(data["delta_mm"] * info["pixels_per_mm"])
            meta["pconfig"]["imager"]["final_wh_hint"] = self.wh
