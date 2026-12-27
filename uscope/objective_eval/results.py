"""Report inputs and matched comparisons. No hardware dependencies."""
from pathlib import Path
import json
import math
from types import SimpleNamespace

from uscope.objective_eval.campaign import (paired, _midpoint, _delta,
                                             registered_dot, same_start, site_metrics)
from uscope.objective_eval.compare import analyze_run
from uscope.objective_eval.diagnostics import MTF_CHANNELS, cached, center_plane, med, grid_stats
from uscope.objective_eval.run import EvalRun
from uscope.objective_eval import field


def supplements(spec):
    """Explicit links to separate grid/scale acquisitions from earlier workflows."""
    if not spec: return {}
    spec = Path(spec)
    out = {}
    for entry in json.loads(spec.read_text()):
        path = (spec.parent / entry['dot']).resolve()
        if path in out:
            raise ValueError('Duplicate supplemental data for ' + str(path))
        out[path] = dict(serial=entry['serial'],
                         rated_na=entry.get('rated_na'),
                         **{
                             k: str((spec.parent / entry[k]).resolve())
                             for k in ('grid', 'scale') if entry.get(k)
                         })
    return out


def field_quality(m, grid, sites):
    """Replay failures take precedence over first-pass acquisition status."""
    recorded = m.get('results') or {}
    positions = grid.get('positions', {})
    problems = {}
    for key in sorted(set(positions) | set(recorded.get('grid', {}))):
        p = positions.get(key, {})
        reason = p.get('issue')
        if p.get('best_dz_um') is None:
            reason = reason or recorded.get('grid', {}).get(key, {}).get('issue') or 'missing sweep'
        if reason:
            problems[key] = reason
            continue
        missing = []
        if p.get('width_um') is None:
            missing.append('missing half-height crossing')
        if not p.get('circular_mtf'):
            missing.append('circular MTF fit failed')
        if missing:
            problems[key] = ', '.join(missing)
    repeat = grid.get('repeat') or {}
    curve = repeat.get('curve') or {}
    if curve.get('issue') or curve.get('width_issue'):
        problems['return'] = curve.get('issue') or curve['width_issue']
    elif not repeat:
        problems['return'] = recorded.get('center_repeat', {}).get('issue') or 'missing sweep'
    if repeat and not curve.get('issue') and not repeat.get('circular_mtf'):
        problems['return'] = (problems.get('return', '') + ' circular MTF fit failed').strip()
    for key, site in sites.items():
        missing = [ch for ch in MTF_CHANNELS if ch + '_mtf50' in site
                   and site[ch + '_mtf50'] is None]
        if missing:
            problems[key + ' MTF'] = 'fit failed for ' + ', '.join(missing)
        green = site['direction'].get('green', {})
        if any(green.get('issues', [])):
            problems[key + ' green'] = ', '.join(filter(None, green['issues']))
        elif any(green.get('missing_width', [])):
            problems[key + ' green'] = 'split from peaks only'
    return problems


