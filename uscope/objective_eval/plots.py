"""Noninteractive figures shared by individual and comparison reports."""
import colorsys
import numpy as np
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg

INK = '#153147'
TEAL = '#00796f'
RUST = '#bf542a'
COLORS = (TEAL, '#4556a1', RUST, '#96427d', '#967000', '#1482ba', '#548520',
          '#cc3154')


def color(index):
    if index < len(COLORS):
        return COLORS[index]
    rgb = colorsys.hsv_to_rgb((index * .61803399) % 1, .77, .65)
    return '#%02x%02x%02x' % tuple(round(v * 255) for v in rgb)


def _label(item, i, group):
    return f'{i+1:02}' if len(group) > 1 else item.short


def _missing(ax, i):
    ax.text(i,
            .5,
            'N/A',
            transform=ax.get_xaxis_transform(),
            color=INK,
            fontsize=8,
            ha='center')


def _panels(count=1):
    fig = Figure(figsize=(max(10.4, 2.8 + count * .95), 3.55),
                 layout='constrained')
    FigureCanvasAgg(fig)
    axes = fig.subplots(1, 2)
    for ax in axes:
        ax.spines[['top', 'right']].set_visible(False)
        ax.tick_params(labelsize=10, colors=INK)
        ax.grid(axis='y', alpha=.18)
        ax.set_axisbelow(True)
    return fig, axes


def save(fig, path):
    fig.savefig(path, dpi=155, facecolor='white')
    fig.clear()
    return path


def _line(ax, x, y, c, label):
    y = np.asarray(y, dtype=float)
    if not y.size or not np.ptp(y): return
    ax.plot(x, (y - y.min()) / np.ptp(y), '.-', lw=1.6, color=c, label=label)


def focus(group, path):
    fig, (ax, bx) = _panels(len(group))
    for x, item in enumerate(group):
        c = color(x)
        label = _label(item, x, group)
        count = len(ax.lines)
        grid = item.a.get('grid') or {}
        p = next((v for v in grid.get('positions', {}).values()
                  if v.get('field') == [0, 0]), {})
        if p.get('sweep_scores') and p.get('best_dz_um') is not None:
            z = np.asarray(p['sweep_dz_um']) - p['best_dz_um']
            _line(ax, z, p['sweep_scores'], c, label)
        if len(group) > 1 and len(ax.lines) == count:
            ax.plot([], [], color=c, ls='none', label=label + ' N/A')
        if len(group) == 1 and grid.get('drift_um') is not None:
            ret = grid['repeat']
            _line(ax,
                  np.asarray(ret['sweep_dz_um']) - p['best_dz_um'],
                  ret['sweep_scores'], RUST, 'Return')
        values = [v for _, (_, v) in sorted(item.pairs.items()) if v is not None]
        for i, value in enumerate(values):
            bx.scatter(x + (i - (len(values) - 1) / 2) * .045,
                       value,
                       color=c,
                       s=30,
                       alpha=.75)
        if values:
            bx.plot([x - .22, x + .22], [item.row['mtf50_cy_px']] * 2,
                    color=INK,
                    lw=2.5)
        elif len(group) > 1:
            _missing(bx, x)
    ax.set(title='Center focus score',
           xlabel='Z from first fitted peak (µm)',
           ylabel='Normalized score',
           ylim=(-.06, 1.08))
    if len(group) > 1:
        ax.legend(frameon=False,
                  fontsize=10,
                  ncol=(len(group) + 1) // 2,
                  loc='lower center',
                  bbox_to_anchor=(.5, 1.09),
                  columnspacing=1,
                  handletextpad=.4,
                  handlelength=1.6)
    elif ax.lines:
        ax.legend(frameon=False, fontsize=9)
    else:
        ax.text(.5,
                .5,
                'No accepted center sweep',
                ha='center',
                transform=ax.transAxes)
    bx.set(title='Circular MTF50 by field site',
           ylabel='Cycles / pixel',
           xticks=range(len(group)),
           xticklabels=[_label(q, i, group) for i, q in enumerate(group)],
           xlim=(-.5, len(group) - .5))
    if not bx.collections and len(group) == 1:
        bx.text(.5,
                .5,
                'No circular MTF measurements',
                ha='center',
                transform=bx.transAxes)
    return save(fig, path)


