#!/usr/bin/env -S uv run
"""Create a comparison directory or regenerate one objective report in place."""
import argparse
from pathlib import Path

from uscope.objective_eval.publish import publish


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs",
                        type=Path,
                        nargs="+",
                        help="Run directories, reference first")
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Override the default timestamped output directory")
    destination.add_argument("--flavor",
                             help="Comparison name suffix (default: serials or labels)")
    parser.add_argument("--individual",
                        action="store_true",
                        help="Rebuild report.pdf for a single run")
    parser.add_argument(
        "--supplements",
        type=Path,
        help=
        "Optional earlier campaign JSON linking separate grid and scale data")
    parser.add_argument("--force",
                        action="store_true",
                        help="Recompute analysis from images")
    args = parser.parse_args()
    if args.individual and args.flavor:
        parser.error("--flavor is for comparisons only")
    try:
        print(
            publish(args.runs,
                    args.output,
                    flavor=args.flavor,
                    individual=args.individual,
                    spec=args.supplements,
                    force=args.force))
    except (KeyError, ValueError, OSError) as e:
        parser.error(str(e))


if __name__ == "__main__": main()
