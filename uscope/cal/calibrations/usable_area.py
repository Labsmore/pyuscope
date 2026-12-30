"""Largest usable rectangle from a flat-field illumination map."""

import os

import numpy as np
from PIL import Image

from uscope.cal.analysis.illumination import (IlluminationTables, gain_map,
                                               stack_median, usable_rect)
from uscope.cal.base import (ALL_RESOLUTIONS, Calibration, Check, Quality,
                             Result, ScopeKind, all_resolutions_option)
from uscope.cal.dataset import Dataset
from uscope.cal.store import CalEntry
from uscope.imager.crop import (pixels_to_fractions, transform_tblr,
                                transform_wh)


class UsableAreaCal(Calibration):
    name = "usable_area"
    title = "Usable sensor area"
    description = "Suggest a crop from the flat-field image circle."
    scope_kind = ScopeKind.UNIT
    soft_requires = ("flat_field", )
    needs_full_sensor = True
    cal_keys = ("imager.crop_fractions", )
    cal_scope_fields = ("objective", )
    # Saved per resolution: modes of different aspect can see different parts
    # of the sensor. Otherwise one crop applies to all of them
    options = (all_resolutions_option(), )

    def __init__(self, per_objective=False):
        """
        per_objective: save the crop for the active objective only
            instead of as the default for all objectives
        """
        self.per_objective = per_objective

    def estimate_seconds(self, ctx, quality=Quality.QUICK):
        return 15

    def preflight(self, ctx):
        return [
            Check("Flat field", True,
                  "Uses the flat-field dataset or a few frames of a uniform target",
                  blocking=False),
        ]

    def collect(self, ctx, ds, quality=Quality.QUICK):
        # Prefer reusing a sibling flat_field dataset of the full sensor
        sibling = os.path.join(os.path.dirname(ds.path), "flat_field")
        per_resolution = bool(self.option(ctx, ALL_RESOLUTIONS))
        per_objective = ctx.option(self.name, "per_objective", self.per_objective)
        ds.manifest["objective"] = ctx.objective_config()
        if os.path.exists(os.path.join(sibling, "ff.npz")) and _uncropped(
                sibling):
            ds.manifest["params"] = {
                "from": sibling,
                "per_objective": per_objective,
                "per_resolution": per_resolution,
            }
            ds.save_manifest()
            return
        ds.manifest["params"] = {
            "n": 3,
            "per_objective": per_objective,
            "per_resolution": per_resolution,
        }
        ds.save_manifest()
        for i in range(3):
            ctx.check_running()
            cap = ctx.image_captured(mode="raw")
            basename = "frame_%03u.tif" % i
            cap.save(ds.capture_path(basename))
            ds.manifest["captures"].append({
                "fn": "images/%s" % basename,
                "index": i
            })
            ctx.sleep(0.2)
        ds.save_manifest()

    def analyze(self, ds, log=None):
        log = log or (lambda s: None)
        imagerj = ds.manifest.get("imager") or {}
        if imagerj.get("crop"):
            return Result(self.name,
                          ok=False,
                          message="Captured with a crop: re-run at full frame")
        tables = self._tables(ds)
        if tables is None:
            return Result(self.name,
                          ok=False,
                          message="No flat-field data to measure")
        # relative illumination ≈ 1/gain (clipped)
        rel = 1.0 / np.maximum(tables.gain, 1e-3)
        if rel.ndim == 3:
            rel2 = rel.mean(axis=2)
        else:
            rel2 = rel
        crop = usable_rect(rel2, threshold=0.5, margin=8, even=True)
        if crop is None:
            return Result(self.name,
                          ok=False,
                          message="Could not find a usable rectangle")
        h, w = rel2.shape
        used = (w - crop["left"] - crop["right"]) * (h - crop["top"] -
                                                     crop["bottom"])
        frac = used / float(w * h)
        log("Suggested crop %s (kept %0.1f%%)" % (crop, 100 * frac))
        try:
            prev = np.clip(rel2 / (rel2.max() or 1) * 255, 0, 255).astype(
                np.uint8)
            im = Image.fromarray(prev).convert("RGB")
            from PIL import ImageDraw
            d = ImageDraw.Draw(im)
            d.rectangle([
                crop["left"], crop["top"], w - crop["right"] - 1,
                h - crop["bottom"] - 1
            ],
                        outline=(255, 0, 0),
                        width=3)
            im.save(os.path.join(ds.path, "usable_area.png"))
        except Exception:
            pass
        # Frames are flipped, videocrop runs before the flip
        flip = imagerj.get("frames_flip_method")
        crop = transform_tblr(crop, flip, inverse=True)
        w, h = transform_wh((w, h), flip)
        fractions = pixels_to_fractions(crop, (w, h))
        scope = {}
        params = ds.manifest.get("params") or {}
        obj = (ds.manifest.get("objective") or {}).get("name")
        if params.get("per_objective", self.per_objective) and obj:
            scope["objective"] = obj
        if params.get("per_resolution"):
            scope["wh"] = [w, h]
        entry = CalEntry(key="imager.crop_fractions",
                         value=fractions,
                         scope=scope,
                         notes="%s pixels at %ux%u" % (crop, w, h))
        ok = frac > 0.4
        return Result(self.name,
                      values={
                          "crop": crop,
                          "crop_fractions": fractions,
                          "kept_frac": frac
                      },
                      ok=ok,
                      message="crop %s (kept %0.0f%%)" % (crop, 100 * frac),
                      entries=[entry])

    def _tables(self, ds):
        sibling = (ds.manifest.get("params") or {}).get("from")
        if sibling:
            npz = os.path.join(sibling, "ff.npz")
            if os.path.exists(npz):
                return IlluminationTables.load(npz)
        recs = ds.captures()
        if recs:
            flat = stack_median([ds.capture_abspath(r) for r in recs])
            return IlluminationTables(gain=gain_map(flat))
        sibling = os.path.join(os.path.dirname(ds.path), "flat_field")
        npz = os.path.join(sibling, "ff.npz")
        if os.path.exists(npz) and _uncropped(sibling):
            return IlluminationTables.load(npz)
        return None


def _uncropped(dataset_dir):
    """True if the dataset was captured without a crop (camera ROI)"""
    try:
        imagerj = Dataset.load(dataset_dir).manifest.get("imager")
    except Exception:
        return False
    return imagerj is not None and not imagerj.get("crop")