def direction(item, path):
    fig, (ax, bx) = _panels()
    n = item.cfg.get('grid_n', 1) // 2
    series = item.d['sites'].get(f'x{n}y{n}', {}).get('direction', {})
    for axis, key, title in ((ax, 'gray', 'Luminance'), (bx, 'green',
                                                         'Green channel')):
        s = series.get(key)
        if s:
            for k, c, label in [('x', TEAL, 'Left / right'),
                                ('y', RUST, 'Top / bottom')]:
                _line(axis, series['z'], s[k], c, label)
            if axis.lines: axis.legend(frameon=False, fontsize=9)
            if any(s['issues']): title += '  •  fit rejected'
        else:
            axis.text(.5,
                      .5,
                      'Not measured',
                      ha='center',
                      transform=axis.transAxes)
        axis.set(title=title,
                 xlabel='Z from sweep center (µm)',
                 ylabel='Normalized score')
    return save(fig, path)


def field(item, path):
    fig, axes = _panels()
    n = item.cfg['grid_n']
    for axis, key, title in zip(
            axes, ('focus', 'mtf'),
        ('Best focus (µm from start)', 'Circular MTF50 (cycles / pixel)')):
        arr = np.full((n, n), np.nan)
        for p in item.a['grid']['positions'].values():
            x, y = p['grid']
            if p.get('best_dz_um') is None: continue
            arr[y, x] = p['best_dz_um'] if key == 'focus' else (
                p.get('circular_mtf') or {}).get('mtf50', np.nan)
        axis.grid(False)
        im = axis.imshow(arr, cmap='viridis', interpolation='nearest')
        if n <= 7:
            for i, j in np.ndindex(arr.shape):
                val = arr[i, j]
                txt = '—' if np.isnan(val) else (
                    f'{val:+.2f}' if key == 'focus' else f'{val:.3f}')
                axis.text(j,
                          i,
                          txt,
                          ha='center',
                          va='center',
                          fontsize=min(12, 53 / n),
                          color=INK
                          if np.isnan(val) or im.norm(val) > .61 else 'white')
        axis.set(title=title, xticks=[], yticks=[])
        if np.isfinite(arr).any(): fig.colorbar(im, ax=axis, shrink=.8)
    return save(fig, path)


def orientation(group, path):
    fig, axes = _panels(len(group))
    for ax, key, title, ylabel in zip(
            axes, ('crosshairs', 'sites'),
        ('Crosshair focus after tilt removal', 'Red minus blue at dot edges'),
        ('Residual Z (µm)', 'Vertical displacement (px)')):
        ax.axhline(0, color='#9aabb3', lw=.8)
        for i, item in enumerate(group):
            data = item.d[key]
            if key == 'crosshairs':
                rows = [(data.get('vertical',
                                  []), -.16, TEAL, 'Vertical lines'),
                        (data.get('horizontal',
                                  []), .16, RUST, 'Horizontal lines')]
            else:
                rows = [([
                    v['color']['dy_px'] for v in data.values()
                    if v.get('color')
                ], 0, color(i), None)]
            if len(group) > 1 and not any(row[0] for row in rows):
                _missing(ax, i)
            for vals, offset, c, label in rows:
                if not vals: continue
                x = i + offset
                ax.scatter(x + np.linspace(-.085, .085, len(vals)),
                           vals,
                           s=17,
                           color=c,
                           alpha=.78,
                           label=label)
                ax.plot([x - .11, x + .11], [np.median(vals)] * 2,
                        color=INK,
                        lw=2)
        if not ax.collections and len(group) == 1:
            ax.text(.5,
                    .58,
                    'No accepted samples',
                    ha='center',
                    transform=ax.transAxes)
        elif key == 'crosshairs' and ax.collections:
            handles, labels = ax.get_legend_handles_labels()
            legend = dict(zip(labels, handles))
            ax.legend(legend.values(),
                      legend.keys(),
                      fontsize=8,
                      loc='upper center',
                      ncol=2,
                      frameon=False)
            ax.margins(y=.25)
        ax.set(title=title,
               ylabel=ylabel,
               xticks=range(len(group)),
               xticklabels=[_label(q, i, group) for i, q in enumerate(group)],
               xlim=(-.5, len(group) - .5))
    return save(fig, path)


