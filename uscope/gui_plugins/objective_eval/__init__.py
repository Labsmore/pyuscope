"""
Objective eval tab: standardized captures of a calibration slide through
one objective for later comparison (docs/objective_eval.md)
The tab itself is in tab.py; this file only describes it
"""

from uscope.gui.plugins import GuiPlugin

GUI_PLUGINS = [
    GuiPlugin("ObjectiveEval",
              tab=".tab:ObjectiveEvalTab",
              title="Objective eval",
              expert_only=True,
              order=GuiPlugin.ORDER_CALIBRATE + 2),
]
