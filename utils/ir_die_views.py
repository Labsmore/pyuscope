#!/usr/bin/env -S uv run
"""Render additional IR views with the accepted xystitch geometry."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

from PIL import Image

from uscope import stitch, stitch_queue, xystitch


def render_view(scan, view, xy_ts="xy-ts"):
    """xy-ts looks up PTO basenames in its working directory."""
    scan = Path(scan).resolve()
    if view not in ("common", "mask", "reference"):
        raise ValueError(f"Unknown IR view: {view}")
    job = scan / xystitch.OUT_DIR
    pto = job / "out" / "out.pto"
    status = xystitch.local_status(str(scan)) or {}
    if status.get("state") != "done":
        raise ValueError("A completed local xystitch job is required")
    info = stitch.read_uscan(str(scan))
    if "ir_die" not in info:
        raise ValueError("Expected an IR die scan")
    inputs = scan / "ir_views" / view
    names = {name for name, _ in xystitch.scan_inputs(str(job / "in"))
             if xystitch.TILE_RE.fullmatch(name)}
    if names != set(info["files"]):
        raise ValueError("Scan tiles differ from the solved job")
    output = scan / "ir_views" / (view + ".jpg")
    # Isolate xy-ts logs and intermediates. Never reuse another view's tiles.
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        work = Path(work)
        shutil.copyfile(pto, work / "out.pto")
        for name in sorted(names):
            src = inputs / name
            with Image.open(src) as alt, Image.open(job / "in" / name) as orig:
                if alt.size != orig.size:
                    raise ValueError(f"Tile geometry changed: {src}")
            (work / name).symlink_to(src)
        cmd = [xy_ts]
        if status.get("blend") == "feather":
            cmd.extend(["--blend", "feather"])
        subprocess.run(cmd + ["out.pto"], cwd=work, check=True)
        (work / "single" / "out.jpg").replace(output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scan")
    parser.add_argument("views", nargs="+", choices=["common", "reference", "mask"])
    args = parser.parse_args()
    with stitch_queue.processing_lock(args.scan):
        for view in args.views:
            print(render_view(args.scan, view))


if __name__ == "__main__":
    main()
