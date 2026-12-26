#!/usr/bin/env -S uv run
"""Cross-check the two 10 µm MR400 rulers against grid and dot captures."""
import argparse
import json

from uscope.objective_eval import analysis, scale


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ruler_x", "ruler_y", "grid", "dot70", "dot150"):
        parser.add_argument("--" + name.replace("_", "-"),
                            nargs="+",
                            metavar="IMAGE",
                            required=name.startswith("ruler"))
    parser.add_argument("--serial", help="Objective serial for campaign matching")
    args = parser.parse_args()
    serial = args.serial
    del args.serial
    fits = {}
    for name, paths in vars(args).items():
        if paths:
            fits[name] = [
                scale.estimate(analysis.load_image(path), name)
                for path in paths
            ]
    report = scale.combine(fits)
    report.update(serial=serial, files=vars(args), fits=fits)
    print(json.dumps(report, indent=2, allow_nan=False))
    return 1 if report["warnings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
