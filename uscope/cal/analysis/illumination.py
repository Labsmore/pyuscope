"""Dark frame, flat-field gain, usable-area, and correction tables."""

import json
import os
import tempfile
import warnings

import cv2
import numpy as np
from PIL import Image

from uscope.cal.analysis.linearity import CameraResponse

# Larger stacks go through a scratch file instead of RAM
STACK_RAM_BYTES = 1 << 30
STACK_BAND_ROWS = 256
# More bad pixels than this: bad dark frame, not bad pixels
MASK_MAX_FRAC = 0.01
# Hot pixels must also stand out by this fraction of full scale
# ISP cameras output a nearly constant dark: its std means nothing
HOT_MIN_FRAC = 0.01


def load_frame(fn):
    """8 or 16 bit gray / RGB numpy array (PIL can't read 16 bit RGB)."""
    arr = cv2.imread(fn, cv2.IMREAD_UNCHANGED)
    if arr is None:
        raise ValueError("Failed to read %s" % (fn, ))
    if arr.ndim == 3:
        arr = cv2.cvtColor(arr[:, :, 0:3], cv2.COLOR_BGR2RGB)
    return arr


def _as_frame(im):
    if isinstance(im, str):
        return load_frame(im)
    return np.asarray(im)


def frame_full_scale(arr):
    """Samples are left aligned: 16 bit data spans the range at any sensor depth"""
    if arr.dtype == np.uint16:
        return 65535.0
    return 255.0


def stack_median(images, band_rows=STACK_BAND_ROWS):
    """Median-stack PIL images, arrays or file names. Returns float32.

    Frames are held at their native depth and the median is taken a band of
    rows at a time.
    """
    images = list(images)
    if not images:
        raise ValueError("No images to stack")
    first = _as_frame(images[0])
    if len(images) == 2:
        # The median of two samples is their midpoint. Avoid partitioning
        # every pixel of each full-sensor pair in a quick response sweep.
        second = _as_frame(images[1])
        if first.shape != second.shape:
            raise ValueError("Frame sizes differ")
        return np.add(first, second, dtype=np.float32) * .5
    shape = (len(images), ) + first.shape
    scratch = None
    if len(images) * first.nbytes > STACK_RAM_BYTES:
        scratch = tempfile.TemporaryFile()
        stack = np.memmap(scratch, dtype=first.dtype, mode="w+", shape=shape)
    else:
        stack = np.empty(shape, dtype=first.dtype)
    try:
        stack[0] = first
        for i, im in enumerate(images[1:], 1):
            stack[i] = _as_frame(im)
        out = np.empty(shape[1:], dtype=np.float32)
        for y in range(0, shape[1], band_rows):
            out[y:y + band_rows] = np.median(stack[:, y:y + band_rows], axis=0)
        return out
    finally:
        del stack
        if scratch is not None:
            scratch.close()


def dark_stats(dark, k_sigma=6.0, stuck_lo=0.0, stuck_hi=None, full_scale=None):
    """Return (mean, std, mask) for a dark frame.

    mask is True for hot / stuck / unusable pixels.
    full_scale: largest sample value (see frame_full_scale), else guessed
    """
    dark = np.asarray(dark, dtype=np.float32)
    if dark.ndim == 3:
        lum = dark.mean(axis=2)
    else:
        lum = dark
    mean = float(np.mean(lum))
    std = float(np.std(lum))
    if full_scale is None:
        full_scale = 65535.0 if lum.max() > 255 else 255.0
    if stuck_hi is None:
        stuck_hi = full_scale
    hot = lum > (mean + max(k_sigma * max(std, 1e-6),
                            HOT_MIN_FRAC * full_scale))
    stuck = lum >= stuck_hi
    # ISP cameras clamp darks to 0. Stuck low only makes sense if rare
    low = lum <= stuck_lo
    if low.mean() <= MASK_MAX_FRAC:
        stuck = stuck | low
    mask = hot | stuck
    return mean, std, mask


def _reference(flat, reference, percentile):
    def stat(a, **kwargs):
        if reference == "max":
            return np.max(a, **kwargs)
        return np.percentile(a, percentile, **kwargs)

    if flat.ndim == 3:
        return stat(flat, axis=(0, 1), keepdims=True)
    # Maybe a bayer mosaic: each color site normalizes to itself so color is
    # unchanged. Harmless if monochrome
    ref = np.empty_like(flat)
    for y in (0, 1):
        for x in (0, 1):
            ref[y::2, x::2] = stat(flat[y::2, x::2])
    return ref


