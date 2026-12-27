"""Illuminated field estimate on the background surrounding a bright MR400 dot."""
import math

import cv2
import numpy as np


def illumination(image, dot):
    """Find the first broad fall below half the near-axis background.

    Sample small median-filtered patches on radial spokes. Stop each spoke
    at the sensor edge. Absence of a crossing is censored, never extrapolated.
    This is an intensity proxy, not a resolution criterion or a pupil diameter.
    """
    h, w = image.shape[:2]
    diagonal = math.hypot(w, h)
    radius = dot["diameter_px"] / 2
    start = radius * 1.2 + math.hypot(dot["x"] - w / 2, dot["y"] - h / 2)
    if start > .38 * min(w, h):
        return None
    # Downsample before converting to float on large sensors.
    shrink = max(1, int(min(w, h) / 384))
    small = cv2.resize(image, (w // shrink, h // shrink),
                       interpolation=cv2.INTER_AREA)
    gray = cv2.medianBlur(small, 5).astype(np.float32)
    if gray.ndim == 3:
        gray = gray.mean(axis=2)
    angles = np.arange(360)[:, None] * np.pi / 180
    radii = np.linspace(start, diagonal / 2, 160)
    x = (.5 + np.cos(angles) * radii / w) * gray.shape[1] - .5
    y = (.5 + np.sin(angles) * radii / h) * gray.shape[0] - .5
    samples = cv2.remap(gray, x.astype('f'), y.astype('f'), cv2.INTER_LINEAR,
                        borderMode=cv2.BORDER_CONSTANT, borderValue=-1)
    valid = (x >= 1) & (x < gray.shape[1] - 2) & (y >= 1) & (y < gray.shape[0] - 2)
    center = float(np.median(samples[:, :6]))
    if center <= 0 or np.percentile(samples[:, :6], 10) < center * .65:
        return None
    low = (samples < .5 * center) & valid
    # Require a broad, persistent drop to ignore dust and isolated marks.
    sustained = low[:, :-2] & low[:, 1:-1] & low[:, 2:]
    broad = sustained & np.roll(sustained, 1, 0) & np.roll(sustained, -1, 0)
    indices = np.where(broad.any(axis=1), broad.argmax(axis=1), -1)
    hits = indices[indices >= 0]
    limit = float(radii[hits.min()]) if hits.size else None
    return dict(threshold=.5, reference_level=center, cutoff_radius_px=limit,
                frame_wh=[w, h], spokes=len(angles), crossings=int(hits.size),
                cutoff_by_degree_px=[float(radii[i]) if i >= 0 else None
                                     for i in indices],
                inscribed_diameter_px=min(min(w, h), 2 * limit) if limit else min(w, h),
                area_fraction=float(np.mean(gray >= .5 * center)))


def safe_extent(profile, dot_radius, offset_px):
    """Keep the entire dot and margin for the MTF arcs inside the cutoff."""
    radius = (profile or {}).get("cutoff_radius_px")
    if radius is None:
        return 1.
    return 2 * (radius - dot_radius - offset_px - 28) / math.hypot(*profile['frame_wh'])


def metrics(profile, positions, axes, grid_extent):
    """Separate illumination, sensor coverage and the sampled sharpness span."""
    result = dict(illuminated_pct=None, field50_diameter_px=None,
                  field50_diameter_um=None, inscribed_field_um=None,
                  tested_span_um=None, worst_edge_relative_pct=None,
                  center_to_edge_focus_range_um=None)
    if not profile:
        return result
    w, h = profile['frame_wh']
    radius = profile.get('cutoff_radius_px')
    result['illuminated_pct'] = 100 * profile['area_fraction']
    if radius is not None:
        result['field50_diameter_px'] = 2 * radius
    if axes is not None:
        if radius is not None:
            result['field50_diameter_um'] = 2 * radius * min(axes)
        result['inscribed_field_um'] = min(
            w * axes[0], h * axes[1],
            result['field50_diameter_um'] or math.inf)
    valid = [p for p in positions.values() if p.get('feature_px') and
             p.get('best_dz_um') is not None and not p.get('issue')
             and (p.get('circular_mtf') or {}).get('mtf50')]
    if not valid:
        return result
    if axes is not None and len(valid) >= 2:
        xy = np.array([p['feature_px'] for p in valid]) * axes
        result['tested_span_um'] = float(np.linalg.norm(
            xy[:, None] - xy, axis=2).max())
    center = next((p for p in valid if p.get('field') == [0, 0]), None)
    outer = [p for p in valid if grid_extent and p.get('field') and
             max(map(abs, p['field'])) >= grid_extent - 1.e-6]
    if center and outer:
        result['worst_edge_relative_pct'] = 100 * min(
            p['circular_mtf']['mtf50'] for p in outer) / center['circular_mtf']['mtf50']
        result['center_to_edge_focus_range_um'] = max(
            abs(p['best_dz_um'] - center['best_dz_um']) for p in outer)
    return result
