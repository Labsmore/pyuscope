"""
Calibrate tab: collect / analyze / apply calibrations
The tab itself is in tab.py; this file only describes it
"""

from uscope.gui.plugins import GuiPlugin

GUI_PLUGINS = [
    GuiPlugin("Calibrate",
              tab=".tab:CalibrateTab",
              expert_only=True,
              order=GuiPlugin.ORDER_CALIBRATE),
]