def stack(item, path):
    fig, (ax, bx) = _panels()
    s = item.a['stationary']
    ax.plot(s['z_um'], s['strength'], '.-', color=TEAL)
    ax.set(title='Median crosshair sharpness',
           xlabel='Z from sweep center (µm)',
           ylabel='Edge energy')
    for key, c in [('x', TEAL), ('y', RUST)]:
        arms = [r for r in s['arms'] if r['axis'] == key]
        bx.scatter([r['x'] for r in arms], [r['y'] for r in arms],
                   c=[r['residual_um'] for r in arms],
                   cmap='coolwarm',
                   vmin=-max(abs(r['residual_um']) for r in s['arms']),
                   vmax=max(abs(r['residual_um']) for r in s['arms']),
                   marker='s' if key == 'x' else 'o',
                   s=42)
    bx.invert_yaxis()
    bx.set(title='Residual focus (µm)', xlabel='X (px)', ylabel='Y (px)')
    fig.colorbar(bx.collections[0], ax=bx)
    return save(fig, path)


def performance(group, path):
    fig, axes = _panels(len(group))
    for ax, key, title, units in zip(axes, ('mtf50_lp_mm', 'width_um'),
                                     ('Physical MTF50', 'Focus width'),
                                     ('Line pairs / mm', 'µm')):
        for i, item in enumerate(group):
            value = item.row.get(key)
            if value is None:
                _missing(ax, i)
                continue
            ax.bar(i, value, color=color(i), width=.63)
            ax.annotate(format(value,
                               '.0f' if key == 'mtf50_lp_mm' else '.2f'),
                        (i, value),
                        xytext=(0, 4),
                        textcoords='offset points',
                        ha='center',
                        color=INK,
                        fontsize=10)
        ax.margins(y=.18)
        ax.set(title=title,
               ylabel=units,
               xticks=range(len(group)),
               xticklabels=[_label(q, i, group) for i, q in enumerate(group)],
               xlim=(-.5, len(group) - .5))
    return save(fig, path)


def transfer(item, path):
    """Center response and MTF50 at each usable Z, in output pixel units."""
    fig, (ax, bx) = _panels()
    n = item.cfg['grid_n'] // 2
    site = item.d['sites'].get(f'x{n}y{n}', {})
    for name, c in [('combined', INK), ('red', '#b03632'),
                    ('green', TEAL), ('blue', '#3967c1')]:
        fit = site.get('responses', {}).get(name)
        if fit:
            y = fit['response']
            ax.plot(np.arange(len(y)) / 256, y, label=name.capitalize(),
                    color=c, lw=2 if name == 'combined' else 1.45)
    if ax.lines:
        ax.legend(frameon=False, fontsize=9)
    else:
        ax.text(.5, .5, 'No valid center response', ha='center', transform=ax.transAxes)
    ax.axhline(.5, color=INK, lw=.8, ls=':')
    ax.set(title='Center response at selected focus', xlim=(0, .5),
           ylim=(0, max(1.08, ax.get_ylim()[1])), xlabel='Cycles / pixel',
           ylabel='Normalized response')
    for series, label, c in [(site.get('direction'), 'Center', TEAL),
                             (item.d.get('return'), 'Repeat', RUST)]:
        if series and any(series.get('mtf50_by_z', [])):
            bx.plot(series['z'], series['mtf50_by_z'], '.-', color=c, label=label)
    if bx.lines:
        bx.legend(frameon=False, fontsize=9)
    else:
        bx.text(.5, .5, 'No usable sweep', ha='center', transform=bx.transAxes)
    bx.set(title='Combined MTF50 through focus', xlabel='Z from start (µm)',
           ylabel='Cycles / pixel', ylim=(0, max(.2, bx.get_ylim()[1])))
    return save(fig, path)


