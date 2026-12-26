"""Noninteractive figures shared by individual and comparison reports."""
import numpy as np
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg

INK = '#153147'
TEAL = '#00796f'
RUST = '#bf542a'
COLORS = (TEAL, '#4556a1', RUST, '#96427d')


def _panels():
    fig = Figure(figsize=(10.4, 3.55), layout='constrained')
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
    fig, (ax, bx) = _panels()
    for item, c in zip(group, COLORS):
        grid = item.a.get('grid') or {}
        p = next((v for v in grid.get('positions', {}).values()
                  if v.get('field') == [0, 0]), {})
        if p.get('sweep_scores') and p.get('best_dz_um') is not None:
            z = np.asarray(p['sweep_dz_um']) - p['best_dz_um']
            _line(ax, z, p['sweep_scores'], c, item.short[:21])
        if len(group) == 1 and grid.get('drift_um') is not None:
            ret = grid['repeat']
            _line(ax,
                  np.asarray(ret['sweep_dz_um']) - p['best_dz_um'],
                  ret['sweep_scores'], RUST, 'Return')
        for i, (key, (_, value)) in enumerate(sorted(item.pairs.items())):
            bx.scatter(group.index(item) + (i -
                                            (len(item.pairs) - 1) / 2) * .045,
                       value,
                       color=c,
                       s=30,
                       alpha=.75)
        if item.pairs:
            x = group.index(item)
            bx.plot([x - .22, x + .22], [item.row['mtf50_cy_px']] * 2,
                    color=INK,
                    lw=2.5)
    ax.set(title='Center focus score',
           xlabel='Z from first fitted peak (µm)',
           ylabel='Normalized score',
           ylim=(-.06, 1.08))
    if ax.lines: ax.legend(frameon=False, fontsize=9)
    else:
        ax.text(.5,
                .5,
                'No accepted center sweep',
                ha='center',
                transform=ax.transAxes)
    bx.set(title='Circular MTF50 by field site',
           ylabel='Cycles / pixel',
           xticks=range(len(group)),
           xticklabels=[q.short[:13] for q in group],
           xlim=(-.5, len(group) - .5))
    if not bx.collections:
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
    fig, axes = _panels()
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
                ], 0, COLORS[i], None)]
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
        if not ax.collections:
            ax.text(.5,
                    .58,
                    'No accepted samples',
                    ha='center',
                    transform=ax.transAxes)
        elif key == 'crosshairs':
            handles, labels = ax.get_legend_handles_labels()
            ax.legend(handles[:2],
                      labels[:2],
                      fontsize=8,
                      loc='upper center',
                      ncol=2,
                      frameon=False)
            ax.margins(y=.25)
        ax.set(title=title,
               ylabel=ylabel,
               xticks=range(len(group)),
               xticklabels=[q.short[:13] for q in group],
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
