"""Render reports from finished runs. All comparisons use the first run as reference."""
import csv
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from PIL import Image
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.textsplit import wordSplit
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas

from uscope.objective_eval import plots, results
from uscope.objective_eval.archive import archive_directory
from uscope.objective_eval.run import comparison_path
from uscope.objective_eval.diagnostics import MTF_CHANNELS

W, H = A4
INK = '#153147'
GRAY = '#465e6d'
TEAL = '#00796f'
RUST = '#a83e19'
PALE = '#edf4f5'
WHITE = '#ffffff'
M = 36
BODY = W - 2 * M


def fmt(value, digits=2):
    if value is None: return '—'
    if isinstance(value, str): return value
    return f'{value:.{digits}f}'


def missing_code(q, key):
    """Give a short reason in narrow comparison cells when known."""
    if key in ('na_error', 'na_error_pct') and q.code == '01':
        return 'N/A'
    if key == 'parfocal_um' and q.row.get('registration_match') is False:
        return 'XY'
    if key in ('estimated_na', 'na_error', 'na_error_pct',
               'na_mtf_proxy', 'na_width_proxy'):
        if q.row.get('paired_sites') is None:
            return 'REG'
        if key in ('na_error', 'na_error_pct') and not q.row.get('rated_na'):
            return '—'
        return 'REF'
    problems = getattr(q, 'problems', {})
    if key == 'green_split_um':
        reason = next((v for k, v in problems.items() if k.endswith(' green')), '')
    elif key in ('center_mtf50', 'width_um', 'return_mtf50', 'drift_um', 'parfocal_um'):
        n = getattr(q, 'cfg', {}).get('grid_n', 3) // 2
        reason = problems.get(f'x{n}y{n}', '')
        if key in ('return_mtf50', 'drift_um', 'parfocal_um'):
            reason = problems.get('return') or reason
    else:
        return '—'
    if not reason or reason == 'missing sweep':
        return '—'
    if 'stable' in reason:
        return 'MOT'
    return 'FIT' if 'fit failed' in reason else 'Z'


def title(item):
    serial = item.row['serial']
    label = item.row['label']
    return (serial +
            '   /   ' if serial and serial not in label else '') + label


def run_title(item):
    return (item.code + '    ' if hasattr(item, 'code') else '') + title(item)


