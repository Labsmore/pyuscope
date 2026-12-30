#!/usr/bin/env -S uv run
"""Fit a dot-grid profile or register a native RGB frame to green and reference Z."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from uscope.objective_eval import compensation
from uscope.objective_eval.run import EvalRun


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    fit = sub.add_parser("fit")
    fit.add_argument("run", help="Unpacked objective evaluation directory")
    fit.add_argument("profile", type=Path)
    shift = sub.add_parser("shift", help="Predict native pixel shift for XY travel in mm")
    shift.add_argument("profile", type=Path)
    shift.add_argument("dx", type=float)
    shift.add_argument("dy", type=float)
    focus = sub.add_parser("focus", help="Estimate relative stage Z at native X Y")
    focus.add_argument("profile", type=Path)
    focus.add_argument("x", type=float)
    focus.add_argument("y", type=float)
    apply = sub.add_parser("apply")
    apply.add_argument("profile", type=Path)
    apply.add_argument("source", type=Path)
    apply.add_argument("output", type=Path)
    apply.add_argument("--origin", nargs=2, type=int, metavar=("X", "Y"),
                       help="Native sensor origin of an unscaled crop")
    apply.add_argument("--dz-um", type=float, default=0.,
                       help="Signed stage Z minus reference plane Z in µm")
    apply.add_argument("--reference", type=Path,
                       help="Refine drift against a stationary same-crop stack frame")
    apply.add_argument("--no-color", action="store_true", help="Only correct drift")
    args = parser.parse_args()
    if args.command == "fit":
        profile = compensation.fit(EvalRun.load(args.run))
        with args.profile.open("x") as f:
            f.write(json.dumps(profile, indent=2, allow_nan=False) + "\n")
        return

    profile = json.loads(args.profile.read_text())
    if args.command == "shift":
        delta = compensation.image_shift(profile, args.dx, args.dy)
        print("%+.3f %+.3f px" % tuple(delta))
        return
    if args.command == "focus":
        print("%+.3f µm" % compensation.focus_offset(profile, args.x, args.y))
        return
    suffix = args.output.suffix.lower()
    if suffix not in (".png", ".tif", ".tiff"):
        parser.error("Use a PNG or TIFF output")
    src = cv2.imread(str(args.source), cv2.IMREAD_UNCHANGED)
    if (src is None or src.ndim != 3 or src.shape[2] != 3 or
            src.dtype not in (np.uint8, np.uint16)):
        parser.error("Expected one 8- or 16-bit RGB frame")
    ref = None
    if args.reference:
        ref = cv2.imread(str(args.reference), cv2.IMREAD_UNCHANGED)
        if ref is None or ref.shape != src.shape:
            parser.error("Reference frame unreadable or incompatible")
        ref = ref[:, :, ::-1]
    rgb = compensation.correct(src[:, :, ::-1], profile, origin=args.origin,
                               dz_um=args.dz_um, color=not args.no_color,
                               reference=ref)
    ok, data = cv2.imencode(suffix, rgb[:, :, ::-1])
    if not ok:
        raise ValueError("Image encoding failed")
    with args.output.open("xb") as f:
        f.write(data.tobytes())


if __name__ == "__main__":
    main()
