"""Dark frame + hot/stuck pixel mask."""

import os

import numpy as np
from PIL import Image

from uscope.cal.analysis.illumination import (
    MASK_MAX_FRAC,
    IlluminationTables,
    dark_stats,
    frame_full_scale,
    load_frame,
    stack_median,
)
from uscope.cal.base import (Calibration, Check, Quality, Result, ScopeKind,
                             all_resolutions_option)
from uscope.cal.dataset import imager_scope, record_capture_format, table_meta
from uscope.cal.store import CalEntry, illumination_filename


class DarkFrameCal(Calibration):
    name = "dark_frame"
    title = "Dark frame"
    description = (
        "Before starting, block all light: cap the objective or turn the "
        "illumination fully off and shade the sample from room light. "
        "Captures a median stack and flags hot and stuck pixels. Uses the "
        "current exposure: set it close to what you image with.")
    scope_kind = ScopeKind.IMAGER
    needs_dark = True
    needs_full_sensor = True
    cal_keys = ("imager.dark", )
    can_disable = True
    cal_scope_fields = ("wh", "pixel_format")
    options = (all_resolutions_option(), )

    def estimate_seconds(self, ctx, quality=Quality.QUICK):
        return 20 if quality == Quality.QUICK else 60

    def preflight(self, ctx):
        return [
            Check("Light blocked", True,
                  "Block the light path (cap or illumination off) before collect",
                  blocking=False),
        ]

    def collect(self, ctx, ds, quality=Quality.QUICK):
        n = 8 if quality == Quality.QUICK else 24
        ds.manifest["params"] = {"n": n}
        ds.save_manifest()
        # With the light blocked auto exposure would run away to its maximum
        ae_was = ctx.get_auto_exposure()
        if ae_was:
            ctx.log("Holding camera auto exposure off")
            ctx.set_auto_exposure(False)
        with ctx.camera_auto_exposure_off():
            try:
                ds.manifest["exposure"] = ctx.exposure()
                ds.manifest["disp_properties"] = ctx.get_disp_properties()
                ds.save_manifest()
                for i in range(n):
                    ctx.check_running()
                    ctx.progress((i + 1) / n, "Dark %u/%u" % (i + 1, n))
                    cap = ctx.image_captured(mode="raw")
                    record_capture_format(ds, cap)
                    basename = "dark_%03u.tif" % i
                    cap.save(ds.capture_path(basename))
                    ds.manifest["captures"].append({
                        "fn":
                        "images/%s" % basename,
                        "index":
                        i,
                        "exposure":
                        cap.exposure() if hasattr(cap, "exposure") else None,
                    })
                ds.save_manifest()
            finally:
                if ae_was:
                    ctx.set_auto_exposure(True)

    def analyze(self, ds, log=None):
        log = log or (lambda s: None)
        if (ds.manifest.get("params") or {}).get("skipped"):
            return Result(self.name,
                          ok=True,
                          message="Skipped",
                          entries=[])
        recs = ds.captures()
        if len(recs) < 2:
            return Result(self.name, ok=False, message="Need at least 2 frames")
        if (ds.manifest.get("imager") or {}).get("crop"):
            return Result(self.name,
                          ok=False,
                          message="Captured with a crop: re-run at full frame")
        fns = [ds.capture_abspath(r) for r in recs]
        full_scale = frame_full_scale(load_frame(fns[0]))
        dark = stack_median(fns)
        mean, std, mask = dark_stats(dark, full_scale=full_scale)
        n_hot = int(mask.sum())
        log("Dark mean %0.1f std %0.2f hot/stuck %u" % (mean, std, n_hot))
        meta = table_meta(ds.manifest, full_scale=full_scale)
        tables = IlluminationTables(gain=np.ones(dark.shape, dtype=np.float32),
                                    dark=dark,
                                    mask=mask,
                                    meta=meta)
        out_fn = os.path.join(ds.path, "dark.npz")
        tables.save(out_fn)
        # Also a preview
        try:
            preview = dark
            if preview.ndim == 3:
                preview = preview.mean(axis=2)
            mx = preview.max() or 1
            Image.fromarray(
                np.clip(preview / mx * 255, 0, 255).astype(np.uint8)).save(
                    os.path.join(ds.path, "dark_preview.png"))
        except Exception:
            pass
        # Store as illumination fragment; apply merges with FF later.
        # Keep a dedicated key so FF can find it.
        # apply() copies the dataset file into the store dir
        entry = CalEntry(
            key="imager.dark",
            value={
                "mean": mean,
                "std": std,
                "n_hot": n_hot,
            },
            scope=imager_scope(ds.manifest),
            n=len(recs),
            extra=dict(meta, dataset_file=out_fn),
        )
        ok = n_hot < MASK_MAX_FRAC * mask.size
        return Result(self.name,
                      values={
                          "mean": mean,
                          "std": std,
                          "n_hot": n_hot
                      },
                      ok=ok,
                      message="mean %0.1f, %u hot/stuck" % (mean, n_hot),
                      entries=[entry],
                      extra={"tables": tables, "npz": out_fn})

    def apply(self, result, store, source=None):
        if not result.entries:
            return []
        tables = result.extra.get("tables")
        npz = result.extra.get("npz")
        if tables is None and npz:
            tables = IlluminationTables.load(npz)
        if tables is None:
            return super().apply(result, store, source=source)
        rel = self._store_illum_name(result)
        dest = os.path.join(store.dir, rel)
        tables.save(dest)
        entry = result.entries[0]
        entry.key = "imager.dark"
        entry.file = rel
        entry.source = source
        store.set(entry)
        return [entry]

    def _store_illum_name(self, result):
        return illumination_filename("dark", result.entries[0].scope)