def estimates(group, path):
    fig, (ax, bx) = _panels(len(group))
    for i, item in enumerate(group):
        r = item.row
        for key, marker, c, name in [('rated_na', 'o', INK, 'Rated'),
                                      ('estimated_na', 'D', color(i), 'Estimated')]:
            if r.get(key) is not None:
                ax.scatter(i, r[key], facecolor='none' if marker == 'o' else c,
                           edgecolor=c, s=92 if marker == 'o' else 25, marker=marker,
                           label=name if i == 0 else None)
        if r.get('estimated_na') is None:
            _missing(ax, i)
        if r.get('na_error_pct') is None:
            _missing(bx, i)
        else:
            bx.bar(i, r['na_error_pct'], color=color(i), width=.6)
    ax.set(title='Rated and estimated NA', ylabel='Numerical aperture')
    ax.set_ylim(bottom=0)
    bx.axhline(0, color=INK, lw=.7)
    bx.set(title='Estimate relative to rating', ylabel='Signed error (%)')
    for axis in (ax, bx):
        axis.set(xticks=range(len(group)), xticklabels=[q.code for q in group],
                 xlim=(-.5, len(group) - .5))
    return save(fig, path)


def illumination(item, path):
    '''Native sensor footprint and measured local-focus sharpness.'''
    import cv2
    from uscope.objective_eval import analysis
    profile = item.m['results']['illumination']
    w, h = profile['frame_wh']
    fig, (ax, bx) = _panels()
    frame = next(iter(item.run.captures(step='center')), None)
    if frame:
        image = analysis.load_image(item.run.abspath(frame))
        gray = analysis.to_gray(cv2.resize(image, (540, max(1, round(540*h/w))),
                                           interpolation=cv2.INTER_AREA))
        ax.imshow(gray / profile['reference_level'], extent=(0, w, h, 0),
                  cmap='cividis', vmin=0, vmax=1.15, aspect='equal')
    ax.grid(False)
    ax.set(xlim=(0, w), ylim=(h, 0), xlabel='Sensor X (px)', ylabel='Sensor Y (px)',
           title='Background and dot centers')
    radius = profile.get('cutoff_radius_px')
    if radius:
        t = np.linspace(0, 2*np.pi, 720)
        ax.plot(w/2 + radius*np.cos(t), h/2 + radius*np.sin(t), '--', color='white')
    from uscope.objective_eval import diagnostics
    positions = (item.a.get('grid') or {}).get('positions', {})
    fixed = diagnostics.center_plane(positions, item.d.get('sites', {}))
    for key, p in positions.items():
        if not p.get('feature_px'):
            continue
        x, y = p['feature_px']
        mtf = (p.get('circular_mtf') or {}).get('mtf50')
        ax.scatter(x, y, s=42, color=TEAL if mtf else RUST, edgecolors='white')
        r = np.hypot(x - w/2, y - h/2)
        if mtf:
            bx.scatter(r, mtf, s=44, color=TEAL, edgecolors='white', zorder=3)
        if key in fixed:
            bx.scatter(r, fixed[key], marker='+', s=53, color=INK, zorder=4)
    if positions:
        bx.scatter([], [], color=TEAL, label='Local focus')
    if fixed:
        bx.scatter([], [], marker='+', color=INK, label='Center focus')
    if radius:
        bx.axvline(radius, ls='--', color=RUST, label='First 50% falloff')
    if radius or positions:
        bx.legend(loc='lower left', frameon=False, fontsize=8)
    bx.set(xlabel='Distance from frame center (px)', ylabel='MTF50 (cycles/px)',
           title='Sharpness across the field', xlim=(0, np.hypot(w, h)/2))
    bx.set_ylim(bottom=0)
    return save(fig, path)
