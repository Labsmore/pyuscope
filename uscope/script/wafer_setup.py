"""Find a wafer from a view centered on its curved rim."""

import math

from uscope.imagep.wafer import DIAMETERS, SIDES, WaferError, bounds, find_wafer
from uscope.imagep import wafer_focus
from uscope.motion.hal import AxisExceeded
from uscope.planner.xy3p import view_wh
from uscope.script.die_setup import Plugin as DiePlugin


class Plugin(DiePlugin):
    def input_config(self):
        def choice(key, values):
            return dict(widget="QComboBox", key=key, values=list(values),
                        default=next(iter(values)))

        return {
            "Diameter": choice("diameter", DIAMETERS),
            "Starting edge": choice("side", SIDES),
            "Flat": choice("flat", ["None", "Top", "Bottom", "Left", "Right"]),
            # Long sweeps can shift the apparent center by almost a field
            # even when the local rim fit is excellent.
            "Border (fraction of view)": dict(widget="QLineEdit", key="border",
                                               type=float, default="0.9"),
            "Autofocus at start": choice("autofocus_start", ["No", "Yes"]),
            "Focus map ±µm (0 off)": dict(widget="QLineEdit", key="focus_um",
                                          type=float, default="0"),
            "Focus step (µm)": dict(widget="QLineEdit", key="focus_step_um",
                                    type=float, default="15"),
        }

    def run_test(self):
        vals = self.get_input()
        if not 0 <= vals["border"] <= 1:
            self.fail("Border must be between 0 and 1 field of view")
        if vals["side"] == vals["flat"]:
            self.fail("Start on a curved edge, away from the flat")
        radius = vals.get("focus_um", 0) / 1000
        step = vals.get("focus_step_um", 15) / 1000
        if not math.isfinite(radius) or radius < 0:
            self.fail("Focus radius must be finite and non-negative")
        if radius and (not self.session.microscope.has_z()
                       or not math.isfinite(step) or step <= 0
                       or not 4 <= 2 * radius / step <= 200):
            self.fail("Focus mapping requires Z and 4 to 200 steps across the sweep")
        objective = self.get_objective_config()
        view = view_wh(self.session.usc, objective["x_view"])
        if self.session.microscope.has_z() and vals["autofocus_start"] == "Yes":
            self.autofocus()
        start = self.position()
        if radius:
            for dz in (-radius, radius):
                self.session.motion.check_valid_position(dict(start, z=start["z"] + dz))
        self.exposure_restore = {
            "auto": self.session.imager_properties.auto_exposure_state(),
            "exposure": self.imager_get_exposure(),
        }
        self.set_exposure(None)

        def capture(xy):
            self.check_running()
            if not all(map(math.isfinite, xy)):
                raise WaferError("Invalid edge prediction")
            pos = dict(x=float(xy[0]), y=float(xy[1]))
            self.move_absolute(pos)
            self.views += 1
            self.log("Rim view %d at X %.3f Y %.3f" % (self.views, *xy))
            return self.image()

        try:
            wafer = find_wafer(capture, (start["x"], start["y"]), view[0],
                               side=vals["side"], flat=vals["flat"],
                               diameter=DIAMETERS[vals["diameter"]], log=self.log)
            wafer["margin"] = min(view) * vals["border"] + wafer["max_error"]
            corners = bounds(wafer, view, start.get("z"))
            for pos in corners.values():
                self.session.motion.check_valid_position(pos)
            if radius:
                def focus_frame(x, y, z):
                    self.check_running()
                    self.move_absolute(dict(x=x, y=y, z=z))
                    self.views += 1
                    return self.image()

                wafer["focus_samples"] = wafer_focus.sample(
                    wafer, start["z"], radius, step, focus_frame, self.log)
        except (WaferError, AxisExceeded) as exc:
            self.move_absolute(start)
            self.fail(str(exc))
        self.move_absolute(start)
        self.summary = {"wafer": wafer}
        self.log("Wafer center X %.3f Y %.3f, diameter %.3f mm" %
                 (wafer["x"], wafer["y"], 2 * wafer["radius"]))
        self.exposure_lock = self.imager_get_exposure()
        self.planner_set_xy3p_corners(corners)
        self.exposure_restore = None
