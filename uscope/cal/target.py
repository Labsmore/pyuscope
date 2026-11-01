"""
Calibration targets (slides) and the stage positions of their features

Positions are per unit (where the slide sits on this stage) and kept in the
calibration store under KEY:
  {
    "target": "MR400" or None,
    "positions": {target: {point: {"x": mm, "y": mm, "z": mm}}},
  }
Positions of every target are kept so switching targets doesn't lose them
"""

from uscope.cal.store import CalEntry
from uscope.util import utcnow

KEY = "cal.target"
AXES = ("x", "y", "z")
# Anchor spacing versus the layout, as a fraction: catches a wrong point
SPACING_TOL = 0.02


class Target:
    def __init__(self,
                 name,
                 title,
                 points,
                 description="",
                 layout=None,
                 anchors=(),
                 diameters=None):
        self.name = name
        self.title = title
        # [(point name, label)]
        self.points = tuple(points)
        self.description = description
        # Features on one line: point => distance along it (mm) from
        # anchors[0], positive towards anchors[1]
        self.layout = dict(layout or {})
        # Two points the user sets that the others are extrapolated from
        self.anchors = tuple(anchors)
        # Fiducial dots: point => nominal diameter (mm)
        self.diameters = dict(diameters or {})

    def label(self, point):
        return dict(self.points)[point]


MR400 = Target(
    "MR400",
    "MR400",
    (
        ("div_0p1mm", "DIV (0.1 mm)"),
        ("div_0p01mm", "DIV (0.01 mm)"),
        ("fiducial_0p15mm", "Fiducial (0.15 mm)"),
        ("fiducial_0p07mm", "Fiducial (0.07 mm)"),
    ),
    description="Standard stage micrometer calibration slide",
    # Measured on one slide (line fit of all four centers), not a datasheet
    layout={
        "div_0p1mm": -32.546,
        "div_0p01mm": -14.462,
        "fiducial_0p15mm": 0.0,
        "fiducial_0p07mm": 16.010,
    },
    anchors=("fiducial_0p15mm", "fiducial_0p07mm"),
    diameters={
        "fiducial_0p15mm": 0.15,
        "fiducial_0p07mm": 0.07,
    },
)

TARGETS = {t.name: t for t in (MR400, )}
DEFAULT = MR400.name


def get_target(name):
    """Target or None (no target)"""
    return TARGETS.get(name)


def _value(store):
    entry = store.get(KEY, {})
    if entry is None or not isinstance(entry.value, dict):
        return {"target": DEFAULT, "positions": {}}
    value = dict(entry.value)
    value.setdefault("target", DEFAULT)
    value["positions"] = dict(value.get("positions") or {})
    return value


def selected(store):
    """Selected target name, None => no target"""
    return _value(store)["target"]


def positions(store, target=None):
    """{point: {"x", "y", "z"}} of target (default: selected)"""
    value = _value(store)
    if target is None:
        target = value["target"]
    if target is None:
        return {}
    return {
        point: dict(pos)
        for point, pos in (value["positions"].get(target) or {}).items()
    }


def _save(store, value):
    entry = store.find_exact(KEY, {})
    if entry is None:
        entry = CalEntry(key=KEY, value=value, source="manual")
    else:
        entry = CalEntry.from_j(entry.to_j())
        entry.value = value
        entry.source = "manual"
        entry.enabled = True
        entry.measured_at = utcnow().isoformat()
    store.set(entry)


def set_selected(store, target):
    if target is not None and target not in TARGETS:
        raise ValueError("Unknown calibration target %s" % target)
    value = _value(store)
    if value["target"] == target:
        return
    value["target"] = target
    _save(store, value)


def set_position(store, target, point, pos):
    """
    pos: {axis: mm}, only the given axes change. A None value clears the axis
    """
    set_positions(store, target, {point: pos})


def set_positions(store, target, positions):
    """{point: pos} as set_position(), saved once"""
    t = get_target(target)
    if t is None:
        raise ValueError("Unknown calibration target %s" % target)
    for point in positions:
        if point not in dict(t.points):
            raise ValueError("%s: unknown point %s" % (target, point))
    value = _value(store)
    points = dict(value["positions"].get(target) or {})
    for point, pos in positions.items():
        cur = dict(points.get(point) or {})
        for axis, v in pos.items():
            if axis not in AXES:
                continue
            if v is None:
                cur.pop(axis, None)
            else:
                cur[axis] = float(v)
        if cur:
            points[point] = cur
        else:
            points.pop(point, None)
    value["positions"][target] = points
    _save(store, value)


def fiducial_site(store, pos, radius):
    """
    Fiducial dot of the selected target whose saved XY is within radius (mm)
    of pos, None if none
    Returns {"target", "point", "label", "diameter_mm", "distance_mm"}
    """
    name = selected(store)
    t = get_target(name)
    if t is None or pos.get("x") is None or pos.get("y") is None:
        return None
    best = None
    for point, saved in positions(store, name).items():
        if point not in t.diameters:
            continue
        if saved.get("x") is None or saved.get("y") is None:
            continue
        d = ((saved["x"] - pos["x"])**2 + (saved["y"] - pos["y"])**2)**0.5
        if d <= radius and (best is None or d < best["distance_mm"]):
            best = {
                "target": name,
                "point": point,
                "label": t.label(point),
                "diameter_mm": t.diameters[point],
                "distance_mm": d,
            }
    return best


def extrapolate(target, positions):
    """
    Positions of the non anchor points from the two anchors
    XY: along the line through the anchors at the target's layout distances
    Z: linear in distance along that line (anchor Z slope)
    positions: {point: {"x", "y", "z"}}, both anchors need X and Y.
    Without both anchor Zs only X / Y are returned
    Returns {point: {"x", "y"[, "z"]}}. Raises ValueError
    """
    t = get_target(target)
    if t is None or len(t.anchors) != 2:
        raise ValueError("%s can't be extrapolated" % target)
    a, b = t.anchors
    for point in (a, b):
        pos = positions.get(point) or {}
        if pos.get("x") is None or pos.get("y") is None:
            raise ValueError("Set %s X and Y first" % t.label(point))
    pa, pb = positions[a], positions[b]
    dx = pb["x"] - pa["x"]
    dy = pb["y"] - pa["y"]
    measured = (dx * dx + dy * dy)**0.5
    if measured == 0:
        raise ValueError("%s and %s are at the same position" %
                         (t.label(a), t.label(b)))
    nominal = t.layout[b] - t.layout[a]
    if abs(measured - nominal) > SPACING_TOL * nominal:
        raise ValueError(
            "%s to %s is %0.3f mm, expected %0.3f mm: check the positions" %
            (t.label(a), t.label(b), measured, nominal))
    ux, uy = dx / measured, dy / measured
    z_slope = None
    if pa.get("z") is not None and pb.get("z") is not None:
        z_slope = (pb["z"] - pa["z"]) / measured
    ret = {}
    for point, _label in t.points:
        if point in t.anchors:
            continue
        # Stage pitch is the reference: nominal distances aren't rescaled
        # to the measured anchor spacing
        d = t.layout[point] - t.layout[a]
        pos = {"x": pa["x"] + d * ux, "y": pa["y"] + d * uy}
        if z_slope is not None:
            pos["z"] = pa["z"] + d * z_slope
        ret[point] = pos
    return ret
