"""Render reports from finished runs. All comparisons use the first run as reference."""
import csv
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from PIL import Image
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas

from uscope.objective_eval import plots, results
from uscope.objective_eval.run import comparison_path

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


def title(item):
    serial = item.row['serial']
    label = item.row['label']
    return (serial +
            '   /   ' if serial and serial not in label else '') + label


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
        for line in simpleSplit(msg, 'Helvetica', size, BODY)[:lines]:
            self.text(M, y, line, size, color)
            y += size + 4
        return y

    def box(self, x, y, w, h, color=PALE):
        self.c.setFillColor(HexColor(color))
        self.c.rect(x, H - y - h, w, h, stroke=0, fill=1)

    def start(self, section, heading, sub):
        if self.page: self.c.showPage()
        self.page += 1
        self.box(M, 26, 22, 4, TEAL)
        self.text(M + 29, 31, 'OBJECTIVE CHARACTERIZATION', 9, TEAL, True)
        self.text(W - M, 31, section.upper(), 9, GRAY, True, 235, True)
        self.text(M, 70, heading, 21, INK, True, BODY)
        self.text(M, 89, sub, 9, GRAY, width=BODY)
        self.box(M, 800, BODY, 1)
        self.text(M, 818, 'pyuscope    /    Optical measurements', 9, GRAY)
        self.text(W - M, 818, f'{self.page:02}', 9, TEAL, True, right=True)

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
        self.image(fn(arg, path), M, y, BODY, h)

    def table(self, y, headers, rows, step=20):
        first = 186 if len(headers) > 2 else 255
        col = (BODY - first) / (len(headers) - 1)
        for i, row in enumerate([headers] + rows):
            if not i or i % 2 == 0:
                self.box(M, y, BODY, step, INK if not i else PALE)
            for j, value in enumerate(row):
                x = M + first + j * col - 8 if j else M + 8
                self.text(x, y + step * .68, value, 9 if i else 8.5,
                          (INK if not j else TEAL) if i else WHITE, not i
                          or j > 0, (col if j else first) - 14, j > 0)
            y += step
        return y

    def overview(self, q):
        r = q.row
        m = q.m
        im = m.get('imager') or {}
        scope = m.get('microscope') or {}
        self.start(
            'Run summary', title(q),
            str(m.get('started_at', ''))[:19] + ' UTC    /    ' +
            str(scope.get('model', '')) + '    /    ' +
            str(scope.get('serial', '')) + '    /    ' + str(r['frames']) +
            ' frames')
        dot = q.cfg.get('dot_mode')
        stack = q.a.get('stationary')
        stats = [('RATED NA', fmt(r['rated_na'])),
                 ('MTF50   /   CY/PX',
                  fmt(r['mtf50_cy_px'] or r['center_mtf50'] or r['edge_mtf50'],
                      3)), ('FOCUS WIDTH   /   µm', fmt(r['width_um']))]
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
            ('Field of view (µm)', fmt(r['field_width_um'], 1) + ' × ' +
             fmt(r['field_height_um'], 1)),
            ('Circular MTF50 (lp/mm)', fmt(r['mtf50_lp_mm'], 0)),
            ('Green MTF50 (cy/px)', fmt(r['green_mtf50'], 3)),
            ('Center drift (µm)', fmt(r['drift_um'])),
            ('Crosshair split (µm)', fmt(r['grid_split_um'])),
            ('Vertical red - blue (px)', fmt(r['rb_vertical_px'])),
            ('Accepted field sites',
             fmt(r['accepted_sites'], 0) + ' / ' + fmt(r['planned_sites'], 0))
        ]
        for i, (name, value) in enumerate(rows):
            y = 193 + 20 * i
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
        self.text(M, 616, 'Acquisition quality', 14, INK, True)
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
            self.text(M, 637 + i * 17, line, 9.5, GRAY, width=BODY)
        self.para(
            678, ' '.join(q.notes) or
            'No acquisition warnings from the recorded checks. This is an imaging-system measurement.',
            9.5, RUST if q.notes else GRAY, 5)
        self.text(
            M,
            750,
            'Peak MTF50 across Z   %s cy/px     /     Axial R-B   %s µm     /     Distortion k1   %s'
            % (fmt(r['peak_mtf50'], 3), fmt(
                r['axial_rb_um']), fmt(r['distortion_k1'], 4)),
            9,
            GRAY,
            width=BODY)
        self.text(M, 764, 'RUN    ' + r['run_id'], 8, GRAY, width=BODY)
        self.text(
            M, 777,
            'Reported NA is the entered rating. Camera coverage does not determine objective field number.',
            9, GRAY)

    def optical(self, q):
        self.start(
            'Field and color', title(q),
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
            'Signed splits use independently bracketed peaks. Red minus blue uses a fit to half-height contours. A split that persists in green warrants a crosshair or rotation check. Dashes indicate missing or rejected results.',
            9.5)

    def auxiliary(self, q):
        r = q.row
        d = q.d
        self.start(
            'Independent checks', title(q),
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

    def evidence(self, group, ref):
        self.start(
            'Comparison', 'Image evidence and interpretation',
            'Best-focus dot captures    /    Matched settings required for numerical comparisons'
        )
        space = (BODY + 8) / len(group)
        for i, item in enumerate(group):
            x = M + space * i
            width = space - 8
            self.text(x, 120, item.short, 11, TEAL, True, width)
            n = item.cfg.get('grid_n', 1) // 2
            center = item.d['sites'].get(f'x{n}y{n}')
            if not center:
                self.text(x, 158, 'No center dot', 9, GRAY)
                continue
            path = item.run.abspath(center['file'])
            self.image(path, x, 132, width, 130)
            from uscope.objective_eval import analysis, fiducial
            dot = fiducial.locate(analysis.load_image(path))
            if dot:
                cx = int(dot['x'])
                edge = round(dot['y'] + dot['diameter_px'] / 2)
                with Image.open(path) as im:
                    strip = im.crop((cx - 72, edge - 20, cx + 72,
                                     edge + 20)).convert('RGB')
                    self.c.drawImage(ImageReader(strip),
                                     x,
                                     H - 315,
                                     width,
                                     42,
                                     preserveAspectRatio=True,
                                     anchor='c')
        self.para(
            336,
            'Lower strips show a 144 × 40 pixel crop of the lower edge. Check the blue and yellow fringes, fine marks and edge definition at the same image scale.',
            9.5)
        self.text(M, 393, 'Performance relative to ' + ref.short, 14, INK,
                  True, BODY)
        for i, item in enumerate(group):
            r = item.row
            y = 419 + i * 47
            self.text(M, y, item.short, 10, TEAL, True, 108)
            sentence = 'Separate setup or incomplete measurement. See run notes.'
            if item is ref:
                sentence = 'Reference for paired estimates and provisional focus shifts.'
            elif r.get('paired_sites') and r.get(
                    'mtf50_lp_mm') and ref.row.get('mtf50_lp_mm'):
                sentence = 'Median physical MTF50 is %.1f%% of reference. %d matched sites.' % (
                    100 * r['mtf50_lp_mm'] / ref.row['mtf50_lp_mm'],
                    r['paired_sites'])
            self.text(M + 115, y, sentence, 9.5, INK, width=BODY - 115)
            self.text(
                M + 115,
                y + 15,
                'Field sites %s / %s     |     Center drift %s µm     |     Rejected bursts %s'
                % (fmt(r['accepted_sites'], 0), fmt(r['planned_sites'], 0),
                   fmt(r['drift_um']), fmt(r['rejected_bursts'], 0)),
                9,
                GRAY,
                width=BODY - 115)
        self.text(M, 628, 'How to interpret the numbers', 14, INK, True)
        y = self.para(
            652,
            'MTF50 is the median circular edge response at each site’s selected focus. Physical units require a checked ruler scale. Width is measured at half peak above the sweep minimum and depends on sweep span.',
            9.5)
        y = self.para(
            y + 9,
            'The reference NA is scaled by the median physical MTF ratio or the median square root of the inverse focus-width ratio across matched sites. These estimates include aberrations, sampling and illumination.',
            9.5)
        self.para(
            y + 9,
            'Focus shift compares the midpoint of the first and return center Z readings. Confirm a small difference with a reference swap before applying an offset. No calibration is installed by this report.',
            9.5)

    def compare(self, group, ref, offset):
        self.start(
            'Comparison', 'Objective comparison',
            f'Reference   /   {ref.short}      •      Runs {offset+1}–{offset+len(group)}'
        )
        rows = []
        for label, key, n in [('Rated NA', 'rated_na', 2),
                              ('MTF50 (cycles/px)', 'mtf50_cy_px', 3),
                              ('MTF50 (lp/mm)', 'mtf50_lp_mm', 0),
                              ('Focus width (µm)', 'width_um', 2),
                              ('Crosshair split (µm)', 'grid_split_um', 2),
                              ('Green dot split (µm)', 'green_split_um', 2),
                              ('Red - blue vertical (px)', 'rb_vertical_px',
                               2), ('Scale (µm/px)', 'scale_um_px', 5),
                              ('Relative magnification', 'relative_mag', 2),
                              ('Provisional Z delta (µm)', 'parfocal_um', 2),
                              ('NA proxy from MTF', 'na_mtf_proxy', 3),
                              ('NA proxy from width', 'na_width_proxy', 3),
                              ('Matched sites', 'paired_sites', 0)]:
            rows.append([label] + [fmt(q.row.get(key), n) for q in group])
        self.table(106, ['Measurement'] + [q.short for q in group], rows, 17)
        self.chart(plots.focus, group, 'focus', 362)
        self.chart(plots.orientation, group, 'orientation', 551)
        self.para(
            750,
            'NA proxies describe performance relative to the reference rating. They cannot establish pupil NA. Dashes indicate missing or incompatible data. See the run pages for drift, coverage and exposure checks.',
            9.5)


def publish(paths, output=None, individual=False, spec=None, force=False,
            flavor=None):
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
        for item in items:
            results.match(items[0], item)
    rows = [dict(**q.row, warnings=' | '.join(q.notes)) for q in items]
    with NamedTemporaryFile(dir=out, suffix='.pdf', delete=False) as f:
        tmp = Path(f.name)
    staging = TemporaryDirectory(dir=out)
    folder = Path(staging.name)
    try:
        book = Book(tmp, folder)
        if not individual:
            for i in range(0, len(items), 4):
                group = items[i:i + 4]
                book.compare(group, items[0], i)
                if any(q.d['sites'] for q in group):
                    book.evidence(group, items[0])
        for item in items:
            book.overview(item)
            if item.d['sites']: book.optical(item)
            if item.d['crosshairs'] or item.d.get('scale') or item.d.get(
                    'flat') or item.d.get('controls'):
                book.auxiliary(item)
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
        return dest
    finally:
        staging.cleanup()
        if tmp.exists(): tmp.unlink()
