"""
Compatibility: the calibration GUI lives in two places now
    uscope/gui/cal_store.py: store editor / optics pages (core)
    uscope/gui_plugins/calibrate/tab.py: Calibrate tab (GUI plugin)
"""

from uscope.gui.cal_store import (  # noqa: F401
    CALIBRATE_TAB, CalValueEditor, CalibrationTab, OpticsTab, _format_number,
    _row_ident, _status_brush)
from uscope.gui_plugins.calibrate.tab import (  # noqa: F401
    DISABLED, MAP_PANELS, CalDarkPanel, CalFlatPanel, CalMapPanel,
    CalPrepareWidget, CalResultPanel, CalRunWidget, CalScriptHost,
    CalSplitValuePanel, CalTargetPanel, CalValuePanel, CalibrateTab,
    CalibrationRunPlugin, _DisplayParam, _MapView, cal_run_first_titles,
    cal_run_names)
from uscope.util import format_when as _format_when  # noqa: F401
