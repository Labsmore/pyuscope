"""PDF report for a calibration session."""

import glob
import os
import textwrap

from uscope.cal.registry import get as get_cal
from uscope.util import writej


def write_report(session, path=None, outcomes=None):
    """Write report.pdf and report.json into the session directory."""
    path = path or session.path
    pdf_fn = os.path.join(path, "report.pdf")
    json_fn = os.path.join(path, "report.json")
    summary = {
        "session": path,
        "quality": session.quality,
        "calibrations": {},
    }
    if outcomes is not None:
        summary["outcomes"] = outcomes
    for name, result in session.results.items():
        summary["calibrations"][name] = {
            "ok": result.ok,
            "message": result.message,
            "values": result.values,
            "stats": result.stats,
        }
    writej(json_fn, summary)

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
    except Exception:
        return pdf_fn

    with PdfPages(pdf_fn) as pdf:
        lines = ["pyuscope calibration report", ""]
        try:
            lines.append("Model: %s" % session.microscope.model())
            lines.append("Serial: %s" % session.microscope.serial())
        except Exception:
            pass
        lines.append("Quality: %s" % session.quality)
        lines.append("Session: %s" % path)
        lines.append("")
        if outcomes is not None:
            lines.append("Auto calibration")
            for name, outcome in outcomes.items():
                lines.append("%-15s %s" % (outcome["state"].upper(), name))
                if outcome["message"]:
                    lines.append("    " + outcome["message"])
                if outcome["applied"]:
                    lines.append("    Saved " + ", ".join(outcome["applied"]))
            lines.extend(["", "Individual measurements"])
        for name in session.names:
            result = session.results.get(name)
            title = get_cal(name).title
            if result is None:
                if outcomes is None:
                    lines.append("%s: (no result)" % title)
                continue
            state = "PASS" if result.ok else "FAIL"
            if outcomes and name in outcomes:
                state = outcomes[name]["state"].upper()
            lines.append("%s: %s  %s" %
                         (title, state, result.message or ""))
            if result.extra.get("report_lines"):
                lines.extend("    " + line for line in result.extra["report_lines"])
                continue
            for k, v in result.values.items():
                if outcomes is not None and isinstance(v, (dict, list, tuple)):
                    # Full arrays and site details remain in report.json.
                    continue
                if isinstance(v, float):
                    lines.append("    %s: %0.6g" % (k, v))
                else:
                    lines.append("    %s: %s" % (k, v))
        wrapped = []
        for line in lines:
            wrapped.extend(textwrap.wrap(line, width=87, subsequent_indent="    ")
                           or [""])
        for i in range(0, len(wrapped), 52):
            fig = plt.figure(figsize=(8.5, 11))
            fig.text(.06, .95, "\n".join(wrapped[i:i + 52]),
                     va="top", family="monospace", fontsize=10)
            pdf.savefig(fig)
            plt.close(fig)

        for name in session.names:
            pngs = sorted(glob.glob(os.path.join(path, name, "*.png")))
            for png in pngs:
                try:
                    im = plt.imread(png)
                except Exception:
                    continue
                fig, ax = plt.subplots(figsize=(8.5, 11))
                ax.imshow(im)
                ax.set_title("%s: %s" % (name, os.path.basename(png)))
                ax.axis("off")
                pdf.savefig(fig)
                plt.close(fig)
    return pdf_fn