def load(path, links=None, force=False):
    path = Path(path).resolve()
    run = EvalRun.load(str(path))
    m = run.manifest
    if m.get('status') != 'ok':
        raise ValueError(f'{path}: expected a completed, successful run')
    a = analyze_run(str(path), force=force)
    d = cached(run, a, force=force)
    obj = m.get('objective') or {}
    cfg = m.get('config') or {}
    serial = obj.get('serial')
    link = (links or {}).get(path)
    notes = []
    rating = obj.get('na')
    previous = (m.get('results') or {}).get('superseded_stationary')
    if previous:
        notes.append('Initial crosshair sweep rejected (%s/%s levels). '
                     'Using the repeat.' %
                     (previous.get('accepted'), previous.get('planned')))
    imported = m.get('imported_measurements') or {}
    if imported:
        if not serial or imported['serial'] != serial:
            raise ValueError("Imported measurement serial mismatch")
        if imported.get('scale'):
            report = imported['scale']
            if report.get('serial') and report['serial'] != serial:
                raise ValueError("Scale serial mismatch")
            if not report.get('serial') and not (link or {}).get('scale'):
                notes.append('Legacy scale manually linked by run directory.')
            d = dict(d, scale=report)
        if imported.get('rated_na') is not None:
            if link and link.get('rated_na') not in (None, imported['rated_na']):
                raise ValueError("Conflicting NA ratings")
            link = dict(link or {'serial': serial}, rated_na=imported['rated_na'])
    if link:
        if link.get('rated_na') is not None:
            if not 0 < float(link['rated_na']) < 2 or (rating and rating
                                                       != link['rated_na']):
                raise ValueError("Conflicting or invalid NA rating")
            rating = float(link['rated_na'])
            if not obj.get('na'):
                notes.append('NA rating supplied after capture.')
        if serial != link['serial'] or (not serial and
                                        ('grid' not in link or 'scale' in link
                                         or link.get('rated_na') is not None)):
            raise ValueError("Supplement serial mismatch")
        if 'grid' in link:
            other = EvalRun.load(link['grid']).manifest
            if (other['status'] != 'ok'
                    or not other['config'].get('stationary')
                    or other['objective']['serial'] != serial
                    or any(other[k] != m[k]
                           for k in ('microscope', 'imager', 'motion'))
                    or other['slide']['target'] != m['slide']['target']):
                raise ValueError("Incompatible supplemental grid")
            if not serial and (other['config'].get('parent_run_id')
                               != m['run_id']
                               or other['objective']['label'] != obj['label']):
                raise ValueError(
                    "An unserialized grid needs an explicit matching parent run"
                )
            if (a.get('stationary') or {}).get('reason'):
                notes.append(
                    'Initial crosshair sweep rejected. Using a separate repeat.'
                )
            ga = analyze_run(link['grid'], force=force)
            if not ga.get('stationary') or ga['stationary'].get('reason'):
                raise ValueError("Rejected supplemental grid")
            a = dict(a,
                     stationary=ga['stationary'],
                     stationary_focus_mm=ga.get('stationary_focus_mm'))
            d = dict(d, crosshairs=grid_stats(a['stationary']))
        if 'scale' in link:
            report = json.loads(Path(link['scale']).read_text())
            if report.get('serial') and report['serial'] != serial:
                raise ValueError("Scale serial mismatch")
            if not report.get('serial'):
                notes.append('Legacy scale manually linked by run directory.')
            d = dict(d, scale=report)
    grid = a.get('grid') or {}
    stack = a.get('stationary') or {}
    color = d.get('sites') or {}
    flat = d.get('flat') or {}
    sc = d.get('scale') or {}
    notes.extend(sc.get('warnings', []))
    scale = None if sc.get('warnings') else sc.get('checked_um_per_pixel')
    if scale is not None:
        axes = sc.get('ruler_um_per_pixel', [])
        if len(axes) != 2 or not all(
                0 < v < 1.e4
                for v in axes) or not abs(sum(axes) / 2 - scale) < 1.e-8:
            raise ValueError('Invalid ruler scale')
    im = m.get('imager') or {}
    crop = im.get('crop') or {}
    w = (im.get('width') or 0) - crop.get('left', 0) - crop.get('right', 0)
    h = (im.get('height') or 0) - crop.get('top', 0) - crop.get('bottom', 0)
    w, h = im.get("stored_wh") or (w, h)
    positions = grid.get('positions', {})
    # If the two rulers agree but an auxiliary check failed, expose a
    # provisional field scale without authorizing derived NA or calibrated MTF.
    field_axes = sc.get("ruler_um_per_pixel")
    if (not field_axes or len(field_axes) != 2 or min(field_axes) <= 0
            or max(field_axes) / min(field_axes) > 1.01
            or any("ruler" in warning and not warning.startswith("dot")
                   for warning in sc.get("warnings", []))):
        field_axes = None
    profile = (m.get("results") or {}).get("illumination")
    if field_axes and not scale and profile:
        notes.append("Field dimensions use agreeing rulers provisionally. "
                     "Independent scale checks did not all pass.")
    field_values = field.metrics(profile, positions, field_axes, a.get("grid_extent"))
    fixed = center_plane(positions, color) if profile else {}
    field_values['center_plane_sites'] = len(fixed) if profile else None
    field_values['center_plane_worst_mtf50'] = min(fixed.values(), default=None)
    pitch = im.get('native_pixel_pitch_um')
    native_wh = [im.get('native_width'), im.get('native_height')]
    native = (profile and im.get('capture_mode') == 'raw'
              and pitch and pitch > 0 and profile['frame_wh'] == native_wh)
    diameter = field_values['field50_diameter_px']
    field_values['sensor_diagonal_mm'] = (
        math.hypot(*native_wh) * pitch / 1000 if native else None)
    field_values['field50_sensor_mm'] = (
        diameter * pitch / 1000 if native and diameter else None)
    pairs = site_metrics(positions)
    edges = {k: v for k, (_, v) in pairs.items() if v is not None}
    mtf = med(edges.values())
    last = cfg.get('grid_n', 1) - 1
    corners = [edges.get(f'x{x}y{y}') for x in (0, last) for y in (0, last)] if last else []
    mid = _midpoint(m, grid) if m.get('z0') is not None else None
    if stack.get('reason'):
        notes.append('Crosshair scan rejected: ' + stack['reason'] + '.')
    problems = field_quality(m, grid, color) if grid and cfg.get('dot_mode') else {}
    if grid.get('invalid_sites'):
        notes.append('%d field site(s) rejected.' % grid['invalid_sites'])
    if any('half-height' in reason or 'Z limit' in reason or 'peaks only' in reason
           for reason in problems.values()):
        notes.append('Partial focus curves. Check stability and Z clearance before widening the sweep.')
    if grid.get('rejected_bursts'):
        notes.append('%d bursts rejected before fitting.' %
                     grid['rejected_bursts'])
    if cfg.get('dot_mode') and 'grid' in cfg.get('steps', []) and mid is None:
        notes.append('No valid center pair for focus comparison.')
    if abs(grid.get('drift_um') or 0) >= (cfg.get('z_step_um')
                                          or float('inf')):
        notes.append(
            'Center moved by at least one Z step. Field range includes drift.')
    if flat.get('warning'): notes.append(flat['warning'])
    if im.get('auto_exposure'):
        notes.append(
            'Auto exposure recorded at setup. Check exposure matching.')
    vertical = med((v.get('color') or {}).get('dy_px') for v in color.values())
    center = a.get('center') or {}
    clear = a.get('clear') or {}
    row = dict(
        label=run.label(),
        run_notes=obj.get('notes') or '',
        serial=serial or '',
        run_id=m['run_id'],
        rated_na=rating,
        nominal_mag=obj.get('magnification'),
        exposure=im.get('exposure'),
        frames=len(run.captures()),
        scale_um_px=scale,
        field_width_um=w * field_axes[0] if w and field_axes else None,
        field_height_um=h * field_axes[1] if h and field_axes else None,
        field_scale_source=("checked" if scale else "provisional rulers"
                            if field_axes else None),
        capture_mode=im.get("capture_mode"),
        **field_values,
        mtf50_cy_px=mtf,
        worst_mtf50=min(edges.values(), default=None),
        corner_mtf50=med(corners),
        mtf50_lp_mm=mtf * 1000 / scale if scale and mtf else None,
        peak_mtf50=med(v['direction'].get('peak_mtf50')
                       for v in color.values()),
        target_texture=(d.get('texture') or {}).get('aligned'),
        displaced_texture=(d.get('texture') or {}).get('displaced'),
        center_mtf50=grid.get('best_center_mtf50')
        or (center.get('circular_mtf') or {}).get('median'),
        edge_mtf50=center.get('mtf50_cycles_px'),
        return_mtf50=((grid.get('repeat') or {}).get('circular_mtf')
                      or {}).get('mtf50'),
        width_um=med(w for w, _ in pairs.values()),
        center_z_mm=mid,
        drift_um=grid.get('drift_um'),
        field_range_um=grid.get('field_curvature_um'),
        accepted_sites=len(pairs) if grid else None,
        green_split_sites=sum(v['direction'].get('green', {}).get('split_um') is not None
                              for v in color.values()),
        field_issues=' | '.join(f'{k}: {v}' for k, v in problems.items()),
        mtf_sites=sum(v is not None for _, v in pairs.values()),
        width_sites=sum(w is not None for w, _ in pairs.values()),
        planned_sites=cfg.get('grid_n', 0)**2 if grid else None,
        rejected_bursts=grid.get('rejected_bursts'),
        max_motion_px=grid.get('max_motion_px'),
        rb_vertical_px=vertical,
        rb_horizontal_px=med(
            (v.get('color') or {}).get('dx_px') for v in color.values()),
        axial_rb_um=grid.get('axial_rb_um_mean'),
        dot_split_um=med(v['direction'].get('gray', {}).get('split_um')
                         for v in color.values()),
        green_split_um=med(v['direction'].get('green', {}).get('split_um')
                           for v in color.values()),
        grid_split_um=d['crosshairs'].get('split_um'),
        grid_rms_um=stack.get('residual_rms_um'),
        grid_z_mm=a.get('stationary_focus_mm'),
        grid_accepted=stack.get('accepted'),
        grid_planned=stack.get('planned'),
        clear_corner_center=clear.get('corner_center'),
        flat_before_pct=flat.get('before_pct'),
        flat_after_pct=flat.get('after_pct'),
        distortion_k1=(grid.get('distortion') or {}).get('k1'))
    n = cfg.get('grid_n', 1) // 2
    center_site = color.get(f'x{n}y{n}', {})
    for channel in MTF_CHANNELS:
        key = channel + '_mtf50'
        value = med(v.get(key) for v in color.values())
        row[key] = value
        row[key + '_sites'] = sum(v.get(key) is not None for v in color.values())
        row['center_' + key] = center_site.get(key)
        row[key + '_lp_mm'] = value * 1000 / scale if scale and value else None
    for key, sample in sc.get('samples', {}).items():
        if sample.get('endpoint'):
            notes.append(key + ' sharpest at sweep boundary.')
    if row['grid_split_um'] is not None and abs(
            row['grid_split_um']) >= 2 * (cfg.get('z_step_um') or 1):
        notes.append(
            'Crosshair orientations focus at least two steps apart. Check seating and rotation.'
        )
    if vertical is not None and abs(vertical) > 2:
        notes.append(
            'Vertical color separation exceeds two pixels. Check ruler agreement.'
        )
    if flat.get('dim_fraction', 0) >= .9 and flat.get('local_drop_pct',
                                                      0) >= 2:
        notes.append('Persistent local dip on flat. Check a second target.')
    return SimpleNamespace(run=run,
                           m=m,
                           a=a,
                           d=d,
                           row=row,
                           notes=notes,
                           cfg=cfg,
                           pairs=pairs,
                           problems=problems,
                           links=link,
                           short=serial or run.label())


