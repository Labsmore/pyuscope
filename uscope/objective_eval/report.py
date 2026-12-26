"""Portable objective evaluation reports."""
import os
import traceback
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4


def finish_report(run, log):
    """Always preserve the acquisition status, even on analysis failure."""
    dest = Path(run.path) / 'report.pdf'
    try:
        if run.manifest['status'] == 'ok':
            from uscope.objective_eval.publish import publish
            publish([run.path], run.path, individual=True)
        else:
            status_page(
                run, dest,
                run.manifest.get("failure",
                                 "Capture incomplete. See log.txt."))
        log("Report saved to %s" % dest)
    except Exception as exc:
        log("WARNING: report processing failed: %s" % exc)
        traceback.print_exc()
        try:
            status_page(run, dest, "Analysis unavailable. " + str(exc))
        except Exception:
            traceback.print_exc()


def status_page(run, dest, reason):
    tmp = str(dest) + '.tmp'
    c = canvas.Canvas(tmp, pagesize=A4)
    c.setFillColorRGB(.04, .18, .26)
    c.setFont('Helvetica-Bold', 20)
    c.drawString(40, 770, 'Objective characterization')
    c.setFont('Helvetica', 12)
    for i, line in enumerate([
            run.label(), run.manifest['status'].upper(),
            '%d frames saved' % len(run.captures()), reason
    ]):
        c.drawString(40, 710 - 26 * i, line[:80])
    c.save()
    os.replace(tmp, dest)
