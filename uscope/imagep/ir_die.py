"""IR die imaging with two orthogonal pairs of opposing LEDs.

The input to fuse() is two registered monochrome means (0..255). Keep the
means alongside the contrast view. Large, bright regions can be opaque
marks, glare or actual die structure, so this never reconstructs pixels.
"""
import json
from pathlib import Path

import cv2
import numpy as np


def led_pairs(first=1):
    """Two orthogonal axes, one-based positions on the 24-channel ILR."""
    return [[1 + (first - 1 + k) % 24 for k in axis]
            for axis in ((0, 12), (6, 18))]


def ir_plane(rgb):
    """2x2 bin of red and blue, which are strongest on the unfiltered M2."""
    h, w = rgb.shape[:2]
    if h < 2 or w < 2 or rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("IR die capture needs an RGB frame")
    rb = cv2.addWeighted(rgb[:, :, 0], .5, rgb[:, :, 2], .5, 0,
                         dtype=cv2.CV_32F)
    return cv2.resize(rb[:h // 2 * 2, :w // 2 * 2], (w // 2, h // 2),
                      interpolation=cv2.INTER_AREA)


def _smooth(a, sigma):
    if sigma <= 5:
        return cv2.GaussianBlur(a, (0, 0), sigma)
    # Calculate the broad background on a smaller grid.
    h, w = a.shape
    small = cv2.resize(a, (max(1, w // 4), max(1, h // 4)),
                       interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), sigma / 4)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


def _log_plane(frame):
    # Bound isolated camera defects without median filtering normal edges.
    local = cv2.medianBlur(frame, 3)
    limit = 14 + local * .28
    clean = np.clip(frame, local - limit, local + limit)
    return cv2.log(np.maximum(_smooth(clean, 1.05), 3.))


def _band(signal, weight=None):
    # Exclude broad glare from both background estimates. Masking only
    # after subtraction leaves a dark rim outside a bright surface mark.
    def background(sigma):
        if weight is None:
            return _smooth(signal, sigma)
        support = _smooth(weight, sigma)
        return np.divide(_smooth(signal * weight, sigma), support,
                         out=signal.copy(), where=support > .05)

    # Keep a short isotropic component for corners, favor long straight traces.
    x = cv2.GaussianBlur(signal, (0, 0), .7, sigmaY=3.3)
    y = cv2.GaussianBlur(signal, (0, 0), 3.3, sigmaY=.7)
    return (.26 * signal + .37 * (x + y)
            - .30 * background(6) - .70 * background(24))


def _mask(reference, baseline=None):
    # Compare to a local median at a scale above most bright points.
    # The absolute term still flags the centers of broad clipped strokes.
    h, w = reference.shape
    small = cv2.resize(reference, (max(1, w // 8), max(1, h // 8)),
                       interpolation=cv2.INTER_AREA)
    field = cv2.medianBlur(np.uint8(np.clip(small, 0, 255)), 35)
    field = cv2.resize(field.astype(np.float32), (w, h))
    broad = _smooth(reference, 4)
    hot = np.maximum((broad / np.maximum(field, 15) - 1.85) / .95,
                     (broad - 211) / 34)
    if baseline is not None:
        # Broad marks can occupy the entire local median window. Use one
        # brightness reference across a scan to avoid tile-to-tile steps.
        hot = np.maximum(hot, (broad / max(15, baseline) - 2.) / .8)
    hot = np.clip(hot, 0, 1)
    # Require a broad core before flagging the defocused halo.
    hot = cv2.erode(hot, np.ones((9, 9), np.uint8))
    hot = cv2.dilate(hot, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (29, 29)))
    return _smooth(hot, 5)


def _display(signal, mask):
    weight = (1 - mask)**2 if mask is not None and mask.max() > 0 else None
    contrast = np.tanh(_band(signal, weight) * 6.)
    if weight is not None:
        contrast *= 1 - mask
    return np.rint(127.5 + 124 * contrast).astype(np.uint8)


def save_texture(directory, detail):
    """Match xystitch's 8x8 RMS overview for standalone die snapshots."""
    from PIL import Image

    h, w = detail.shape
    a = detail.astype(np.float32) - 128
    if h % 8 or w % 8:
        a = np.pad(a, ((0, -h % 8), (0, -w % 8)), mode="edge")
    power = cv2.resize(a * a, (a.shape[1] // 8, a.shape[0] // 8),
                       interpolation=cv2.INTER_AREA)
    image = Image.fromarray(np.minimum(255, np.sqrt(power) * 2.25).astype(np.uint8))
    image.save(Path(directory) / "texture.jpg", quality=94)
    image.thumbnail((960, 760))
    image.save(Path(directory) / "texture-small.jpg", quality=96)


def axis_detail(plane, *, baseline=None):
    """Render one illumination axis without importing texture from the other.

    Pass a brightness baseline to attenuate broad glare on this axis alone.
    The default shows the full response for evaluating lighting angles.
    """
    if plane.ndim != 2:
        raise ValueError("Expected a single grayscale illumination plane")
    a = plane.astype(np.float32, copy=False)
    mask = _mask(a, baseline) if baseline is not None else None
    return _display(_log_plane(a), mask)


def fuse(first, second, *, include_sum=False, strong_mask=False, baseline=None):
    """Differential contrast, glare warning mask and unfiltered mean, uint8.

    For ~1 µm binned sampling. Log subtraction suppresses surface features
    common to both axes, while preserving opposite-polarity circuit detail.
    Gray in the masked image is inconclusive. The optional common-mode view
    retains nondirectional features suppressed by the difference.
    """
    if first.shape != second.shape or first.ndim != 2:
        raise ValueError("Expected two equal-sized grayscale images")
    a = first.astype(np.float32, copy=False)
    b = second.astype(np.float32, copy=False)
    reference = (a + b) * .5
    if strong_mask and baseline is None:
        baseline = float(np.median(reference))
    mask = _mask(reference, baseline if strong_mask else None)
    x, y = _log_plane(a), _log_plane(b)

    result = (_display(y - x, mask), np.rint(mask * 255).astype(np.uint8),
              np.rint(reference).clip(0, 255).astype(np.uint8))
    if include_sum:
        result += (_display(x + y, mask), )
    return result


def _read_plane(path):
    data = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if data is None or data.ndim != 2 or data.dtype != np.uint16:
        raise ValueError(f"Expected a 16-bit grayscale IR pair mean in {path}")
    return data.astype(np.float32) / 257


def _scan_baseline(samples):
    # A dark core can dominate the median while the brighter perimeter
    # contains real circuitry. Limit the influence of large engraved marks.
    median, upper = np.percentile(np.concatenate(samples), [50, 75])
    return float(min(upper, 2 * median))


def process_scan(directory, scan, log=print):
    """Process a grid of Die snapshot folders in stitch order.

    uscan.json describes the binned, output-oriented grid. Each files key
    names a final TIFF, with its two pair means in ir_pairs/<tile stem>/.
    The auxiliary views must never compete with detail for tile discovery.
    """
    root = Path(directory)
    flip = scan["ir_die"].get("flip_x", False)
    if not isinstance(flip, bool):
        raise ValueError("ir_die.flip_x must be a boolean")
    files = scan["files"]
    if not files or scan.get("status") != "complete":
        raise ValueError("IR processing requires a complete scan")
    captured = scan.get("image-capture", {}).get("captured", len(files))
    grid = scan.get("points-xy3p") or scan.get("points-xy2p", {})
    if any(n != len(files) for n in (captured,
                                     grid.get("points_generated", captured),
                                     grid.get("points_to_generate", captured))):
        raise ValueError("IR tile count does not match the completed scan")
    detail = root / "ir_detail"
    outputs = [detail] + [root / "ir_views" / view
                          for view in ("mask", "reference", "common")]
    strong = scan["ir_die"].get("strong_mask", False)
    if not isinstance(strong, bool):
        raise ValueError("ir_die.strong_mask must be a boolean")
    samples = []
    recipe = scan["ir_die"]
    pairs = led_pairs(recipe["die_axis"]) if "die_axis" in recipe else None
    for name, entry in files.items():
        col, row = entry["col"], entry["row"]
        if min(col, row) < 0 or name != f"c{col:03d}_r{row:03d}.tif":
            raise ValueError(f"Invalid IR tile name or coordinates: {name}")
        src = root / "ir_pairs" / Path(name).stem
        meta = json.loads((src / "capture.json").read_text())
        if "position" in meta and meta["position"] != entry.get("position"):
            raise ValueError(f"IR position does not match scan in {src}")
        if pairs is None:
            pairs = meta["pairs"]
        if meta["pairs"] != pairs or pairs not in [led_pairs(i) for i in range(1, 7)]:
            raise ValueError(f"Inconsistent IR axes in {src}")
        for setting, key in (("brightness", "pwm"), ("die_frames", "frames")):
            if setting in recipe and recipe[setting] != meta.get(key):
                raise ValueError(f"Inconsistent IR {setting} in {src}")
        for i in (1, 2):
            path = src / f"pair_{i}.png"
            if not path.is_file():
                raise FileNotFoundError(path)
        if strong:
            a, b = [_read_plane(src / f"pair_{i}.png")[::32, ::32].copy()
                    for i in (1, 2)]
            samples.append(((a + b) * .5).ravel())
    baseline = _scan_baseline(samples) if strong else None
    for folder in outputs:
        folder.mkdir(parents=True, exist_ok=True)
        stale = {p.name for p in folder.glob("c*_r*.*")} - files.keys()
        if stale:
            raise ValueError(f"Unexpected tiles in {folder}: {sorted(stale)}")
    report = root / "ir_views" / "processing.json"
    report.unlink(missing_ok=True)
    stats = {}
    shape = None
    for index, name in enumerate(sorted(files), 1):
        src = root / "ir_pairs" / Path(name).stem
        a, b = [_read_plane(src / f"pair_{i}.png") for i in (1, 2)]
        if shape is None:
            shape = a.shape
        if a.shape != shape or b.shape != shape:
            raise ValueError(f"Inconsistent IR tile dimensions in {src}")
        log(f"IR die {index}/{len(files)}: {name}")
        views = fuse(a, b, include_sum=True, strong_mask=strong, baseline=baseline)
        mask = views[1]
        stats[name] = dict(masked_fraction=float(np.mean(mask >= 128)),
                           mean_attenuation=float(np.mean(mask) / 255),
                           pair_means=[float(np.mean(im)) for im in (a, b)])
        for folder, image in zip(outputs, views):
            if flip:
                image = cv2.flip(image, 1)
            tmp = folder / ("." + name)
            if not cv2.imwrite(str(tmp), image):
                raise OSError(f"Could not write {tmp}")
            tmp.replace(folder / name)
    tmp = report.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(baseline=baseline, tiles=stats), indent=2))
    tmp.replace(report)
    return str(detail)