def match(ref, item):
    """Absolute measurements remain visible even if relative values are withheld."""
    a, b = ref.m, item.m
    x, y = ref.row, item.row
    y.update(relative_mag=None,
             parfocal_um=None,
             na_width_proxy=None,
             na_mtf_proxy=None,
             estimated_na=None,
             na_error=None,
             na_error_pct=None,
             registration_match=None,
             paired_sites=None,
             paired_mtf_sites=None,
             paired_width_sites=None)
    same = (all(
        a.get(k) and a.get(k) == b.get(k)
        for k in ('microscope', 'imager', 'motion'))
            and a['microscope'].get('serial')
            and not a['imager'].get('auto_exposure')
            and (a.get('slide') or {}).get('target') == (b.get('slide')
                                                         or {}).get('target'))
    if not same:
        item.notes.append(
            'Different or unknown setup. Relative results withheld.')
        return
    if x['scale_um_px'] and y['scale_um_px'] and x['nominal_mag']:
        y['relative_mag'] = x['nominal_mag'] * x['scale_um_px'] / y[
            'scale_um_px']
    if not (ref.cfg.get('dot_mode') and item.cfg.get('dot_mode')
            and ref.cfg['primary'] == item.cfg['primary']):
        item.notes.append('Different dot targets. Focus and NA comparison withheld.')
        return
    y["registration_match"] = same_start(a, b)
    if y["registration_match"]:
        y['parfocal_um'] = _delta(y['center_z_mm'], x['center_z_mm'])
    else:
        item.notes.append('Changed XY registration. Parfocal delta withheld.')
        if not (registered_dot(a) and registered_dot(b)):
            item.notes.append('Missing dot check or XY probe. NA comparison withheld.')
            return
    if (ref.cfg.get('grid_n') != 3 or item.cfg.get('grid_n') != 3
            or ref.a['grid_extent'] != item.a['grid_extent'] or any(
                ref.cfg.get(k) != item.cfg.get(k)
                for k in ('z_step_um', 'motion_limit_px'))):
        item.notes.append('Field sampling differs. NA comparison withheld.')
        return
    y.update(
        paired(ref.pairs, item.pairs, x['scale_um_px'], y['scale_um_px'],
               x['rated_na'], y['rated_na'], is_reference=item is ref))
    if ref.cfg.get('z_range_um') != item.cfg.get('z_range_um'):
        item.notes.append('Different Z spans affect the width estimate.')
    if not y['na_width_proxy'] or not y['na_mtf_proxy']:
        item.notes.append(
            'Need reference NA, five shared sites including center per proxy and checked scales for MTF.')