class Book:

    def __init__(self, path, folder):
        self.c = canvas.Canvas(str(path), pagesize=A4, pageCompression=1)
        self.c.setTitle("Objective characterization")
        self.folder = folder
        self.page = 0

    def text(self,
             x,
             y,
             msg,
             size=10,
             color=INK,
             bold=False,
             width=None,
             right=False):
        font = 'Helvetica-Bold' if bold else 'Helvetica'
        msg = str(msg).replace('\n', ' ').replace('−',
                                                  '-').replace('Δ', 'delta ')
        if width and self.c.stringWidth(msg, font, size) > width:
            while msg and self.c.stringWidth(msg + '...', font, size) > width:
                msg = msg[:-1]
            msg += '...'
        self.c.setFont(font, size)
        self.c.setFillColor(HexColor(color))
        (self.c.drawRightString if right else self.c.drawString)(x, H - y, msg)

    def para(self, y, msg, size=10, color=GRAY, lines=4):
        for line in simpleSplit(msg, 'Helvetica', size, self.body)[:lines]:
            self.text(M, y, line, size, color)
            y += size + 4
        return y

    def box(self, x, y, w, h, color=PALE):
        self.c.setFillColor(HexColor(color))
        self.c.rect(x, H - y - h, w, h, stroke=0, fill=1)

    def start(self, section, heading, sub, width=BODY):
        if self.page: self.c.showPage()
        self.page += 1
        bookmark = f'page{self.page}'
        self.c.bookmarkPage(bookmark)
        self.c.addOutlineEntry(f'{section}  /  {heading}', bookmark)
        self.body = width
        self.c.setPageSize((width + 2 * M, H))
        self.box(M, 26, 22, 4, TEAL)
        self.text(M + 29, 31, 'OBJECTIVE CHARACTERIZATION', 9, TEAL, True)
        self.text(M + self.body, 31, section.upper(), 9, GRAY, True, 235, True)
        self.text(M, 70, heading, 21, INK, True, self.body)
        self.text(M, 89, sub, 9, GRAY, width=self.body)
        self.box(M, 800, self.body, 1)
        self.text(M, 818, 'pyuscope    /    Optical measurements', 9, GRAY)
        self.text(M + self.body,
                  818,
                  f'{self.page:02}',
                  9,
                  TEAL,
                  True,
                  right=True)

    def image(self, path, x, y, w, h):
        self.c.drawImage(ImageReader(str(path)),
                         x,
                         H - y - h,
                         w,
                         h,
                         preserveAspectRatio=True,
                         anchor='c')

    def chart(self, fn, arg, tag, y, h=183):
        path = self.folder / f'{self.page:02}-{tag}.png'
        self.image(fn(arg, path), M, y, self.body, h)

    def table(self, y, headers, rows, step=20, first=None, muted=()):
        first = first or (186 if len(headers) > 2 else 255)
        col = (self.body - first) / (len(headers) - 1)
        for i, row in enumerate([headers] + rows):
            if not i or i % 2 == 0:
                self.box(M, y, self.body, step, INK if not i else PALE)
            for j, value in enumerate(row):
                x = M + first + j * col - 5 if j else M + 8
                color = (INK if not j else TEAL) if i else WHITE
                if (i, j) in muted:
                    color = '#72777C'
                self.text(x, y + step * .68, value, 9 if i else 8.5,
                          color, not i or j > 0, (col if j else first) - 10, j > 0)
            y += step
        return y

    def overview(self, q):
        r = q.row
        m = q.m
        im = m.get('imager') or {}
        scope = m.get('microscope') or {}
        self.start(
            'Run summary', run_title(q),
            str(m.get('started_at', ''))[:19] + ' UTC    /    ' +
            str(scope.get('model', '')) + '    /    ' +
            str(scope.get('serial', '')) + '    /    ' + str(r['frames']) +
            ' frames')
        dot = q.cfg.get('dot_mode')
        stack = q.a.get('stationary')
        stats = [('RATED NA', fmt(r['rated_na'])),
                 ('FIELD MEDIAN MTF50   /   CY/PX', fmt(r['mtf50_cy_px'], 3)),
                 ('FOCUS FWHM   /   µm', fmt(r['width_um']))]
        if stack and not dot:
            stats = [('RATED NA', fmt(r['rated_na'])),
                     ('GRID RMS   /   µm', fmt(r['grid_rms_um'])),
                     ('FOCUS SPLIT   /   µm', fmt(r['grid_split_um']))]
        for i, (label, value) in enumerate(stats):
            x = M + i * (BODY + 8) / 3
            self.box(x, 105, (BODY - 16) / 3, 58)
            self.text(x + 10, 123, label, 8, GRAY, True)
            self.text(x + 10, 151, value, 21, TEAL, True)
        n = q.cfg.get('grid_n', 1) // 2
        center = q.d['sites'].get(f'x{n}y{n}')
        rec = center['file'] if center else next(
            (v for v in q.run.captures()
             if v['step'] in ('center', 'reference', 'clear', 'targets',
                              'grid')), None)
        if rec:
            self.image(q.run.abspath(rec), M, 180, 196, 196)
            self.text(
                M, 390, 'Center at selected focus'
                if center else 'Recorded reference frame', 9, GRAY)
        else:
            self.text(M, 240, 'No preview available', 10, GRAY)
        rows = [
            ('Nominal magnification', fmt(r['nominal_mag'], 1) + '×'),
            ('Exposure control', fmt(r['exposure'], 0)),
            ('Ruler scale (µm/px)', fmt(r['scale_um_px'], 5)),
            ('Frame (µm)' + ('*' if r.get('field_scale_source') == 'provisional rulers' else ''), fmt(r['field_width_um'], 1) + ' × ' +
             fmt(r['field_height_um'], 1)),
            ('Field median MTF50 (lp/mm)', fmt(r['mtf50_lp_mm'], 0)),
            ('Field MTF50 R / G / B (cy/px)',
             ' / '.join(fmt(r[ch + '_mtf50'], 3) for ch in MTF_CHANNELS)),
            ('Field MTF50 R / G / B (lp/mm)',
             ' / '.join(fmt(r[ch + '_mtf50_lp_mm'], 0) for ch in MTF_CHANNELS)),
            ('Center MTF50 R / G / B (cy/px)',
             ' / '.join(fmt(r['center_' + ch + '_mtf50'], 3) for ch in MTF_CHANNELS)),
            ('Center drift (µm)', fmt(r['drift_um'])),
            ('Crosshair V - H focus (µm)', fmt(r['grid_split_um'])),
            ('Vertical red - blue (px)', fmt(r['rb_vertical_px'])),
            ('Accepted field sites',
             fmt(r['accepted_sites'], 0) + ' / ' + fmt(r['planned_sites'], 0))
        ]
        for i, (name, value) in enumerate(rows):
            y = 193 + 17 * i
            self.text(251, y, name, 9.5, GRAY)
            self.text(W - M, y, value, 10, INK, True, right=True)
            self.box(251, y + 5, W - M - 251, .6)
        if q.a.get('grid'):
            self.chart(plots.focus, [q], 'focus', 404)
        elif stack and not stack.get('reason'):
            self.chart(plots.stack, q, 'crosshairs', 404)
        else:
            generic = [
                ('Center edge MTF50 (cy/px)', fmt(r['edge_mtf50'], 4)),
                ('Clear corner / center', fmt(r['clear_corner_center'], 3)),
                ('Registered target', q.a.get('target') or '—'),
                ('Target features measured', len(q.a.get('targets') or {})),
                ('Accepted crosshair levels', fmt(r['grid_accepted'], 0))
            ]
            self.table(416, ['Measurement', 'Result'], generic, 24)
        self.text(M, 604, 'Findings and acquisition checks', 13, INK, True)
        facts = [
            '%s   /   %s × %s px before crop   /   Z step %s µm   /   sweep ±%s µm'
            % (im.get('source', 'Camera'), im.get('width', '—'),
               im.get('height', '—'), fmt(
                   q.cfg.get('z_step_um')), fmt(q.cfg.get('z_range_um')))
        ]
        if dot:
            facts.append(
                'Rejected bursts %s     /     Max motion %s px     /     Limit %s px     /     Field Z range %s µm'
                %
                (fmt(r['rejected_bursts'], 0), fmt(r['max_motion_px']),
                 fmt(q.cfg.get('motion_limit_px')), fmt(r['field_range_um'])))
        for i, line in enumerate(facts):
            self.text(M, 620 + i * 13, line, 9.5, GRAY, width=BODY)
        notes = []
        for paragraph in r['run_notes'].splitlines():
            for line in simpleSplit(paragraph, 'Helvetica', 9.5, BODY - 58) or ['']:
                if line:
                    notes.extend(part for _, part in wordSplit(
                        line, BODY - 58, 'Helvetica', 9.5))
                else:
                    notes.append('')
        if notes:
            self.text(M, 650, 'Run notes', 9.5, TEAL, True)
            self.text(M + 58, 650, notes[0], 9.5)
            if len(notes) == 2:
                self.text(M + 58, 663, notes[1], 9.5)
            elif len(notes) > 2:
                self.text(M + 58, 663, 'Full notes on the next page.', 9, TEAL)
        findings = []
        if r.get('na_error_pct') is not None and getattr(q, 'code', '') != '01':
            findings.append('Estimated NA %s, signed error %+.1f%% relative to rating.' %
                            (fmt(r['estimated_na'], 3), r['na_error_pct']))
        if r.get('worst_mtf50') is not None:
            findings.append('Lowest site MTF50 %s cy/px across %d usable sites.' %
                            (fmt(r['worst_mtf50'], 3), r['mtf_sites']))
        self.para(682, ' '.join(findings), 9.5, INK, 2)
        actions = [note for note in q.notes if 'Check ' in note or 'Confirm ' in note]
        self.para(712, ' '.join(actions[:2] or q.notes[:1])
                  if q.notes else 'No warnings from the recorded checks.', 9.5,
                  RUST if q.notes else GRAY, 2)
        self.text(
            M,
            750,
            'Median peak MTF50 across Z   %s cy/px     /     Axial R-B   %s µm     /     Distortion k1   %s'
            % (fmt(r['peak_mtf50'], 3), fmt(
                r['axial_rb_um']), fmt(r['distortion_k1'], 4)),
            9,
            GRAY,
            width=BODY)
        self.text(M, 764, 'RUN    ' + r['run_id'], 8, GRAY, width=BODY)
        self.text(
            M, 777,
            'See Measurement conditions for all checks. Rated NA comes from the run record.',
            9, GRAY)

        if len(notes) > 2:
            for offset in range(0, len(notes), 48):
                self.start('Run notes', run_title(q), r['run_id'])
                for i, line in enumerate(notes[offset:offset + 48]):
                    self.text(M, 119 + 14 * i, line, 9.5)

    def conditions(self, q):
        m, r = q.m, q.row
        im = m.get('imager') or {}
        props = im.get('properties') or {}
        crop = im.get('crop') or {}
        cfg = q.cfg
        self.start('Measurement conditions', run_title(q),
                   'Recorded at acquisition    /    Camera controls use device units unless labeled.')

        def value(v):
            return '—' if v is None else str(v)

        def pair(a, b):
            return f'{a} × {b}' if a and b else '—'

        def controls(*names):
            return ' / '.join(value(props.get(k)) for k in names)

        size = next((rec for rec in q.run.captures()
                     if rec['step'] in ('center', 'reference', 'grid', 'clear')
                     and not rec.get('crop_origin')), None)
        actual = '—'
        if size:
            with Image.open(q.run.abspath(size)) as frame:
                actual = pair(*frame.size)
        rows = [
            ('Microscope / serial', ' / '.join(value((m.get('microscope') or {}).get(k))
                                               for k in ('model', 'serial'))),
            ('Target / feature', ' / '.join([value((m.get('slide') or {}).get('target')),
                                             value(cfg.get('primary'))])),
            ('Camera source / format', ' / '.join(value(im.get(k)) for k in ('source', 'pixel_format'))),
            ('Native / selected size (px)', pair(im.get('native_width'), im.get('native_height'))
             + ' / ' + pair(im.get('width'), im.get('height'))),
            ('Crop L / R / T / B (px)', ' / '.join(value(crop.get(k)) for k in ('left', 'right', 'top', 'bottom'))),
            ('Stored frame (px) / capture', actual + ' / ' +
             {'raw': 'Unprocessed', 'processed': 'Processed'}.get(im.get('capture_mode'), 'Unknown')),
            ('Exposure / automatic', value(im.get('exposure')) + ' / ' + value(im.get('auto_exposure'))),
            ('Camera gain / software gain', value(props.get('Gain', props.get('expoagain'))) + ' / ' +
             ('Bypassed' if im.get('capture_mode') == 'raw' else value(im.get('software_gain')))),
            ('Gamma / sharpness / contrast', controls('Gamma', 'Sharpness', 'Contrast')),
            ('White balance temperature / auto', controls('White Balance Temperature', 'Auto White Balance Temperature')),
            ('Software white balance gains', 'Bypassed' if im.get('capture_mode') == 'raw'
             else value(im.get('white_balance_gains'))),
            ('Camera WB gains R / G / B', controls('White balance (red)', 'White balance (green)', 'White balance (blue)')),
            ('Grid / actual half-field fraction', pair(cfg.get('grid_n'), cfg.get('grid_n')) +
             ' / ' + fmt((m.get('field') or {}).get('grid_extent')) if 'grid' in cfg.get('steps', []) else '—'),
            ('Z step / sweep half-range (µm)', fmt(cfg.get('z_step_um'), 3) + ' / ' + fmt(cfg.get('z_range_um'))),
            ('Stage Z increment (µm)', fmt((((m.get('motion') or {}).get('epsilon') or {}).get('z') or 0) * 1000 or None, 3)),
            ('Settling (s) / motion limit (px)', value(m.get('tracking_settle_s')) + ' / ' + value(cfg.get('motion_limit_px'))),
            ('Acquisition duration (s)', fmt(m.get('seconds'), 1)),
            ('Acquisition software', value((m.get('pyuscope') or {}).get('description'))),
            ('Analysis / diagnostic versions', value(q.a.get('analysis_version')) + ' / ' +
             value(q.d.get('stamp', {}).get('version')))]
        y = self.table(107, ['Setting', 'Recorded value'], rows, 18, first=205)
        self.text(M, y + 25, 'Interpreting this run', 13, INK, True)
        y = self.para(y + 45, 'A dash indicates an unavailable setting. Processing can alter edge contrast. '
                      'These records do not establish which corrections ran on each frame.', 9.5)
        if r.get('run_notes'):
            self.text(M, y + 15, 'Operator notes are on the run summary.', 9.5, TEAL)
            y += 16
        self.text(M, y + 24, 'Acquisition and analysis checks', 12, INK, True)
        y += 44
        for note in q.notes or ['No warnings from the recorded checks.']:
            for line in simpleSplit(note, 'Helvetica', 9.5, BODY):
                if y > 778:
                    self.start('Measurement conditions', run_title(q), 'Checks continued')
                    y = 116
                self.text(M, y, line, 9.5, GRAY)
                y += 14

    def methods(self):
        self.start('Methods', 'How to read the measurements',
                   'Interpretation guide    /    Applies to the measurements available in this report.')
        entries = [
            ('Measured sharpness', 'MTF50 is the frequency where normalized contrast transfer falls to half. '
             'The circular method fits a bright dot and measures its edge in 16 sectors. At least eight must pass. '
             'The site result is the median of their 50% crossings. The system includes the camera, lighting and target.'),
            ('Field and color', 'Each site uses the captured image with the highest accepted grayscale focus score. '
             'Red, green and blue use this same frame. Field medians exclude the return visit. Corner medians and minima '
             'use available sites only. These summaries describe local focus across the sampled region.'),
            ('Derived scale and magnification', 'Ruler spacing gives object scale in µm per output pixel. '
             'Multiply cycles/pixel by 1,000 and divide by that scale for line pairs/mm. Reference-scaled magnification '
             'uses the nominal magnification of run 01 times the ratio of reference scale to test scale.'),
            ('Focus and repeatability', 'FWHM is the full width of the focus score at half its height above baseline. '
             'A supported peak can survive without a width. The center repeat checks drift. Field Z range includes '
             'stage tilt and drift. Crosshair focus compares vertical and horizontal arms after removing a plane.'),
            ('Estimated and rated NA', 'Rated NA comes from the run record. MTF-equivalent NA scales the reference rating '
             'by the median matched physical MTF50 ratio. Width-equivalent NA uses the square root of the inverse width '
             'ratio at each matched site. Each requires five shared sites including the center on the 3 × 3 grid.'),
            ('Comparison limits', 'The combined estimate averages both estimates. Signed error is estimate minus rating. '
             'NA error is N/A for run 01 because it sets the reference scale. Aberrations, processing or pupil fill can '
             'lower the estimates. They do not independently measure the physical aperture.'),
            ('Provisional parfocal offset', 'The offset is the test minus reference mean center Z, using first and repeat '
             'visits. Changed starting XY suppresses it. Verify that the stage datum and target mounting remained stable. '
             'A single run cannot establish absolute parfocal distance.'),
            ('Quality checks', 'Read coverage alongside any summary. Burst rejection indicates instability during capture. '
             'An unusual focus split or color offset merits a repeat after checking seating and alignment. Flat spread '
             'compares shading before and after a trial correction. No calibration is installed by the test.')]
        y = 117
        for heading, body in entries:
            self.text(M, y, heading, 12, TEAL, True)
            y = self.para(y + 18, body, 10, INK, 6) + 20

    def transfer(self, q):
        r = q.row
        self.start('Resolution', run_title(q),
                   'Camera channels at the same selected focus    /    Spatial frequencies in cycles per output pixel')
        self.chart(plots.transfer, q, 'transfer', 112)
        self.para(316, 'Curves show the median response across accepted sectors at each frequency. '
                  'The reported MTF50 takes the median of individual crossings. The two need not coincide. '
                  'Through-focus points show measurements at captured Z levels.', 9.5)
        rows = [('Combined', fmt(r['center_mtf50'], 4), fmt(r['mtf50_cy_px'], 4),
                 fmt(r['mtf50_lp_mm'], 1), str(r['mtf_sites']))]
        for ch in MTF_CHANNELS:
            key = ch + '_mtf50'
            rows.append((ch.capitalize(), fmt(r['center_' + key], 4), fmt(r[key], 4),
                         fmt(r[key + '_lp_mm'], 1), str(r[key + '_sites'])))
        self.table(374, ['Signal', 'Center (cy/px)', 'Field (cy/px)', 'Field (lp/mm)', 'Sites'],
                   rows, 22, first=120)
        self.text(M, 518, 'Field variation', 13, INK, True)
        self.table(534, ['Combined signal', 'MTF50 (cy/px)'], [
            ('Lowest accepted site', fmt(r['worst_mtf50'], 4)),
            ('Median of available corners', fmt(r['corner_mtf50'], 4)),
            ('Center repeat', fmt(r['return_mtf50'], 4)),
            ('Median of through-focus maxima', fmt(r['peak_mtf50'], 4))], 21)
        self.para(666, 'The maximum through focus selects the largest MTF50 in each sweep and can favor noise. '
                  'Field results instead select focus by the grayscale focus score. A missing center fit can leave '
                  'the initial center median as a fallback in the combined row.', 10)
        self.para(729, 'Use the field maps to locate weak regions. A color difference can arise from focus, '
                  'lighting, sensor sampling or processing. The channels have overlapping spectral responses.', 10)

    def coverage(self, q):
        r = q.row
        self.start('Measurement coverage', run_title(q),
                   'Each count excludes the separate center return.')
        planned = r['planned_sites']
        fields = [('Best focus', 'accepted_sites'), ('Focus width', 'width_sites'),
                  ('Circular MTF50', 'mtf_sites'), ('Red MTF50', 'red_mtf50_sites'),
                  ('Green MTF50', 'green_mtf50_sites'), ('Blue MTF50', 'blue_mtf50_sites'),
                  ('Green directional split', 'green_split_sites')]
        y = self.table(110, ['Measurement', 'Usable sites'],
                       [(label, f'{r[key]} / {planned}') for label, key in fields])
        if 'stability_timeout_s' in q.cfg:
            self.text(M, y + 19, 'Extra stability retry budget per visit    /    %s s' %
                      q.cfg['stability_timeout_s'], 10, GRAY)
            y += 25
        if r.get('paired_mtf_sites') is not None:
            self.text(M, y + 20,
                      'Shared with reference    /    MTF %d    /    Width %d' %
                      (r['paired_mtf_sites'], r['paired_width_sites']), 10, TEAL)
            y += 30
        if q.problems:
            self.text(M, y + 28, 'Missing or partial measurements', 13, INK, True)
            y += 40
            problems = list(q.problems.items())
            while problems:
                count = int((706 - y) / 18) - 1
                if count < 1:
                    self.start('Measurement coverage', run_title(q), 'Continued')
                    y = 110
                    continue
                y = self.table(y, ['Site', 'Reason'], problems[:count], 18, first=115)
                problems = problems[count:]
            self.para(y + 18, 'Peak-only fits can support MTF or focus position without a full width. '
                      'Check vibration and missing Z steps. For a peak near a limit, verify clearance '
                      'before extending the sweep.', 9)
        self.para(770, 'The return visit measures drift. Only registered runs with matching starting XY qualify for a provisional parfocal delta.', 9)

    def optical(self, q):
        self.start(
            'Field and color', run_title(q),
            'Paired dot edges    /    X samples the left and right arcs. Y samples the top and bottom arcs.'
        )
        self.chart(plots.field, q, 'field', 103)
        self.para(
            302,
            'Maps use the stage visit indices. Unusable sites are blank. Focus includes stage drift, target tilt and the optical system.',
            9.5)
        self.chart(plots.direction, q, 'directions', 329)
        self.text(M, 537, 'Orientation and color checks', 14, INK, True)
        rows = []
        for key, v in list(q.d['sites'].items()) + [
            ('Return', dict(direction=q.d.get('return', {})))
        ]:
            p = v['direction']
            col = v.get('color') or {}
            rows.append([
                key,
                fmt(p.get('gray', {}).get('split_um')),
                fmt(p.get('green', {}).get('split_um')),
                fmt(col.get('dx_px')),
                fmt(col.get('dy_px'))
            ])
        self.table(
            550,
            ['Site', 'X - Y (µm)', 'Green (µm)', 'R-B X (px)', 'R-B Y (px)'],
            rows[:10], 16)
        self.para(
            746,
            'Splits use independently located peaks. Red minus blue uses a fit to half-height contours. Check partial peak coverage before interpreting a split. Dashes indicate missing or rejected results.',
            9.5)

    def illumination(self, q):
        r = q.row
        profile = q.m['results']['illumination']
        self.start('Usable field', run_title(q),
                   'Illumination and sharpness have different limits. The plotted points show where focus was sampled.')
        self.chart(plots.illumination, q, 'illumination', 104)
        def unit(v, suffix, digits=1):
            return fmt(v, digits) + suffix if v is not None else '—'
        cutoff = r['field50_diameter_px']
        rows = [
            ('Area above half background level', unit(r['illuminated_pct'], '%', 2)),
            ('Directions with a 50% crossing', f"{profile['crossings']} / {profile['spokes']}"),
            ('First cutoff, equivalent diameter', (unit(cutoff, ' px', 0) +
              '   /   ' + unit(r['field50_diameter_um'], ' µm')) if cutoff else 'Beyond sampled area'),
            ('Projected cutoff diameter at sensor', unit(r['field50_sensor_mm'], ' mm', 2)),
            ('Sensor diagonal', unit(r['sensor_diagonal_mm'], ' mm', 2)),
            ('Centered circle fully in frame', unit(r['inscribed_field_um'], ' µm')),
            ('Largest span between accepted MTF sites', unit(r['tested_span_um'], ' µm')),
            ('Worst MTF50 at center focus', unit(r['center_plane_worst_mtf50'], ' cy/px', 3) +
             '   /   %d sites' % r['center_plane_sites']),
            ('Lowest outer MTF50 relative to center', unit(r['worst_edge_relative_pct'], '%')),
            ('Largest outer focus offset from center', unit(r['center_to_edge_focus_range_um'], ' µm')),
            ('Field scale', r.get('field_scale_source') or 'Unavailable')]
        y = self.table(306, ['Field measurement', 'Result'], rows, 18, first=284)
        self.text(M, y+24, 'How to read the boundary', 13, INK, True)
        y = self.para(y+44, 'The reported diameter is twice the shortest radius where the MR400 background '
                      'falls below half its near-axis level across neighboring directions. The center dot is '
                      'excluded from the reference. Unseen directions are limited by the sensor.', 9.5)
        y = self.para(y+14, 'This estimate includes the lamp, microscope, camera response and target. '
                      'It cannot establish the rated objective field number. A flat target can provide an '
                      'independent check. The largest tested span only describes the sampled dot centers.', 9.5)
        if r.get('field_scale_source') == 'provisional rulers':
            y = self.para(y+14, '* The two rulers agree, but a separate scale check raised a warning. '
                          'Dimensions are provisional. See Independent checks.', 9.5, RUST)
        focus = q.m.get('suite_focus_mm') or {}
        if focus and 'dot70' in focus:
            self.text(M, y+28, 'Target focus compensation', 12, INK, True)
            self.para(y+46, 'Sweep centers relative to the small dot  •  ' +
                      '     '.join(label + ' ' + fmt((focus[key] - focus['dot70'])*1000, 1) + ' µm'
                                   for key, label in [('dot150', 'Large dot'), ('crosshairs', 'Crosshairs')]
                                   if key in focus), 9.5)

    def auxiliary(self, q):
        r = q.row
        d = q.d
        self.start(
            'Independent checks', run_title(q),
            'Stationary crosshairs    /    Fine rulers and nominal dot diameters    /    Illumination'
        )
        self.chart(plots.orientation, [q], 'orientation', 103)
        self.para(
            300,
            'Crosshair levels %s / %s. Residual RMS %s µm. The signed split is vertical minus horizontal median focus after removing a fitted plane. Dot shifts use camera coordinates.'
            % (fmt(r['grid_accepted'], 0), fmt(r['grid_planned'],
                                               0), fmt(r['grid_rms_um'])), 9.5)
        sc = d.get('scale') or {}
        targets = sc.get('targets', {})
        rows = []
        for key, label in [('ruler_x', 'Fine ruler X'),
                           ('ruler_y', 'Fine ruler Y'), ('dot70', '70 µm dot'),
                           ('dot150', '150 µm dot')]:
            v = targets.get(key, {})
            sample = sc.get('samples', {}).get(key, {})
            rows.append([
                label,
                fmt(v.get('n'), 0),
                fmt(v.get('um_per_pixel'), 6),
                fmt(v.get('span'), 5),
                fmt(sample.get('rb_px'))
            ])
        self.table(346, ['Scale check', 'Frames', 'µm/px', 'Span', 'R-B (px)'],
                   rows)
        self.para(
            464,
            'Only the two 10 µm rulers set the scale. Dot diameters check consistency. Ruler color uses tick phase. A failed check withholds physical MTF and scale-derived magnification.',
            9.5)
        controls = d.get('controls', [])
        if controls:
            rows = [[
                fmt(v['exposure'], 0),
                fmt(v['span_px']),
                fmt(v.get('mtf50'), 3),
                fmt(v.get('dy_px')), v['reason'] or 'Accepted'
            ] for v in controls]
            self.table(510, [
                'Exposure control', 'Span (px)', 'MTF50', 'R-B Y (px)',
                'Status'
            ], rows)
            z = q.run.captures(step="control")[0]['pos'].get('z')
            self.text(
                M,
                603,
                'Fixed Z %s mm. Compare within this bracket only. Main MTF uses local focus.'
                % fmt(z, 5),
                9,
                GRAY,
                width=BODY)
        else:
            self.para(
                519,
                'No exposure bracket recorded. The maximum MTF50 across each accepted sweep has a site median of %s cycles/pixel. This sensitivity check can favor noise.'
                % fmt(r['peak_mtf50'], 3), 9.5)
        self.text(M, 620, 'Illumination screen', 14, INK, True)
        flat = d.get('flat')
        if flat:
            self.para(
                642,
                'Checkerboard shading spread %s%% before and %s%% after. Frame median span %s%%. Candidate dip %s%% at %s in the captured frame. Confirm on an independent grid before assigning a cause.'
                % (fmt(flat.get('before_pct')), fmt(
                    flat.get('after_pct')), fmt(flat.get('level_span_pct')),
                   fmt(flat.get('local_drop_pct')),
                   flat.get('candidate_xy_px', '—')), 10)
        else:
            self.para(642,
                      'No independent flat-field grid recorded for this run.')
        if d.get('texture'):
            self.para(
                709,
                'Dot texture correlation %s after registration and %s with a 40 px displacement. Stronger aligned correlation suggests detail that travels with the target. Flat-field dips require separate confirmation.'
                % (fmt(r['target_texture']), fmt(r['displaced_texture'])), 9.5)
        else:
            self.para(
                709,
                'Each grid half predicts broad shading on the other half. The screen does not install a correction. It cannot identify which optical surface carries a mark.',
                9.5)
        if q.links:
            self.text(
                M, 771,
                'Supplemental acquisitions are listed in the machine-readable report.',
                9, TEAL)

    def key(self, group, y):
        # Grow the number of columns with page width, keeping the key short.
        columns = max(2, (len(group) + 4) // 5)
        width = self.body / columns
        for i, q in enumerate(group):
            x = M + i % columns * width
            top = y + 16 * (i // columns)
            self.box(x, top, 22, 14, plots.color(i))
            self.text(x + 5, top + 10, q.code, 8.5, WHITE, True)
            self.text(x + 28, top + 10, title(q), 9, INK, i == 0, width - 32)
        return y + 16 * ((len(group) + columns - 1) // columns)

    def evidence(self, group):
        from uscope.objective_eval import analysis, fiducial
        cols = (len(group) + 1) // 2
        self.start(
            'Comparison', 'Image evidence',
            'Center dot at selected focus    /    Lower edge, 144 × 40 pixels    /    01 is the reference',
            max(BODY, cols * 128))
        space = self.body / cols
        for i, q in enumerate(group):
            x = M + space * (i % cols)
            y = 108 + 272 * (i // cols)
            w = space - 7
            self.box(x, y, w, 18, plots.color(i))
            label = q.code + '   ' + q.short
            size = min(9, (w - 12) /
                       self.c.stringWidth(label, 'Helvetica-Bold', 1))
            self.text(x + 6, y + 12, label, max(7, size), WHITE, True, w - 11)
            n = q.cfg.get('grid_n', 1) // 2
            center = q.d['sites'].get(f'x{n}y{n}')
            if center:
                path = q.run.abspath(center['file'])
                self.image(path, x, y + 22, w, 126)
                dot = fiducial.locate(analysis.load_image(path))
                if dot:
                    cx = int(dot['x'])
                    edge = round(dot['y'] + dot['diameter_px'] / 2)
                    with Image.open(path) as im:
                        strip = im.crop((cx - 72, edge - 20, cx + 72,
                                         edge + 20)).convert('RGB')
                        self.c.drawImage(ImageReader(strip),
                                         x,
                                         H - y - 194,
                                         w,
                                         42,
                                         preserveAspectRatio=True,
                                         anchor='c')
            else:
                self.text(x, y + 90, 'No center dot', 9, GRAY)
            r = q.row
            baseline = group[0].row['mtf50_lp_mm']
            relative = 'Reference' if not i else 'No paired result'
            if i and r.get('paired_sites') and baseline and r['mtf50_lp_mm']:
                relative = '%.1f%% of reference' % (100 * r['mtf50_lp_mm'] /
                                                    baseline)
            self.text(x, y + 210, relative, 9, INK, True)
            self.text(
                x, y + 225, 'Field sites   %s / %s' %
                (fmt(r['accepted_sites'], 0), fmt(r['planned_sites'], 0)), 9,
                GRAY)
            self.text(x, y + 240,
                      'Rejected bursts   ' + fmt(r['rejected_bursts'], 0), 9,
                      GRAY)
        self.text(M, 660, 'Reading the images', 14, INK, True)
        self.para(
            684,
            'The strips show the same pixel area at the lower edge. Compare edge definition and color fringes. Marks that follow the dot across objectives are likely on the target.',
            10)
        self.para(
            727,
            'Percentages compare median physical MTF50 with the reference. See each run summary for motion, drift and exclusions. A center image alone does not establish performance across the field.',
            10)

    def compare(self, group):
        width = max(BODY, 155 + 46 * len(group))
        sub = f'{len(group)} runs    /    Reference 01    /    {title(group[0])}'
        self.start('Comparison', 'Objective comparison', sub, width)
        sections = [
            ('Objective and sampling', [
                ('Nominal magnification (×)', 'nominal_mag', 1),
                ('Reference-scaled mag. (×)', 'relative_mag', 2),
                ('Object scale (µm/px)', 'scale_um_px', 5)]),
            ('Numerical aperture', [
                ('MTF-equivalent NA', 'na_mtf_proxy', 3),
                ('Focus-width-equivalent NA', 'na_width_proxy', 3),
                ('Combined estimated NA', 'estimated_na', 3),
                ('Rated NA', 'rated_na', 2),
                ('NA error', 'na_error', 3),
                ('NA error (%)', 'na_error_pct', 1)]),
            ('Sharpness at local focus', [
                ('Field median MTF50 (lp/mm)', 'mtf50_lp_mm', 0),
                ('Field median MTF50 (cy/px)', 'mtf50_cy_px', 3),
                ('Center MTF50 (cy/px)', 'center_mtf50', 3),
                ('Center repeat MTF50 (cy/px)', 'return_mtf50', 3),
                ('Corner median MTF50 (cy/px)', 'corner_mtf50', 3),
                ('Lowest site MTF50 (cy/px)', 'worst_mtf50', 3)]),
            ('Color at common focus', [
                ('Red field MTF50 (cy/px)', 'red_mtf50', 3),
                ('Green field MTF50 (cy/px)', 'green_mtf50', 3),
                ('Blue field MTF50 (cy/px)', 'blue_mtf50', 3),
                ('Red - blue vertical (px)', 'rb_vertical_px', 2),
                ('Red - blue horizontal (px)', 'rb_horizontal_px', 2)]),
            ('Focus and alignment', [
                ('Focus width FWHM (µm)', 'width_um', 2),
                ('Parfocal offset* (µm)', 'parfocal_um', 2),
                ('Field Z range (µm)', 'field_range_um', 2),
                ('Crosshair V - H focus (µm)', 'grid_split_um', 2),
                ('Green dot X - Y focus (µm)', 'green_split_um', 2),
                ('Red - blue focus (µm)', 'axial_rb_um', 2)]),
            ('Illumination', [
                ('Area above half level (%)', 'illuminated_pct', 1),
                ('50% diameter at sensor (mm)', 'field50_sensor_mm', 2),
                ('50% field diameter (µm)', 'field50_diameter_um', 0),
                ('Flat spread before (%)', 'flat_before_pct', 2),
                ('Flat spread after (%)', 'flat_after_pct', 2)]),
            ('Measurement quality', [
                ('Center drift (µm)', 'drift_um', 2),
                ('Accepted focus sites', 'accepted_sites', 0),
                ('Usable MTF sites', 'mtf_sites', 0),
                ('Crosshair levels', 'grid_accepted', 0),
                ('Rejected bursts', 'rejected_bursts', 0)])]
        y = 106
        for heading, fields in sections:
            rows = []
            muted = set()
            for label, key, digits in fields:
                # Only mute quantities defined by comparing the reference to itself.
                if key in ('relative_mag', 'na_mtf_proxy', 'na_width_proxy',
                           'estimated_na', 'na_error', 'na_error_pct', 'parfocal_um'):
                    muted.add((len(rows) + 1, 1))
                values = []
                for q in group:
                    v = fmt(q.row.get(key), digits)
                    if q.row.get(key) is None:
                        v = missing_code(q, key)
                    if key in ('na_error', 'na_error_pct') and q.row.get(key) is not None:
                        if float(v) > 0:
                            v = '+' + v
                        elif float(v) == 0:
                            v = fmt(0, digits)
                    total = {
                        'accepted_sites': 'planned_sites',
                        'mtf_sites': 'planned_sites',
                        'grid_accepted': 'grid_planned'
                    }.get(key)
                    if total and q.row.get(total):
                        v += '/' + fmt(q.row[total], 0)
                    values.append(v)
                rows.append([label] + values)
            y = self.table(
                y, [heading] + [q.code
                                for q in group], rows, 12.45, first=155, muted=muted) + 4
        self.text(M, y + 14, 'Objective key', 13, INK, True)
        y = self.key(group, y + 25)
        self.para(
            y + 16,
            'Gray cells mark self-comparisons for reference 01. * Provisional offset from 01. Color values are field medians. XY = shifted start, REG = setup mismatch, REF = insufficient reference or paired data, MOT = unstable, Z = focus coverage, FIT = fit failed, dash = unavailable. See coverage and methods for details.',
            9.5)
        self.start('Comparison', 'Optical performance', sub, width)
        self.chart(plots.performance, group, 'performance', 101)
        self.chart(plots.focus, group, 'focus', 293)
        self.chart(plots.orientation, group, 'orientation', 487)
        self.para(
            686,
            'Dots show individual samples. Dark bars mark medians. N/A indicates missing or rejected data. Focus curves are normalized to their own range and aligned at the fitted center peak.',
            9)
        self.key(group, 712)
        if any(q.row.get('estimated_na') is not None for q in group):
            self.start('Comparison', 'Numerical aperture estimates', sub, width)
            self.chart(plots.estimates, group, 'na', 122, 230)
            self.para(382, 'Open circles show ratings. Colored diamonds show combined estimates. '
                      'Signed error is relative to the rating. Run 01 sets the scale, so its error is N/A.', 11)
            self.text(M, 458, 'What a difference means', 14, INK, True)
            self.para(483, 'These are equivalent performance estimates. A low estimate can reflect aberrations, '
                      'misalignment or lighting. Confirm the setup and repeat measurements before attributing a '
                      'difference to the physical aperture.', 10.5)
            self.text(M, 589, 'Objective key', 13, INK, True)
            self.key(group, 605)


def publish(paths,
            output=None,
            individual=False,
            spec=None,
            force=False,
            flavor=None,
            log=None):
    if not paths or (individual and len(paths) != 1):
        raise ValueError("Provide one run for an individual report")
    links = results.supplements(spec)
    items = [results.load(path, links, force) for path in paths]
    if output is None and not individual:
        if not flavor:
            flavor = "_vs_".join(q.row["serial"] or q.row["label"]
                                 for q in items)
        output = comparison_path(paths[0], flavor)
    out = Path(output if output is not None else paths[0])
    out.mkdir(parents=True, exist_ok=True)
    name = 'report' if individual else 'comparison'
    graph_dir = out / (name + '-graphs')
    graph_dir.mkdir(exist_ok=True)
    if not individual:
        for i, item in enumerate(items, 1):
            item.code = f'{i:02}'
            results.match(items[0], item)
    rows = [dict(**q.row, warnings=' | '.join(q.notes)) for q in items]
    with NamedTemporaryFile(dir=out, suffix='.pdf', delete=False) as f:
        tmp = Path(f.name)
    staging = TemporaryDirectory(dir=out)
    folder = Path(staging.name)
    try:
        book = Book(tmp, folder)
        if not individual:
            book.compare(items)
            if any(q.d['sites'] for q in items):
                book.evidence(items)
        for item in items:
            book.overview(item)
            if item.d['sites']:
                book.transfer(item)
                book.optical(item)
            if (item.m.get('results') or {}).get('illumination'):
                book.illumination(item)
            if item.cfg.get('dot_mode') and item.row['planned_sites']:
                book.coverage(item)
            if item.d['crosshairs'] or item.d.get('scale') or item.d.get(
                    'flat') or item.d.get('controls'):
                book.auxiliary(item)
            book.conditions(item)
        book.methods()
        book.c.save()
        with (out / (name + '.csv')).open('w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        info = [
            dict(metrics=row,
                 source=q.run.path,
                 supplements=q.links,
                 diagnostics=q.d) for row, q in zip(rows, items)
        ]
        (out / (name + '.json')).write_text(
            json.dumps(info, indent=2, allow_nan=False))
        dest = out / (name + '.pdf')
        # Only prune files recorded by our own previous export.
        index = graph_dir / 'index.json'
        files = sorted(p.name for p in folder.glob('*.png'))
        if index.exists():
            for old in json.loads(index.read_text()):
                if old not in files and Path(old).name == old and old.endswith(
                        '.png'):
                    (graph_dir / old).unlink(missing_ok=True)
        for fn in files:
            os.replace(folder / fn, graph_dir / fn)
        index.write_text(json.dumps(files, indent=2))
        os.replace(tmp, dest)
    finally:
        staging.cleanup()
        if tmp.exists(): tmp.unlink()
    if log:
        log("Packaging report directory %s.tar.xz" % out)
    archive_directory(out)
    return dest
