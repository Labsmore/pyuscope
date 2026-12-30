"""Per-microscope bounds for flat-field image centers (stage XY in mm)."""
import math

from uscope.cal.store import CalEntry

KEY = "cal.flat_target"
CORNERS = {"lower_left": "Lower left", "upper_right": "Upper right"}


def positions(store):
    entry = store.get(KEY, {}) if store is not None else None
    if entry is None or not isinstance(entry.value, dict):
        return {}
    return {
        key: dict(pos)
        for key, pos in entry.value.items()
        if key in CORNERS and isinstance(pos, dict)
    }


def _xy(pos):
    if not pos or any(pos.get(a) is None for a in "xy"):
        raise ValueError("Both X and Y are required")
    point = {a: float(pos[a]) for a in "xy"}
    if not all(math.isfinite(v) for v in point.values()):
        raise ValueError("Invalid XY position")
    return point


def focus_z(store, objective):
    value = store.get_value(KEY, {}) if store else None
    focus = value.get("focus") if isinstance(value, dict) else None
    if isinstance(focus, dict) and objective and focus.get("objective") == objective:
        return focus.get("z")


def _save(store, points, objective, z):
    if z is not None:
        if not objective or not math.isfinite(float(z)):
            raise ValueError("Select the objective and check the stage Z")
        points["focus"] = dict(objective=objective, z=float(z))
    store.set(CalEntry(key=KEY, value=points, source="manual"))


def set_focus(store, objective, z):
    _save(store, positions(store), objective, z)


def set_corner(store, key, pos, objective=None):
    if key not in CORNERS:
        raise ValueError("Unknown flat-field corner")
    points = positions(store)
    if pos is None:
        points.pop(key, None)
    else:
        points[key] = _xy(pos)
    # A new rectangle invalidates any height from a previous setup.
    _save(store, points, objective, pos.get("z") if pos and objective else None)


def bounds(store, motion=None):
    points = positions(store)
    if not all(key in points for key in CORNERS):
        raise ValueError("Set both flat-field corners first")
    lo = _xy(points["lower_left"])
    hi = _xy(points["upper_right"])
    if any(hi[a] <= lo[a] for a in "xy"):
        raise ValueError("Upper right needs larger X and Y than lower left")
    if motion is not None:
        for x in (lo["x"], hi["x"]):
            for y in (lo["y"], hi["y"]):
                motion.check_valid_position({"x": x, "y": y})
    return lo, hi


def center(store, motion=None):
    lo, hi = bounds(store, motion)
    return {a: (lo[a] + hi[a]) / 2 for a in "xy"}
