#!/usr/bin/env -S uv run
"""Export an optimized xystitch PTO at native pixel scale.

Put the xystitch package on PYTHONPATH alongside pyuscope. Supply the
directory of final stacked images. View the result with utils/view_pano.py.
"""
import argparse
from uscope.imagep.xystitch_render import render

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pto")
    parser.add_argument("directory")
    parser.add_argument("output")
    parser.add_argument("--um-per-px", type=float, required=True)
    parser.add_argument("--gamma", type=float, default=1.,
                        help="Global display gamma, above 1 lifts midtones")
    parser.add_argument("--highlights", type=float, default=1.,
                        help="Exponent on inverted levels after gamma, >1 lifts whites")
    parser.add_argument("--angle", type=float, default=0,
                        help="Counterclockwise degrees")
    parser.add_argument("--crop", nargs=4, type=int,
                        metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                        help="Half-open bounds after rotation")
    render(**vars(parser.parse_args()))
