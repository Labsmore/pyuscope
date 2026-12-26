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

    def table(self, y, headers, rows, step=20, first=None):
        first = first or (186 if len(headers) > 2 else 255)
        col = (self.body - first) / (len(headers) - 1)
        for i, row in enumerate([headers] + rows):
            if not i or i % 2 == 0:
                self.box(M, y, self.body, step, INK if not i else PALE)
            for j, value in enumerate(row):
                x = M + first + j * col - 5 if j else M + 8
                self.text(x, y + step * .68, value, 9 if i else 8.5,
                          (INK if not j else TEAL) if i else WHITE, not i
                          or j > 0, (col if j else first) - 10, j > 0)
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
            'Signed splits use independently bracketed peaks. Red minus blue uses a fit to half-height contours. A split that persists in green warrants a crosshair or rotation check. Dashes indicate missing or rejected results.',
            9.5)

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
        width = max(BODY, 139 + 48 * len(group))
        sub = f'{len(group)} runs    /    Reference 01    /    {title(group[0])}'
        self.start('Comparison', 'Objective comparison', sub, width)
        sections = [('Resolution and sampling',
                     [('MTF50 (cycles/px)', 'mtf50_cy_px', 3),
                      ('MTF50 (lp/mm)', 'mtf50_lp_mm', 0),
                      ('Center MTF50 (cy/px)', 'center_mtf50', 3),
                      ('Return MTF50 (cy/px)', 'return_mtf50', 3),
                      ('Green MTF50 (cy/px)', 'green_mtf50', 3),
                      ('Focus width (µm)', 'width_um', 2),
                      ('Scale (µm/px)', 'scale_um_px', 5),
                      ('Relative magnification (×)', 'relative_mag', 2),
                      ('NA proxy from MTF', 'na_mtf_proxy', 3),
                      ('NA proxy from width', 'na_width_proxy', 3),
                      ('Estimated NA', 'estimated_na', 3),
                      ('Rated NA', 'rated_na', 2),
                      ('NA error', 'na_error', 3),
                      ('NA error (%)', 'na_error_pct', 1)]),
                    ('Focus and color',
                     [('Provisional Z delta (µm)', 'parfocal_um', 2),
                      ('Center drift (µm)', 'drift_um', 2),
                      ('Field Z range (µm)', 'field_range_um', 2),
                      ('Crosshair split (µm)', 'grid_split_um', 2),
                      ('Green dot split (µm)', 'green_split_um', 2),
                      ('Red - blue vertical (px)', 'rb_vertical_px', 2),
                      ('Red - blue horizontal (px)', 'rb_horizontal_px', 2)]),
                    ('Coverage and illumination',
                     [('Accepted field sites', 'accepted_sites', 0),
                      ('Crosshair levels', 'grid_accepted', 0),
                      ('Rejected bursts', 'rejected_bursts', 0),
                      ('Flat spread before (%)', 'flat_before_pct', 2),
                      ('Flat spread after (%)', 'flat_after_pct', 2)])]
        y = 106
        for heading, fields in sections:
            rows = []
            for label, key, digits in fields:
                values = []
                for q in group:
                    v = fmt(q.row.get(key), digits)
                    if key in ('na_error', 'na_error_pct') and q.row.get(key) is not None:
                        if float(v) > 0:
                            v = '+' + v
                        elif float(v) == 0:
                            v = fmt(0, digits)
                    total = {
                        'accepted_sites': 'planned_sites',
                        'grid_accepted': 'grid_planned'
                    }.get(key)
                    if total and q.row.get(total):
                        v += '/' + fmt(q.row[total], 0)
                    values.append(v)
                rows.append([label] + values)
            y = self.table(
                y, [heading] + [q.code
                                for q in group], rows, 17, first=139) + 7
        self.text(M, y + 14, 'Objective key', 13, INK, True)
        y = self.key(group, y + 25)
        self.para(
            y + 16,
            'Estimated NA averages the MTF and width proxies. NA error is the estimate minus the rating, also shown as a percentage of the rating. The reference sets the scale. Its zero error is by definition. Dashes mark unavailable results. Check drift before interpreting field range.',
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


def publish(paths,
            output=None,
            individual=False,
            spec=None,
            force=False,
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
