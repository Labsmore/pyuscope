#!/usr/bin/env -S uv run
"""Compare MR400 acquisitions from a JSON list. First row is the reference."""
import argparse
import csv
import json
from pathlib import Path
import sys

from uscope.objective_eval.campaign import compare


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("spec", type=Path)
    p.add_argument("--csv", action="store_true")
    args = p.parse_args()
    try:
        rows = compare(json.loads(args.spec.read_text()), args.spec.parent)
    except (OSError, ValueError, KeyError) as e:
        p.error(str(e))
    if args.csv:
        writer = csv.writer(sys.stdout)
        writer.writerow(["parameter"] + [row["serial"] for row in rows])
        for key in dict.fromkeys(k for row in rows for k in row
                                 if k != "serial"):
            writer.writerow([key] + [row.get(key) for row in rows])
    else:
        print(json.dumps(rows, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