def gain_map(flat, dark=None, reference="percentile", percentile=90.0):
    """Normalized gain (ref / (flat - dark)). 1.0 at the reference level.

    flat/dark are float arrays, 2D or HxWxC.
    Pixels at or below dark become 0 (masked later).
    """
    flat = np.asarray(flat, dtype=np.float32)
    if dark is not None:
        flat = flat - np.asarray(dark, dtype=np.float32)
    flat = np.maximum(flat, 0.0)
    ref = np.maximum(_reference(flat, reference, percentile), 1e-6)
    gain = ref / np.maximum(flat, 1e-6)
    # Don't boost dead pixels into infinity
    gain = np.where(flat <= 1e-6, 0.0, gain)
    return gain.astype(np.float32)


def usable_rect(gain, threshold=0.5, margin=8, even=True):
    """Largest inscribed axis-aligned rectangle above `threshold` of center.

    gain is a 2D (or HxWxC, averaged) relative-illumination map, typically
    1/gain_map so bright=good. If given a gain_map (bright center ~1, edges
    larger), invert first by passing relative=1/gain.

    Returns dict {top, bottom, left, right} crop pixels, or None.
    """
    g = np.asarray(gain, dtype=np.float64)
    if g.ndim == 3:
        g = g.mean(axis=2)
    # Treat values as relative illumination if median near 1 and min < 1
    # Caller should pass relative illumination (flat / ref), not gain.
    h, w = g.shape
    cy, cx = h // 2, w // 2
    center = g[max(0, cy - 8):cy + 8, max(0, cx - 8):cx + 8].mean()
    if center <= 0:
        return None
    rel = g / center
    good = rel >= threshold
    # Morphological cleanup
    kernel = np.ones((7, 7), np.uint8)
    good_u8 = good.astype(np.uint8) * 255
    good_u8 = cv2.morphologyEx(good_u8, cv2.MORPH_OPEN, kernel)
    good_u8 = cv2.morphologyEx(good_u8, cv2.MORPH_CLOSE, kernel)
    good = good_u8 > 0
    if not good.any():
        return None
    # Largest inscribed axis-aligned rectangle via histogram method
    rect = _largest_rect(good)
    if rect is None:
        return None
    top, left, bottom, right = rect
    top = min(h - 1, top + margin)
    left = min(w - 1, left + margin)
    bottom = max(top + 1, bottom - margin)
    right = max(left + 1, right - margin)
    if even:
        top -= top % 2
        left -= left % 2
        if (bottom - top) % 2:
            bottom -= 1
        if (right - left) % 2:
            right -= 1
    crop = {
        "top": int(top),
        "bottom": int(h - bottom),
        "left": int(left),
        "right": int(w - right),
    }
    if crop["top"] + crop["bottom"] >= h or crop["left"] + crop["right"] >= w:
        return None
    return crop


def _largest_rect(good):
    """good is a 2D bool array. Return (top, left, bottom, right) exclusive-bottom/right."""
    h, w = good.shape
    height = np.zeros(w, dtype=int)
    best = 0
    best_rect = None
    for y in range(h):
        height = np.where(good[y], height + 1, 0)
        stack = [-1]
        for x in range(w + 1):
            hx = height[x] if x < w else 0
            while stack[-1] != -1 and height[stack[-1]] > hx:
                hgt = height[stack.pop()]
                left = stack[-1] + 1
                area = hgt * (x - left)
                if area > best:
                    best = area
                    top = y - hgt + 1
                    best_rect = (top, left, y + 1, x)
            stack.append(x)
    return best_rect


