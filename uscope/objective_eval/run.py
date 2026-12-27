"""
Run directory: <root>/<timestamp>_objective-eval_<label slug>/ with manifest.json, log.txt
and images/ (docs/objective_eval.md: Output)
"""

import datetime
import json
import os
from pathlib import Path
import re

import cv2
import numpy as np

from uscope import version
from uscope.util import datetime_file_str, readj, utcnow, writej

SCHEMA_VERSION = 1
KIND = "objective_eval"
MANIFEST = "manifest.json"
# Lossless; CapturedImage.save() keeps 16 bit data in it
IMAGE_EXT = ".png"


def read_run_json(path):
    """Large burst manifests are strict JSON. Keep legacy JSON5 support."""
    with open(path) as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return readj(path)


def run_root(microscope):
    """Shared run root. Microscope identity is stored in each manifest."""
    root = os.path.join(microscope.bc.get_data_dir(), KIND)
    os.makedirs(root, exist_ok=True)
    return root


def comparison_path(reference, flavor):
    """Keep comparisons with the reference dataset, even from another cwd."""
    root = Path(reference).resolve().parent
    if root.name != KIND:
        root = Path(os.getenv("PYUSCOPE_DATA_DIR", "data")) / KIND
    return _output_path(root, "objective-compare_" + slug(flavor, "runs"))


def _output_path(root, label):
    base = "%s_%s" % (datetime_file_str(), label)
    path = Path(root) / base
    i = 1
    while path.exists() or path.with_name(path.name + '.tar.xz').exists():
        i += 1
        path = Path(root) / ("%s_%u" % (base, i))
    return path


def slug(label, default="objective"):
    s = re.sub(r"[^A-Za-z0-9]+", "_", str(label or "")).strip("_").lower()
    # Keep inventory numbers intact, including within comparison names.
    s = re.sub(r"(^|_)obj_(?=[0-9]+(?:_|$))", r"\1obj-", s)
    return s[:40] or default


def version_meta():
    try:
        return dict(version.get_meta() or {})
    except Exception:
        return {}


def is_run_dir(path):
    return os.path.isfile(os.path.join(path, MANIFEST))


def list_runs(root):
    """Run directories under root, oldest first"""
    if not os.path.isdir(root):
        return []
    return sorted(
        os.path.join(root, d) for d in os.listdir(root)
        if is_run_dir(os.path.join(root, d)))


class EvalRun:

    def __init__(self, path, manifest):
        self.path = path
        self.manifest = manifest
        self.images_dir = os.path.join(path, "images")
        self.log_fn = os.path.join(path, "log.txt")

    @classmethod
    def create(cls, root, label, meta=None):
        """
        New run directory under root named by the time and label
        meta: manifest entries (objective, imager, config, ...)
        """
        path = str(_output_path(root, "objective-eval_" + slug(label)))
        os.makedirs(os.path.join(path, "images"))
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "kind": KIND,
            "run_id": os.path.basename(path),
            "status": "running",
            "started_at": utcnow().isoformat(),
            "pyuscope": version_meta(),
            "captures": [],
            "results": {},
        }
        if meta:
            manifest.update(meta)
        run = cls(path, manifest)
        run.save()
        return run

    @classmethod
    def load(cls, path):
        manifest = read_run_json(os.path.join(path, MANIFEST))
        if manifest.get("kind") != KIND:
            raise ValueError("%s: not an objective evaluation run" % path)
        return cls(path, manifest)

    def save(self):
        writej(os.path.join(self.path, MANIFEST), self.manifest)

    def label(self):
        return (self.manifest.get("objective")
                or {}).get("label") or (self.manifest.get("run_id")
                                        or os.path.basename(self.path))

    def log(self, msg):
        with open(self.log_fn, "a") as f:
            stamp = datetime.datetime.now().isoformat(sep=" ",
                                                     timespec="milliseconds")
            for line in str(msg).splitlines() or [""]:
                f.write("%s %s\n" % (stamp, line))

    def abspath(self, rec_or_fn):
        fn = rec_or_fn["fn"] if isinstance(rec_or_fn, dict) else rec_or_fn
        if os.path.isabs(fn):
            return fn
        return os.path.join(self.path, fn)

    def add_capture(self,
                    basename,
                    captured=None,
                    image=None,
                    array=None,
                    **tags):
        """
        Save one frame and record it. One of:
            captured: CapturedImage (native depth kept)
            image: PIL image
            array: numpy RGB (h, w, 3) or gray, uint8 / uint16
        tags: manifest fields (step, pos, dz, field, roi, ...)
        Returns the record
        """
        if not basename.endswith(IMAGE_EXT):
            basename += IMAGE_EXT
        fn = os.path.join(self.images_dir, basename)
        if (captured is not None and captured.data is None
                and captured.exif_bytes is None and captured.image.mode in ("RGB", "L")):
            # At 10 MP, OpenCV's default lossless PNG writer is much faster
            # than Pillow. Keep native depth and EXIF on the normal save path.
            array = np.asarray(captured.image)
            captured = None
        if captured is not None:
            captured.save(fn)
        elif image is not None:
            image.save(fn)
        elif array is not None:
            data = np.asarray(array)
            if data.ndim == 3:
                data = data[:, :, ::-1]
            if not cv2.imwrite(fn, np.ascontiguousarray(data)):
                raise IOError("Failed to write %s" % fn)
        else:
            raise ValueError("Nothing to save")
        rec = {"fn": "images/" + basename, "when": utcnow().isoformat()}
        rec.update(tags)
        self.manifest["captures"].append(rec)
        self.save()
        return rec

    def captures(self, **match):
        """Capture records whose fields equal match"""
        return [
            rec for rec in self.manifest.get("captures") or [] if all(
                rec.get(k) == v for k, v in match.items())
        ]

    def set_result(self, key, value):
        self.manifest.setdefault("results", {})[key] = value
        self.save()

    def finish(self, status, seconds=None):
        self.manifest["status"] = status
        self.manifest["finished_at"] = utcnow().isoformat()
        if seconds is not None:
            self.manifest["seconds"] = seconds
        self.save()
