#!/usr/bin/env -S uv run
"""
Compare objective evaluation runs (Argus Objective eval tab,
docs/objective_eval.md)

./utils/objective_eval_compare.py RUN_DIR [RUN_DIR ...]
    --out DIR       also write comparison.json / comparison.csv (and plots
                    with --plot) there
    --force         redo the per run analysis (else analysis.json is reused)
    --detail        per field position tables
    --plot          focus curves, sharpness vs field, vignetting profiles

A RUN_DIR can also be a directory of runs (all are compared)
"""

import argparse
import csv
import os
import sys

from uscope.objective_eval import compare as oe_compare
from uscope.objective_eval.run import is_run_dir, list_runs
from uscope.util import writej


def expand(paths):
    ret = []
    for path in paths:
        if is_run_dir(path):
            ret.append(path)
        else:
            runs = list_runs(path)
            if not runs:
                raise ValueError("%s: not a run directory" % path)
            ret += runs
    return ret


def write_csv(fn, rows, labels):
    with open(fn, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["metric"] + labels)
        for row in rows:
            w.writerow([row["metric"]] +
                       ["" if v is None else v for v in row["values"]])


def plot(analyses, out_dir):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    for a in analyses:
        report = a.get("stationary")
        if not report or report["reason"]:
            continue
        fig, axes = plt.subplots(1, 3, figsize=(13, 4.2), layout="constrained")
        fig.suptitle(a["label"] + " • stationary MR400")
        axes[0].plot(report["z_um"], report["strength"], ".-")
        axes[0].axvline(report["focus_um"], color="gray", linestyle="--")
        axes[0].set(title="%d of %d levels accepted" %
                    (report["accepted"], report["planned"]),
                    xlabel="Z offset (µm)",
                    ylabel="Median edge energy")
        arms = report["arms"]
        for ax, key, title in zip(
                axes[1:], ("z_um", "residual_um"),
            ("Best focus relative to start", "After plane removal")):
            center = report["focus_um"] if key == "z_um" else 0.
            limit = max(.01, max(abs(r[key] - center) for r in arms))
            for axis, marker in (("x", "|"), ("y", "_")):
                pts = [r for r in arms if r["axis"] == axis]
                values = ax.scatter([r["x"] for r in pts],
                                    [r["y"] for r in pts],
                                    c=[r[key] for r in pts],
                                    s=135,
                                    marker=marker,
                                    linewidths=4,
                                    cmap="coolwarm",
                                    vmin=center - limit,
                                    vmax=center + limit)
            ax.invert_yaxis()
            ax.set(title=title,
                   aspect="equal",
                   xlabel="Camera X (px)",
                   ylabel="Camera Y (px)")
            fig.colorbar(values, ax=ax, label="µm", shrink=.7)
        fig.savefig(os.path.join(
            out_dir, "stationary_" +
            os.path.basename(a["path"].rstrip(os.sep)) + ".png"),
                    dpi=140)
        plt.close(fig)
    if not any(a.get("grid") or a.get("clear") for a in analyses): return

    # Focus curves at the center
    fig, ax = plt.subplots(figsize=(7, 4))
    for a in analyses:
        positions = ((a.get("grid") or {}).get("positions") or {})
        for p in positions.values():
            if p["field"] == [0.0, 0.0] and p.get("sweep_dz_um"):
                line, = ax.plot(p["sweep_dz_um"],
                                p["sweep_scores"],
                                ".-",
                                label=a["label"])
                repeat = a["grid"].get("repeat")
                if repeat and repeat.get("sweep_dz_um"):
                    ax.plot(repeat["sweep_dz_um"],
                            repeat["sweep_scores"],
                            ".--",
                            color=line.get_color(),
                            label=a["label"] + " (return)")
    ax.set_xlabel("dz (um)")
    ax.set_ylabel("Focus score (normalized)")
    ax.set_title("Center focus curve")
    if ax.lines:
        ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "focus_center.png"), dpi=120)
    plt.close(fig)

    # Sharpness and best focus vs field radius
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    for a in analyses:
        positions = ((a.get("grid") or {}).get("positions") or {})
        pts = sorted([(p["r_norm"], p.get("sharpness"), p.get("best_dz_um"))
                      for p in positions.values()],
                     key=lambda pt: pt[0])
        if not pts:
            continue
        axes[0].plot([p[0] for p in pts], [p[1] for p in pts],
                     "o-",
                     label=a["label"])
        axes[1].plot([p[0] for p in pts], [p[2] for p in pts],
                     "o-",
                     label=a["label"])
    axes[0].set_xlabel("Field radius (half diagonal)")
    axes[0].set_ylabel("Sharpness at center focus")
    axes[1].set_xlabel("Field radius (half diagonal)")
    axes[1].set_ylabel("Best focus dz (um)")
    if axes[0].lines:
        axes[0].legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "field.png"), dpi=120)
    plt.close(fig)

    # Vignetting
    if not any(a.get("clear") for a in analyses):
        return
    fig, ax = plt.subplots(figsize=(7, 4))
    for a in analyses:
        profile = (a.get("clear") or {}).get("profile")
        if not profile or not profile["mean"][0]:
            continue
        ax.plot(profile["r"],
                [v / profile["mean"][0] for v in profile["mean"]],
                "o-",
                label=a["label"])
    ax.set_xlabel("Field radius (half diagonal)")
    ax.set_ylabel("Relative level")
    ax.set_title("Vignetting")
    if ax.lines:
        ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "vignetting.png"), dpi=120)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(
        description="Compare objective evaluation runs")
    parser.add_argument("--out", help="Write comparison files here")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--detail", action="store_true")
    parser.add_argument("--plot", action="store_true")
    parser.add_argument("runs", nargs="+")
    args = parser.parse_args()

    runs = expand(args.runs)
    analyses = []
    for path in runs:
        print("Analyzing %s" % path)
        analyses.append(
            oe_compare.analyze_run(path,
                                   force=args.force,
                                   log=lambda s: print("  " + s)))
    labels = [a["label"] for a in analyses]
    rows = oe_compare.compare(analyses)
    print("")
    print(oe_compare.format_table(rows, labels))
    if args.detail:
        for a in analyses:
            print("")
            print("%s (%s)" % (a["label"], a["path"]))
            print(oe_compare.format_field_table(a))
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        writej(os.path.join(args.out, "comparison.json"), {
            "runs": runs,
            "labels": labels,
            "rows": rows,
        })
        write_csv(os.path.join(args.out, "comparison.csv"), rows, labels)
        if args.plot:
            plot(analyses, args.out)
        print("")
        print("Wrote %s" % args.out)
    elif args.plot:
        print("--plot needs --out", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
