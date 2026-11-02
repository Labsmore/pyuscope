"""
Sensor crop

Stored as fractions of the raw image (top / bottom / left / right in [0, 1))
so the same crop works at every camera resolution
Converted to pixels (gstreamer videocrop) at the current resolution
"""

import math

from uscope.imager import pixel_format

SIDES = ("top", "bottom", "left", "right")
# Enough that converting back at the authored resolution gives the same pixels
FRACTION_DIGITS = 6
# gstreamer videoflip method: output side an input side lands on
# (order of SIDES: top, bottom, left, right)
FLIP_SIDES = {
    "none": ("top", "bottom", "left", "right"),
    "clockwise": ("right", "left", "top", "bottom"),
    "rotate-180": ("bottom", "top", "right", "left"),
    "counterclockwise": ("left", "right", "bottom", "top"),
    "horizontal-flip": ("top", "bottom", "right", "left"),
    "vertical-flip": ("bottom", "top", "left", "right"),
    "upper-left-diagonal": ("left", "right", "top", "bottom"),
    "upper-right-diagonal": ("right", "left", "bottom", "top"),
}


def validate_fractions(fractions):
    """
    Returns a dict with all 4 sides as floats (missing sides => 0.0)
    Raises ValueError
    """
    if not isinstance(fractions, dict):
        raise ValueError("crop fractions must be a dict")
    for k in fractions.keys():
        if k not in SIDES:
            raise ValueError("Unexpected crop key: %s" % (k, ))
    ret = {}
    for k in SIDES:
        v = float(fractions.get(k, 0.0))
        if not 0.0 <= v < 1.0:
            raise ValueError("crop %s must be in [0, 1), got %s" % (k, v))
        ret[k] = v
    if ret["top"] + ret["bottom"] >= 1.0:
        raise ValueError("crop top + bottom must be < 1")
    if ret["left"] + ret["right"] >= 1.0:
        raise ValueError("crop left + right must be < 1")
    return ret


def _round(v, even):
    if even:
        return 2 * int(math.floor(v / 2.0 + 0.5))
    return int(math.floor(v + 0.5))


def fractions_to_pixels(fractions, wh, even=False):
    """
    fractions: see validate_fractions()
    wh: (width, height) of the raw image
    even: round each side to an even pixel count (keeps bayer phase)
    Returns {"top", "bottom", "left", "right"} in pixels
    """
    fractions = validate_fractions(fractions)
    w, h = wh
    ret = {}
    for k in SIDES:
        n = w if k in ("left", "right") else h
        ret[k] = _round(fractions[k] * n, even)
    if ret["left"] + ret["right"] >= w or ret["top"] + ret["bottom"] >= h:
        raise ValueError("crop %s leaves no image at %ux%u" % (ret, w, h))
    return ret


def pixels_to_fractions(pixels, wh, digits=FRACTION_DIGITS):
    """
    pixels: {"top", "bottom", "left", "right"} (missing sides => 0)
    wh: (width, height) the pixel values were measured at
    Rounded to digits significant digits
    """
    w, h = wh
    ret = {}
    for k in pixels.keys():
        if k not in SIDES:
            raise ValueError("Unexpected crop key: %s" % (k, ))
    for k in SIDES:
        p = int(pixels.get(k, 0))
        if p < 0:
            raise ValueError("Crop can't be negative")
        n = w if k in ("left", "right") else h
        ret[k] = float("%.*g" % (digits, p / n))
    return validate_fractions(ret)


def is_zero(crop):
    return crop is None or not any(crop.get(k) for k in SIDES)


def _flip_sides(method):
    if method is None:
        method = "none"
    if isinstance(method, int):
        method = pixel_format.VIDEOFLIP_METHODS.get(method)
    method = {
        "hflip": "horizontal-flip",
        "vflip": "vertical-flip"
    }.get(method, method)
    if method not in FLIP_SIDES:
        raise ValueError("Unsupported videoflip method %s" % (method, ))
    return dict(zip(SIDES, FLIP_SIDES[method]))


def transform_tblr(crop, method, inverse=False):
    """
    Crop as seen after videoflip method
    The pipeline runs videocrop before videoflip: crop_tblr() is in sensor
    coordinates while captured frames (and tables made from them) are flipped
    crop: {"top", "bottom", "left", "right"} of the image before the flip
    method: gstreamer videoflip method (int or nick) or None
    inverse: crop is of the flipped image, return it before the flip
    """
    sides = _flip_sides(method)
    if inverse:
        return {side: crop[out] for side, out in sides.items()}
    return {out: crop[side] for side, out in sides.items()}


def transform_wh(wh, method):
    """(width, height) after videoflip method"""
    if _flip_sides(method)["top"] in ("left", "right"):
        return wh[1], wh[0]
    return wh[0], wh[1]
