"""Bounded-memory stitcher for the overlapping tile grid from a pushbroom scan.

A row is made of independent sweeps. Neighbours within a sweep share
pixels, while section boundaries and adjacent rows need registration.
Keep missing matches anchored to the grid rather than interpreting a blank
or repetitive patch as a measurement. Render the sparse grid in bands.
"""
from collections import defaultdict
import json
import math
from pathlib import Path
import tempfile

import cv2
import numpy as np


def read_grid(scan, directory):
    if "pushbroom" not in scan["pconfig"]:
        raise ValueError("A complete pushbroom scan is required")
    return read_tiles(scan, directory)


def read_tiles(scan, directory):
    """Load one complete, possibly sparse, XY panorama."""
    pc = scan["pconfig"]
    grid = scan.get("points-xy3p") or scan.get("points-xy2p")
    if not grid or scan.get("status") != "complete":
        raise ValueError("A complete panorama is required")
    files = scan["files"]
    if not files or len(files) != grid["points_to_generate"]:
        raise ValueError("Missing tiles in scan metadata")
    size = tuple(pc["imager"]["final_wh_hint"])
    scale = size[0] / pc["imager"]["x_view"]
    tiles = {}
    for name, info in files.items():
        if name != Path(name).name:
            raise ValueError("Invalid tile name")
        path = Path(directory) / name
        if not path.is_file():
            raise FileNotFoundError(f"Missing tile: {path}")
        key = info["col"], info["row"]
        pos = info["position"]
        if key in tiles:
            raise ValueError("Duplicate tile " + name)
        tiles[key] = (path, np.array([pos["x"], -pos["y"]]) * scale)
    return tiles, size, scale


def read_image(path, size, mode=cv2.IMREAD_COLOR):
    im = cv2.imread(str(path), mode)
    if im is None or im.shape[1::-1] != size:
        raise ValueError(f"Unreadable or incorrectly sized tile {path}")
    return im