class IlluminationTables:
    """
    Dark + gain + mask used at correction time. Shared / read-only.

    response: CameraResponse the gain was measured with, if any. The gain is
    then in linear exposure and only means something together with this
    response, so tables carry their own copy. dark stays in sample values
    """

    _cache = {}
    _cache_lock = None

    def __init__(self,
                 gain,
                 dark=None,
                 mask=None,
                 source=None,
                 meta=None,
                 response=None):
        self.gain = np.asarray(gain, dtype=np.float32)
        self.dark = None if dark is None else np.asarray(dark, dtype=np.float32)
        self.mask = None if mask is None else np.asarray(mask, dtype=bool)
        self.source = source
        # Measurement conditions, see dataset.table_meta()
        self.meta = dict(meta or {})
        self.size = (self.gain.shape[1], self.gain.shape[0])
        self.response = response
        self._dark_linear = None
        self._without_dark = None

    @classmethod
    def _lock(cls):
        if cls._cache_lock is None:
            import threading
            cls._cache_lock = threading.Lock()
        return cls._cache_lock

    @classmethod
    def get(cls, path):
        key = (os.path.realpath(path), os.path.getmtime(path))
        with cls._lock():
            ret = cls._cache.get(key)
            if ret is None:
                ret = cls.load(path)
                cls._cache[key] = ret
            return ret

    @classmethod
    def invalidate(cls):
        with cls._lock():
            cls._cache.clear()

    @classmethod
    def load(cls, path):
        ext = os.path.splitext(path)[1].lower()
        if ext == ".npz":
            with np.load(path) as data:
                meta = json.loads(str(data["meta"])) if "meta" in data else None
                return cls(gain=data["gain"],
                           dark=data["dark"] if "dark" in data else None,
                           mask=data["mask"] if "mask" in data else None,
                           source=path,
                           meta=meta,
                           response=CameraResponse.from_arrays(
                               data, prefix="response_"))
        # Legacy RGB TIFF treated as a flat (no dark)
        im = Image.open(path)
        im.load()
        arr = np.array(im, dtype=np.float32)
        # Not the max: one hot pixel would dim the whole image
        gain = gain_map(arr, reference="percentile", percentile=99.9)
        return cls(gain=gain, source=path, meta={"full_scale": 255.0})

    def save(self, path):
        parent = os.path.dirname(path)
        if parent and not os.path.exists(parent):
            os.makedirs(parent)
        kw = {"gain": self.gain}
        if self.dark is not None:
            kw["dark"] = self.dark.astype(np.float32)
        if self.mask is not None:
            kw["mask"] = self.mask
        if self.meta:
            kw["meta"] = np.array(json.dumps(self.meta))
        if self.response is not None:
            kw.update(self.response.arrays(prefix="response_"))
        # Image processing workers may be loading the previous version
        tmp = path + ".tmp.npz"
        np.savez_compressed(tmp, **kw)
        os.replace(tmp, path)

    def full_scale(self):
        """Largest sample value of the frames dark was measured from"""
        ret = self.meta.get("full_scale")
        if ret:
            return float(ret)
        if self.dark is not None and self.dark.max() > 255:
            return 65535.0
        return 255.0

    def apply(self, image):
        """Return corrected array, same shape/dtype family as input (uint8/16)."""
        arr = np.asarray(image)
        orig_dtype = arr.dtype
        # Fuse gain, round and saturate on the common 8-bit RGB path.
        # OpenCV rounds via int32, so fall back for extreme gain maps.
        if (orig_dtype == np.uint8 and arr.ndim == 3 and arr.shape[2] == 3
                and self.response is None and self.dark is None
                and self.mask is None and self.gain.shape == arr.shape
                and arr.size and self.gain.max() < 2**23):
            return cv2.multiply(arr, self.gain, dtype=cv2.CV_8U)
        if self.response is not None:
            work = self._apply_linear(arr)
        else:
            work = arr.astype(np.float32)
            if self.dark is not None:
                dark = self._match_shape(self.dark, work)
                work = work - dark
            gain = self._match_shape(self.gain, work)
            work = work * gain
            if self.mask is not None:
                work = self._inpaint(work, self.mask)
        if np.issubdtype(orig_dtype, np.integer):
            work = np.clip(np.rint(work), 0, np.iinfo(orig_dtype).max)
            return work.astype(orig_dtype)
        return work

    def _apply_linear(self, arr):
        """
        Correct in linear exposure, then back to the camera's tone
        A saturated pixel's real exposure is unknown: it stays at the ceiling
        """
        response = self.response
        work = response.linearize(arr)
        if self.dark is not None:
            if self._dark_linear is None or self._dark_linear.shape != work.shape:
                dark = self._match_shape(self.dark, work)
                self._dark_linear = response.linearize(
                    np.broadcast_to(dark, work.shape))
            work = np.maximum(work - self._dark_linear, 0.0)
        gain = self._match_shape(self.gain, work)
        work = work * gain
        # encode() stops at the ceiling
        work[response.saturated(arr) & (gain > 0)] = np.inf
        if self.mask is not None:
            work = self._inpaint(work, self.mask)
        return response.encode(work)

    def without_dark(self):
        """
        Same flat field without the dark frame (dark frame calibration off)
        Hot / stuck pixels come from the dark frame: only dead pixels (no
        gain) stay masked. Cached: correction matches tables by identity
        """
        if self.dark is None:
            return self
        if self._without_dark is None:
            dead = self.gain <= 0
            if dead.ndim == 3:
                dead = dead.any(axis=2)
            meta = {
                k: v
                for k, v in self.meta.items() if k != "dark_exposure"
            }
            self._without_dark = IlluminationTables(
                gain=self.gain,
                mask=dead if dead.any() else None,
                source=self.source,
                meta=meta,
                response=self.response)
        return self._without_dark

    def cropped(self, crop):
        """
        Tables for an image cropped by crop {"top", "bottom", "left", "right"}
        (pixels) from the size these tables were measured at
        """
        def sub(table):
            if table is None:
                return None
            h, w = table.shape[:2]
            return table[crop["top"]:h - crop["bottom"],
                         crop["left"]:w - crop["right"], ...]

        return IlluminationTables(gain=sub(self.gain),
                                  dark=sub(self.dark),
                                  mask=sub(self.mask),
                                  source=self.source,
                                  meta=self.meta,
                                  response=self.response)

    def resized(self, size):
        """
        Tables for an image of size (w, h) showing the same field of view
        Ex: tables at sensor resolution on an image that was already scaled
        """
        def resize(table, interp):
            if table is None:
                return None
            return cv2.resize(table, size, interpolation=interp)

        interp = cv2.INTER_AREA if size[0] < self.size[0] else cv2.INTER_LINEAR
        mask = None
        if self.mask is not None:
            mask = resize(self.mask.astype(np.uint8), cv2.INTER_NEAREST) > 0
        return IlluminationTables(gain=resize(self.gain, interp),
                                  dark=resize(self.dark, interp),
                                  mask=mask,
                                  source=self.source,
                                  meta=self.meta,
                                  response=self.response)

    def for_image(self, shape, full_scale):
        """
        Tables usable on an array of shape with samples up to full_scale
        Dark is in the units of the frames it was measured from
        Returns None if they can't be (RGB tables on a bayer mosaic)
        """
        gain, dark, response = self.gain, self.dark, self.response
        if gain.ndim == 3 and len(shape) == 2:
            return None
        if response is not None:
            if response.channels > 1 and len(shape) == 2:
                return None
            if response.full_scale != full_scale:
                response = response.scaled(full_scale)
        # Mosaic tables on a demosaiced image: gain is smooth and each color
        # site is normalized to itself
        if gain.ndim == 2 and len(shape) == 3:
            gain = cv2.blur(gain, (2, 2))
            if dark is not None:
                dark = cv2.blur(dark, (2, 2))
        own = self.full_scale()
        if dark is not None and own != full_scale:
            dark = dark * (full_scale / own)
        if (gain is self.gain and dark is self.dark
                and response is self.response):
            return self
        return IlluminationTables(gain=gain,
                                  dark=dark,
                                  mask=self.mask,
                                  source=self.source,
                                  meta=dict(self.meta, full_scale=full_scale),
                                  response=response)

    @staticmethod
    def _match_shape(table, work):
        table = np.asarray(table)
        if table.shape == work.shape:
            return table
        if table.shape[:2] != work.shape[:2]:
            raise ValueError(
                "Illumination table size %s does not match image %s" %
                (table.shape, work.shape))
        if table.ndim == 2 and work.ndim == 3:
            return table[..., None]
        if table.ndim == 3 and work.ndim == 2:
            return table.mean(axis=2)
        return table

    @staticmethod
    def _inpaint(work, mask):
        mask = np.asarray(mask, dtype=bool)
        if mask.ndim == 3:
            mask = mask.any(axis=2)
        if not mask.any() or mask.mean() > MASK_MAX_FRAC:
            return work
        h, w = mask.shape
        # Same color neighbors on a bayer mosaic
        step = 2 if work.ndim == 2 else 1
        ys, xs = np.nonzero(mask)
        neighbors = []
        for dy in (-step, 0, step):
            for dx in (-step, 0, step):
                if dx == 0 and dy == 0:
                    continue
                ny = np.clip(ys + dy, 0, h - 1)
                nx = np.clip(xs + dx, 0, w - 1)
                vals = np.array(work[ny, nx], dtype=np.float32)
                vals[mask[ny, nx]] = np.nan
                neighbors.append(vals)
        with warnings.catch_warnings():
            # Pixels without a good neighbor keep their value
            warnings.simplefilter("ignore", RuntimeWarning)
            fill = np.nanmedian(np.stack(neighbors), axis=0)
        out = np.array(work, copy=True)
        out[ys, xs] = np.where(np.isnan(fill), out[ys, xs], fill)
        return out
