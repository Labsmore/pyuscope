"""
Example external GUI plugin package: a probe station layout

Argus loads external plugin packages from <script dir>/gui_plugins/<package>/
so to try it add this repo's examples dir as a script dir in ~/.pyuscope
(see CONFIG.MD):

    "script_dirs": {
        "examples": "/path/to/pyuscope/examples",
    },

then run Argus with --layout probe_station (or set "layout": "probe_station"
under apps.argus in the microscope config)

Adds:
- "Probe sites" tab: named stage positions (pads, test structures) to go
  back to, saved per microscope
- "probe_station" layout: the tabs probing needs, no panorama / batch
"""

from uscope.gui.plugins import GuiPlugin

GUI_PLUGINS = [
    GuiPlugin("Probe sites", tab=".tab:ProbeSitesTab"),
]

LAYOUTS = {
    "probe_station": [
        "Main",
        "Probe sites",
        "Snapshots",
        "Measure",
        "Scripting",
    ],
}