def patch_matches(a, b, step, *, parts=3, subpixel=False, search_limit=90):
    """Yield independent overlap measurements (dx, dy, correlation)."""
    dx, dy = np.rint(step).astype(int)
    h, w = a.shape
    x0, y0 = max(dx, 0), max(dy, 0)
    x1, y1 = min(w + dx, w), min(h + dy, h)
    pad = min(search_limit, min(x1 - x0, y1 - y0) // 3)
    if pad < 6:
        return
    # Multiple local patches can disagree when the stage vibrates. Prefer
    # a consensus over a single strong peak on a repeating array.
    vertical = abs(dx) < abs(dy)
    for i in range(parts):
        sx, sy = x0, y0
        ph, pw = y1 - y0, x1 - x0
        if vertical:
            pw //= parts
            sx += i * pw
        else:
            ph //= parts
            sy += i * ph
        region = a[sy:sy+ph, sx:sx+pw]
        border = min(pad, ph // 3, pw // 3)
        if border < 5:
            continue
        patch = region[border:-border, border:-border]
        if patch.std() < 3:
            continue
        search = b[sy - dy:sy - dy + ph, sx - dx:sx - dx + pw]
        scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < .52 or min(x, y) <= 0 or max(x, y) >= 2 * border:
            continue
        def peak(left, right):
            curvature = left + right - 2 * score
            return .5 * (left - right) / curvature if curvature < -1e-6 else 0.

        xf, yf = x, y
        if subpixel:
            xf += peak(scores[y, x-1], scores[y, x+1])
            yf += peak(scores[y-1, x], scores[y+1, x])
        scores[max(0, y-7):y+8, max(0, x-7):x+8] = -1
        if score - scores.max() < .035:
            continue
        yield dx + border - xf, dy + border - yf, score


def displacement(a, b, step):
    """Measure b's origin relative to a in a restricted search around step."""
    hits = list(patch_matches(a, b, step))
    if not hits:
        return None
    hits = np.array(hits)
    distance = np.linalg.norm(hits[:, None, :2] - hits[None, :, :2], axis=2)
    cluster = distance < 12
    i = np.argmax(cluster.sum(axis=1) + hits[:, 2])
    if len(hits) > 1 and cluster[i].sum() == 1:
        return None
    return np.median(hits[cluster[i], :2], axis=0), float(hits[i, 2])


def matches(tiles, size, log, measure=displacement):
    """Keep just two neighbouring rows of grayscale input."""
    cache = {}
    last = None
    for key in sorted(tiles, key=lambda k: k[::-1]):
        col, row = key
        if row != last:
            cache = {k: v for k, v in cache.items() if k[1] == row - 1}
            log(f"Registering row {row}")
            last = row
        path, pos = tiles[key]
        im = cache[key] = read_image(path, size, cv2.IMREAD_GRAYSCALE)
        for neighbour in ((col - 1, row), (col, row - 1)):
            if neighbour in cache:
                step = pos - tiles[neighbour][1]
                yield neighbour, key, measure(cache[neighbour], im, step)


def solve(tiles, pairs):
    """Robust least squares for translations, regularized by measured pitch."""
    from scipy.sparse import coo_matrix, diags
    from scipy.sparse.linalg import spsolve

    keys = list(tiles)
    index = {k: i for i, k in enumerate(keys)}
    if not pairs:
        if len(tiles) == 1:
            return {keys[0]: np.zeros(2, dtype=int)}, dict(pairs=0, measured=0)
        raise ValueError("No adjacent tiles")
    a, b, values = zip(*pairs)
    n = len(pairs)
    incidence = coo_matrix((np.tile([-1., 1.], n),
                            (np.repeat(np.arange(n), 2),
                             [index[k] for p in zip(a, b) for k in p])),
                           shape=(n, len(keys))).tocsr()
    nominal = np.array([tiles[k][1] for k in keys])
    predicted = incidence @ nominal
    axis = np.array([int(i[1] != j[1]) for i, j in zip(a, b)])
    measured = np.array([v is not None for v in values])
    if not measured.any():
        raise ValueError("No reliable overlap matches")
    delta = np.array([v[0] if v is not None else p
                      for v, p in zip(values, predicted)])
    pitch = np.zeros((2, 2))
    for dim in range(2):
        mask = (axis == dim) & measured
        if mask.sum() >= 3:
            pitch[dim] = np.median((delta - predicted)[mask], axis=0)
    base = nominal + np.array(keys) @ pitch
    target = delta - incidence @ base
    target[~measured] = 0
    weights = measured.astype(float)
    for _ in range(5):
        matrix = incidence.T @ diags(weights + .025) @ incidence
        matrix.setdiag(matrix.diagonal() + .0003)
        correction = spsolve(matrix.tocsc(),
                             incidence.T @ (weights[:, None] * target))
        error = np.linalg.norm(incidence @ correction - target, axis=1)
        weights = measured / (1 + (error / 7) ** 2)
    positions = base + correction
    positions -= positions.min(axis=0)
    good = measured & (error < 15)
    connected = {k for i in np.flatnonzero(good) for k in (a[i], b[i])}
    stats = dict(pairs=n, measured=int(measured.sum()), accepted=int(good.sum()),
                 predicted_only=len(keys) - len(connected),
                 unconnected=[tiles[k][0].name for k in keys if k not in connected],
                 horizontal_accepted=int(good[axis == 0].sum()),
                 vertical_accepted=int(good[axis == 1].sum()),
                 median_error_px=float(np.median(error[measured])),
                 p90_error_px=float(np.percentile(error[measured], 90)),
                 pitch_correction_px=pitch.tolist())
    return dict(zip(keys, np.rint(positions).astype(int))), stats


TILE = 512


def bands(tiles, size, positions, width, height, log, gain=None):
    """Feather where distances to competing tile edges are nearly equal."""
    w, h = size
    dx = np.minimum(np.arange(w), np.arange(w)[::-1])
    dy = np.minimum(np.arange(h), np.arange(h)[::-1])
    distance = np.minimum(dx[None, :], dy[:, None]).astype(np.int16)
    by_band = defaultdict(list)
    for k, (x, y) in positions.items():
        for i in range(y // TILE, (y + h - 1) // TILE + 1):
            by_band[i].append(k)
    active = {}
    for i, top in enumerate(range(0, height, TILE)):
        if i % 10 == 0:
            log(f"Blending line {top} of {height}")
        bottom = min(height, top + TILE)
        out = np.zeros((bottom - top, width, 3), np.uint8)
        best = np.full(out.shape[:2], -32, np.int16)
        for k in by_band[i]:
            x, y = positions[k]
            if k not in active:
                active[k] = read_image(tiles[k][0], size)
                if gain is not None:
                    active[k] = cv2.multiply(active[k], gain, dtype=cv2.CV_8U)
            low, high = max(top, y), min(bottom, y + h)
            region = np.s_[low - top:high - top, x:x+w]
            source = slice(low-y, high-y)
            rgb = active[k][source]
            score = best[region]
            weight = distance[source]
            # Only blend a narrow seam to keep small registration errors
            # from blurring the entire overlap.
            delta = weight - score
            target = out[region]
            mask = np.abs(delta) < 16
            if mask.any():
                alpha = (.5 + delta[mask].astype(np.float32) / 32)[:, None]
                target[mask] = target[mask] * (1 - alpha) + rgb[mask] * alpha + .5
            cv2.copyTo(rgb, cv2.compare(delta, 16, cv2.CMP_GE), target)
            np.maximum(score, weight, out=score)
            if y + h <= bottom:
                del active[k]
        yield cv2.cvtColor(out, cv2.COLOR_BGR2RGB)


def blocks(band):
    for x in range(0, band.shape[1], TILE):
        yield np.ascontiguousarray(band[:, x:x + TILE])


class ReducedLevel:
    """Spool already-compressed tiles for one sub-IFD in raster order.

    Reduce adjacent bands in pairs before JPEG encoding, so lower levels
    are never downsampled from JPEGs. The base image can exceed both RAM
    and free disk. Keep only one pending half-band per zoom level.
    """
    def __init__(self, scratch, child, preview):
        self.scratch = scratch
        self.child = child
        self.preview = preview
        self.sizes = []
        self.pending = None

    def add(self, band):
        h, w = band.shape[:2]
        if h % 2 or w % 2:
            band = cv2.copyMakeBorder(band, 0, h % 2, 0, w % 2,
                                      cv2.BORDER_REPLICATE)
        small = cv2.resize(band, ((w + 1) // 2, (h + 1) // 2),
                           interpolation=cv2.INTER_AREA)
        if self.pending is None:
            self.pending = small
        else:
            self.write(np.vstack((self.pending, small)))
            self.pending = None

    def write(self, band):
        import imagecodecs
        if self.child:
            self.child.add(band)
        if self.preview is not None:
            self.preview.append(band)
        for tile in blocks(band):
            h, w = tile.shape[:2]
            if h < TILE or w < TILE:
                tile = cv2.copyMakeBorder(tile, 0, TILE - h, 0, TILE - w,
                                          cv2.BORDER_REPLICATE)
            data = imagecodecs.jpeg_encode(tile, level=94, subsampling="420")
            self.sizes.append(len(data))
            self.scratch.write(data)

    def encoded(self):
        if self.pending is not None:
            self.write(self.pending)
            self.pending = None
        self.scratch.seek(0)
        for n in self.sizes:
            yield self.scratch.read(n)
        self.scratch.close()


def pyramid(stream, wh, scale, out, log, *, subsampling=(2, 2)):
    """Write a tiled BigTIFF and a browser-sized overview in one pass."""
    import tifffile
    from contextlib import ExitStack
    width, height = wh
    levels = max(0, math.ceil(math.log2(max(wh) / TILE)))
    thumb = max(0, levels - 3)
    preview = []
    with ExitStack() as stack:
        writer = stack.enter_context(tifffile.TiffWriter(out / "panorama.tif",
                                                         bigtiff=True))
        reduced = {}
        for i in range(levels, 0, -1):
            scratch = stack.enter_context(tempfile.TemporaryFile(dir=out))
            reduced[i] = ReducedLevel(scratch, reduced.get(i + 1),
                                      preview if i == thumb else None)

        def base():
            for band in stream:
                if levels:
                    reduced[1].add(band)
                if not thumb:
                    preview.append(band)
                yield from blocks(band)

        for level in range(levels + 1):
            log(f"Level {level}: {width} x {height}")
            ppm = scale * 10 / 2**level
            writer.write(reduced[level].encoded() if level else base(),
                         shape=(height, width, 3), dtype=np.uint8,
                         photometric="rgb", compression="jpeg",
                         compressionargs=dict(level=94), tile=(TILE, TILE),
                         subsampling=(2, 2) if level else subsampling,
                         maxworkers=2, resolution=(ppm, ppm),
                         resolutionunit="CENTIMETER", metadata=None,
                         subifds=levels if not level else None,
                         subfiletype=1 if level else 0)
            width, height = (width + 1) // 2, (height + 1) // 2
    if not cv2.imwrite(str(out / "overview.jpg"),
                       cv2.cvtColor(np.vstack(preview), cv2.COLOR_RGB2BGR),
                       [cv2.IMWRITE_JPEG_QUALITY, 95]):
        raise IOError("Could not write preview")


def stitch_grid(tiles, size, scale, out, log=print):
    pairs = list(matches(tiles, size, log))
    positions, stats = solve(tiles, pairs)
    return render_grid(tiles, size, scale, out, positions, stats, log)


def render_grid(tiles, size, scale, out, positions, stats, log, gain=None,
                jxl=False):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    width, height = map(int, np.max(list(positions.values()), axis=0) + size)
    stats.update(width=width, height=height, tiles=len(tiles))
    log("Registration: " + str({k: v for k, v in stats.items()
                                if not isinstance(v, (list, dict))}))
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        work = Path(tmp)
        stream = bands(tiles, size, positions, width, height, log, gain=gain)
        name_out = "panorama.jxl" if jxl else "panorama.tif"
        if jxl:
            from xystitch.jxl import write
            log("Writing full-resolution lossless JPEG XL")
            regions = ((0, i*TILE, band) for i, band in enumerate(stream))
            write(work / name_out, width, height, regions, work / "overview.jpg")
            stats.update(format="JPEG XL", pixels_per_mm=scale)
        else:
            pyramid(stream, (width, height), scale, work, log)
        stats["positions"] = {tiles[k][0].name: p.tolist()
                              for k, p in positions.items()}
        (work / "registration.json").write_text(json.dumps(stats, indent=2))
        for name in ("overview.jpg", "registration.json", name_out):
            (work / name).replace(out / name)
    return str(out / name_out)
