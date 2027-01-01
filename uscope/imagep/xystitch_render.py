"""Render solved translation-only xystitch projects to RGB tile pyramids."""
from pathlib import Path
import tempfile

import cv2
import numpy as np

from uscope.imagep.pushbroom_stitch import TILE, pyramid, read_image


def geometry(size, tiles, angle=0):
    """Rotate the solved layout and its pixels together in a single transform."""
    w, h = size
    corners = np.array([[0, 0], [w - 1, 0], [0, h - 1], [w - 1, h - 1]])
    rotation = cv2.getRotationMatrix2D((0, 0), angle, 1.)[:, :2]
    offset = corners @ rotation.T
    extent = np.ceil(np.ptp(offset, axis=0) - 1e-8).astype(int) + 1
    starts = np.array([[x - dx, y - dy] for y, x, _, dx, dy in tiles]) @ rotation.T
    starts -= starts.min(axis=0)
    positions = {}
    for start, (_, _, name, _, _) in zip(starts, tiles):
        x, y = np.rint(start).astype(int)
        matrix = np.column_stack((rotation, start - [x, y] - offset.min(axis=0)))
        positions[name] = (x, y, matrix)
    wh = np.rint(starts.max(axis=0)).astype(int) + extent
    return tuple(map(int, wh)), tuple(map(int, extent)), positions


def bands(directory, size, extent, positions, crop, weight, log):
    """Keep just the source tiles intersecting one output band in memory."""
    left, top, right, bottom = crop
    w, h = extent
    active = {}
    missing = 0
    for y0 in range(top, bottom, TILE):
        y1 = min(bottom, y0 + TILE)
        total = np.zeros((y1 - y0, right - left, 3), np.float32)
        counts = np.zeros(total.shape[:2], np.float32)
        for name, (x, y, matrix) in positions.items():
            xlo, xhi = max(x, left), min(x + w, right)
            ylo, yhi = max(y, y0), min(y + h, y1)
            if xhi <= xlo or yhi <= ylo:
                continue
            if name not in active:
                active[name] = read_image(directory / name, size)
            region = np.s_[ylo-y0:yhi-y0, xlo-left:xhi-left]
            dst = xhi - xlo, yhi - ylo
            transform = matrix.copy()
            transform[:, 2] += [x - xlo, y - ylo]
            bgr = cv2.warpAffine(active[name], transform, dst,
                                 flags=cv2.INTER_CUBIC,
                                 borderMode=cv2.BORDER_REPLICATE)
            alpha = cv2.warpAffine(weight, transform, dst)
            counts[region] += alpha
            total[region] += bgr * alpha[:, :, None]
            if y + h <= y1:
                del active[name]
        blank = counts == 0
        missing += np.count_nonzero(blank)
        counts[blank] = 1
        total /= counts[:, :, None]
        log(f"Rendered {y1-top}/{bottom-top} lines, {missing} uncovered pixels")
        yield cv2.cvtColor(cv2.convertScaleAbs(total), cv2.COLOR_BGR2RGB)
        del total, counts


def render(pto, directory, output, um_per_px, *, angle=0, crop=None,
           gamma=1., highlights=1., log=print):
    """Use xystitch's native pixel coordinates, ignoring Hugin canvas scaling."""
    from xystitch.feather import layout, ramp
    from xystitch.pto.project import PTOProject
    if not np.isfinite(um_per_px) or um_per_px <= 0 or not np.isfinite(angle):
        raise ValueError("Invalid pixel calibration or angle")
    size, tiles = layout(PTOProject.from_file_name(str(pto)))
    (w, h), extent, positions = geometry(size, tiles, angle)
    log(f"Full canvas {w} x {h} px")
    if crop is None:
        crop = 0, 0, w, h
    left, top, right, bottom = crop
    if not (0 <= left < right <= w and 0 <= top < bottom <= h):
        raise ValueError("Invalid crop in rotated canvas")
    weight = np.outer(ramp(size[1]), ramp(size[0]))
    stream = bands(Path(directory), size, extent, positions, crop, weight, log)
    if not np.isfinite([gamma, highlights]).all() or min(gamma, highlights) <= 0:
        raise ValueError("Tone exponents must be finite and positive")
    if gamma != 1. or highlights != 1.:
        x = np.linspace(0, 1, 256)**(1 / gamma)
        curve = np.rint(255 * (1 - (1 - x)**highlights)).astype(np.uint8)
        stream = (cv2.LUT(band, curve) for band in stream)
    output = Path(output)
    output.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        work = Path(tmp)
        pyramid(stream, (right - left, bottom - top), 1000 / um_per_px,
                work, log, subsampling=(1, 1))
        for name in ("overview.jpg", "panorama.tif"):
            (work / name).replace(output / name)
