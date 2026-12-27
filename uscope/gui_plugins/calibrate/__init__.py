"""Advanced calibration and fiducial tools."""

from uscope.gui.plugins import GROUP_ADVANCED, GuiPlugin

GUI_PLUGINS = [
    GuiPlugin("Calibrate",
              tab=".tab:CalibrateTab",
              expert_only=True,
              group=GROUP_ADVANCED,
              order=GuiPlugin.ORDER_CALIBRATE),
    GuiPlugin("Fiducial",
              tab=".fiducial:FiducialTab",
              expert_only=True,
              group=GROUP_ADVANCED,
              order=GuiPlugin.ORDER_FIDUCIAL),
]
