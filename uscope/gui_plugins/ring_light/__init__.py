"""Labsmore RGB and IR rings. Discover each independently at startup.

Install the optional driver with uv pip install -e <labsmore-led-ring-sw>/python.
"""

from uscope.gui.plugins import GROUP_IMAGER, GuiPlugin


def vlr_present():
    try:
        from lmled import VLR, find_ports
    except ImportError:
        return False
    return bool(find_ports(VLR.PRODUCT))


def ilr_present():
    try:
        from lmled import ILR, find_ports
    except ImportError:
        return False
    return bool(find_ports(ILR.PRODUCT))


GUI_PLUGINS = [
    GuiPlugin("RingLight",
              tab=".tab:RingLightTab",
              title="Ring light",
              group=GROUP_IMAGER,
              order=GuiPlugin.ORDER_IMAGER + 2,
              present=vlr_present),
    GuiPlugin("IRRingLight",
              tab=".tab:IRRingLightTab",
              title="IR ring light",
              group=GROUP_IMAGER,
              order=GuiPlugin.ORDER_IMAGER + 3,
              present=ilr_present),
]
