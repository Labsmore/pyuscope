"""Calibration / optics settings pages and the Calibrate tab."""

import datetime
import json
import os
import subprocess
import traceback

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QFont, QImage, QPixmap
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from uscope.scripting import ScriptingPlugin
from uscope.threads import ShutdownPhase
from uscope.gui.scripting import QtScriptHost, exec_prompt
from uscope.gui.widgets import ArgusTab
from uscope.cal import params as cal_params
from uscope.cal.analysis import track
from uscope.cal.base import Quality, session_root
from uscope.cal.registry import all_cals, get as get_cal
from uscope.cal.session import CalSession
from uscope.cal.store import CalEntry, _scope_matches, _scope_tuple
from uscope.util import readj, writej


class CalScriptHost(QtScriptHost):
    progress_sig = pyqtSignal(float, str)

    def progress(self, frac, text):
        self.progress_sig.emit(frac, text)


class CalibrationRunPlugin(ScriptingPlugin):
    def __init__(self,
                 session,
                 names,
                 quality=Quality.FULL,
                 host=None,
                 options=None):
        super().__init__(session, host=host)
        self._names = names
        self._quality = quality
        self._options = options
        self.cal_session = None

    def show_run_button(self):
        return False

    def run_test(self):
        from uscope.cal.context import CalContext
        from uscope.cal.report import write_report

        ctx = CalContext(plugin=self,
                         quality=self._quality,
                         prompt_fn=self.prompt,
                         progress_fn=self.host.progress,
                         options=self._options)
        self.cal_session = CalSession(self.session.microscope,
                                      self._names,
                                      quality=self._quality)
        self.cal_session.run_collect_analyze(ctx)
        write_report(self.cal_session)


def cal_run_names(name):
    """name plus its hard requires (transitive), name first"""
    names = [name]
    for n in names:
        for req in get_cal(n).requires:
            if req not in names:
                names.append(req)
    return names


def cal_run_first_titles(name):
    """Titles of recommended setup steps (soft requires) for name"""
    return [get_cal(n).title for n in get_cal(name).soft_requires]


def _format_when(iso):
    if not iso:
        return "unknown date"
    try:
        when = datetime.datetime.fromisoformat(iso)
    except ValueError:
        return iso
    if when.tzinfo is None:
        # Stored as UTC
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when.astimezone().strftime("%Y-%m-%d %H:%M")


class CalValuePanel(QGroupBox):
    """
    Table of factory / current / newly measured value of each store key a
    calibration writes, with when it was last calibrated above
    Values never carry units: they go in the column headers

    targets: [(key, scope)] where scope is what the value is used for now
    (ex: active objective). Shows the best matching entry of each layer
    stats: also show the median / std dev the new value was derived from
    """
    MAX_CHARS = 60
    COL_PARAM, COL_FACTORY, COL_CURRENT = range(3)

    def __init__(self, ac, targets, stats=False, title=None, parent=None):
        super().__init__(parent)
        self.ac = ac
        self.stats = stats
        self.targets = []
        self.new_entries = []
        # (key, scope) => per-unit entry in use (see user_entries())
        self.user = {}
        layout = QVBoxLayout()
        if title:
            title_l = QLabel("<b>%s</b>" % title)
            layout.addWidget(title_l)
        self.last_l = QLabel()
        self.last_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.table = QTableWidget(0, 0)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setWordWrap(False)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setStretchLastSection(False)
        self.table.setSizeAdjustPolicy(QAbstractScrollArea.AdjustToContents)
        self.table.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        layout.addWidget(self.last_l)
        layout.addWidget(self.table, 0, Qt.AlignLeft)
        self.setLayout(layout)
        self.set_targets(targets)

    def set_targets(self, targets):
        self.targets = [(key, dict(scope)) for key, scope in targets]
        self.refresh()

    def set_new_entries(self, entries):
        self.new_entries = list(entries)
        self.refresh()

    def user_entries(self):
        """Per-unit entries currently shown (what Factory reset removes)"""
        return [e for e in self.user.values() if e is not None]

    def _match_new(self, key, scope):
        for e in self.new_entries:
            if e.key == key and _scope_matches(e.scope, scope):
                return e
        return None

    def _rows(self):
        """targets plus new entries that don't apply to any target"""
        rows = list(self.targets)
        for e in self.new_entries:
            if not any(e.key == key and _scope_matches(e.scope, scope)
                       for key, scope in rows):
                rows.append((e.key, dict(e.scope)))
        return rows

    def refresh(self):
        self.user = {}
        microscope = getattr(self.ac, "microscope", None)
        if microscope is None or getattr(microscope, "cal_store",
                                         None) is None:
            self.last_l.setText("Calibration store not available")
            self.table.setRowCount(0)
            return
        rows = self._rows()
        units = {cal_params.get_param(key).unit for key, _scope in rows}
        # Mixed units (unusual): each row names its unit instead
        unit = units.pop() if len(units) == 1 else None
        suffix = "\n(%s)" % unit if unit else ""
        labels = ["Parameter", "Factory" + suffix, "Current" + suffix]
        if self.stats:
            labels += ["Median" + suffix, "Std dev" + suffix]
        labels.append("New" + suffix)
        self.table.setColumnCount(len(labels))
        self.table.setHorizontalHeaderLabels(labels)
        # A parameter made of a few numbers (ex: crop top / bottom / left /
        # right) gets one row per number
        one_param = len({key for key, _scope in rows}) == 1
        table_rows = []
        for key, scope in rows:
            fields = getattr(cal_params.get_param(key), "fields", ())
            for field in [f[0] for f in fields] or [None]:
                table_rows.append((key, scope, field))
        self.table.setRowCount(len(table_rows))
        never = []
        dates = []
        for i, (key, scope, field) in enumerate(table_rows):
            try:
                cells = self._row_cells(microscope,
                                        key,
                                        scope,
                                        mixed_units=len(units) > 0,
                                        field=field,
                                        field_only=one_param)
            except Exception as e:
                traceback.print_exc()
                cells = [(key, None), (str(e), None)]
            user = self.user.get((key, _scope_tuple(scope)))
            if user is not None and user.enabled:
                dates.append(user.measured_at)
            elif field is None:
                never.append(cells[0][0])
            elif not never or never[-1] != cal_params.get_param(key).title:
                never.append(cal_params.get_param(key).title)
            for col in range(len(labels)):
                text, tip = cells[col] if col < len(cells) else ("", None)
                item = QTableWidgetItem(text)
                item.setToolTip(tip or text)
                if col != self.COL_PARAM:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(i, col, item)
        if not dates:
            last = "never (using factory values)"
        else:
            last = _format_when(max(dates))
            if never and len(table_rows) > 1:
                last += "  (not calibrated: %s)" % ", ".join(never)
        self.last_l.setText("<b>Last calibration:</b> %s" % last)
        self.table.resizeRowsToContents()
        self._fit_height()

    def _fit_height(self):
        """Show every row without a vertical scroll bar"""
        table = self.table
        header = table.horizontalHeader()
        height = header.sizeHint().height() + 2 * table.frameWidth()
        for i in range(table.rowCount()):
            height += table.rowHeight(i)
        # The table is as wide as its contents unless the panel is narrower
        if self.isVisible() and header.length() + 2 * table.frameWidth(
        ) > self.contentsRect().width():
            height += table.horizontalScrollBar().sizeHint().height()
        table.setFixedHeight(height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_height()

    @staticmethod
    def _n_std(entry):
        if not entry.std:
            return "0"
        return "%g" % round(
            (float(entry.value) - entry.extra["median"]) / entry.std, 2)

    def _row_cells(self,
                   microscope,
                   key,
                   scope,
                   mixed_units=False,
                   field=None,
                   field_only=False):
        """
        [(text, tooltip)] per column
        field: just this field of a FieldsParam value
        field_only: name the row by the field alone (one parameter table)
        """
        store = microscope.cal_store
        param = cal_params.get_param(key)
        row = cal_params.CalRow(microscope, param, scope)

        def table_text(value):
            if field is None:
                return param.format_table(value)
            v = param.get_fields(value).get(field)
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return "?" if v is None else str(v)
            return "%0.*f" % (param.decimals, v)

        def fmt(value):
            if value is None:
                return "none", "No correction"
            s = table_text(value)
            if len(s) > self.MAX_CHARS:
                s = s[:self.MAX_CHARS] + "…"
            full = param.format_unit(value)
            desc = row.describe(value)
            if desc:
                full += " (%s)" % desc
            return s, full

        # Not measured yet: as wide as a number so the layout doesn't change
        # U+2007 FIGURE SPACE is digit width
        try:
            blank = "\u2007" * len(
                param.format_table(0.0) if field is None else "%0.*f" %
                (param.decimals, 0.0))
        except Exception:
            blank = ""

        name = param.title
        if field is not None:
            field_name = field.replace("_", " ")
            name = (field_name.capitalize() if field_only else "%s: %s" %
                    (param.title, field_name))
        if scope:
            name += " (%s)" % cal_params.scope_label(scope)
        if mixed_units and param.unit:
            name += " [%s]" % param.unit

        factory_entry = store.get(key, scope, include_user=False)
        if factory_entry is not None:
            factory = param.entry_value(microscope, factory_entry)
            where = "factory calibration.j5"
        else:
            factory = row.nominal()
            where = param.nominal_label(microscope, scope)
        factory_s, factory_tip = fmt(factory)
        factory_cell = (factory_s, "%s [%s]" % (factory_tip, where))

        user = store.get(key,
                         scope,
                         include_disabled=True,
                         include_factory=False)
        self.user[(key, _scope_tuple(scope))] = user
        if user is not None and user.enabled:
            s, tip = fmt(param.entry_value(microscope, user))
            current_cell = (s, "%s: per-unit calibration, measured %s%s" %
                            (tip, _format_when(user.measured_at),
                             ", %s" % user.source if user.source else ""))
        else:
            current_cell = (factory_s, "%s: %s [%s]" % (
                factory_tip, "per-unit calibration disabled"
                if user is not None else "never calibrated", where))

        new = self._match_new(key, scope)
        stats_cells = []
        if self.stats:
            n = " (n=%u)" % new.n if new is not None and new.n else ""
            for value, what in ((None if new is None else
                                 new.extra.get("median"), "Median"),
                                (None if new is None else new.std,
                                 "Standard deviation")):
                if value is None:
                    stats_cells.append((blank, "Not measured yet"))
                else:
                    stats_cells.append(
                        (param.format_table(value),
                         "%s of the measurements%s" % (what, n)))
        if new is None:
            new_cell = (blank, "Not measured yet")
        else:
            s, tip = fmt(param.entry_value(microscope, new))
            if new.extra.get("median") is not None:
                tip += " (median + %s std dev)" % self._n_std(new)
            applied = (user is not None
                       and user.measured_at == new.measured_at)
            if applied:
                new_cell = (s, tip + ": applied")
            else:
                new_cell = (s,
                            tip + ": not applied yet, Apply results to use it")
        return [(name, param.help), factory_cell, current_cell
                ] + stats_cells + [new_cell]


class _MapView(QLabel):
    """
    Image scaled to fit, keeping the aspect ratio. Up to max_w x max_h but
    shrinks with the window instead of forcing a horizontal scroll bar
    """
    MIN_W = 160

    def __init__(self, max_w, max_h, parent=None):
        super().__init__(parent)
        self.max_w = max_w
        self.max_h = max_h
        self.source = None
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("QLabel { border: 1px solid palette(mid); }")
        policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setMinimumWidth(self.MIN_W)
        self.setMaximumSize(max_w, max_h)

    def sizeHint(self):
        return QSize(self.max_w, self.max_h)

    def minimumSizeHint(self):
        return QSize(self.MIN_W, self.heightForWidth(self.MIN_W))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return int(width * self.max_h / self.max_w)

    def setPixmap(self, pixmap):
        self.source = None if pixmap is None or pixmap.isNull() else pixmap
        self._rescale()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self):
        if self.source is None:
            super().setPixmap(QPixmap())
            return
        super().setPixmap(
            self.source.scaled(max(1,
                                   self.width() - 2), max(1,
                                                          self.height() - 2),
                               Qt.KeepAspectRatio, Qt.SmoothTransformation))


class CalMapPanel(QGroupBox):
    """
    Current and newly measured per pixel maps side by side
    Same API as CalValuePanel (targets: [(key, scope)], one key)
    Both maps use one gray scale (or one equalization) so they compare
    directly. Masked (ex: hot / stuck) pixels are white
    """
    MAP_W = 800
    MAP_H = 600
    # Raw display stretch percentiles (of unmasked pixels)
    LO_PCT = 0.5
    HI_PCT = 99.5
    MODE_EQUALIZED = "equalized"
    MODE_RAW = "raw"
    DEFAULT_MODE = MODE_EQUALIZED
    NONE_TEXT = "No correction"
    # Units of the map values, for the scale tooltip
    MAP_UNIT = ""
    STATS_LINES = 3

    def __init__(self, ac, targets, stats=False, title=None, parent=None):
        super().__init__(parent)
        self.ac = ac
        self.targets = []
        self.new_entries = []
        self.user = {}
        # (path, mtime) => (map, mask) about display size
        self._maps = {}
        layout = QVBoxLayout()
        if title:
            layout.addWidget(QLabel("<b>%s</b>" % title))
        row = QHBoxLayout()
        self.last_l = QLabel()
        self.last_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(self.last_l)
        row.addStretch()
        row.addWidget(QLabel("Display"))
        self.mode_cb = QComboBox()
        self.mode_cb.addItem("Histogram equalized", self.MODE_EQUALIZED)
        self.mode_cb.addItem("Raw", self.MODE_RAW)
        self.mode_cb.setToolTip(
            "Histogram equalized: shows small variations. Raw: gray level "
            "proportional to the value. Both maps share the same mapping")
        self.mode_cb.setCurrentIndex(self.mode_cb.findData(self.DEFAULT_MODE))
        self.mode_cb.currentIndexChanged.connect(lambda _i: self.refresh())
        row.addWidget(self.mode_cb)
        layout.addLayout(row)
        maps = QHBoxLayout()
        self.views = {}
        for which in ("current", "new"):
            col = QVBoxLayout()
            caption = QLabel()
            image = _MapView(self.MAP_W, self.MAP_H)
            stats_l = QLabel()
            stats_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
            stats_l.setWordWrap(True)
            col.addWidget(caption)
            col.addWidget(image)
            col.addWidget(stats_l)
            col.addStretch()
            maps.addLayout(col)
            self.views[which] = (caption, image, stats_l)
        maps.addStretch()
        layout.addLayout(maps)
        self.setLayout(layout)
        self.set_targets(targets)

    def set_targets(self, targets):
        self.targets = [(key, dict(scope)) for key, scope in targets]
        self.refresh()

    def set_new_entries(self, entries):
        self.new_entries = list(entries)
        self.refresh()

    def user_entries(self):
        return [e for e in self.user.values() if e is not None]

    def map_from_tables(self, tables):
        """(2D float map, 2D bool mask or None) to display"""
        raise NotImplementedError()

    def stats_lines(self, value):
        """Text lines under a map from the entry value"""
        return []

    def _entry_path(self, store, entry, factory=False):
        if entry is None:
            return None
        path = entry.extra.get("dataset_file")
        if entry.file:
            if factory and not os.path.isabs(entry.file):
                path = os.path.join(os.path.dirname(store.factory_path),
                                    entry.file)
            else:
                path = store.illumination_abspath(entry)
        return path if path and os.path.exists(path) else None

    def _load(self, path):
        """Block averaged map + mask, about display size"""
        key = (path, os.path.getmtime(path))
        ret = self._maps.get(key)
        if ret is not None:
            return ret
        from uscope.cal.analysis.illumination import IlluminationTables
        import numpy as np
        values, mask = self.map_from_tables(IlluminationTables.load(path))
        if mask is None or mask.shape != values.shape:
            mask = np.zeros(values.shape, dtype=bool)
        h, w = values.shape
        f = max(1, -(-w // self.MAP_W), -(-h // self.MAP_H))
        h, w = h // f * f, w // f * f
        values = values[:h, :w].reshape(h // f, f, w // f,
                                        f).mean(axis=(1, 3))
        mask = mask[:h, :w].reshape(h // f, f, w // f, f).any(axis=(1, 3))
        ret = (values, mask)
        if len(self._maps) >= 4:
            self._maps.clear()
        self._maps[key] = ret
        return ret

    def refresh(self):
        self.user = {}
        microscope = getattr(self.ac, "microscope", None)
        store = getattr(microscope, "cal_store", None)
        if store is None or not self.targets:
            self.last_l.setText("Calibration store not available")
            return
        key, scope = self.targets[0]
        user = store.get(key,
                         scope,
                         include_disabled=True,
                         include_factory=False)
        self.user[(key, _scope_tuple(scope))] = user
        factory = store.get(key, scope, include_user=False)
        if user is not None and user.enabled:
            current, current_path = user, self._entry_path(store, user)
            current_what = "Current"
            self.last_l.setText("<b>Last calibration:</b> %s" %
                                _format_when(user.measured_at))
        else:
            current = factory
            current_path = self._entry_path(store, factory, factory=True)
            current_what = "Current (factory)" if factory else "Current"
            self.last_l.setText(
                "<b>Last calibration:</b> never (using factory values)")
        new = None
        for e in self.new_entries:
            if e.key == key and _scope_matches(e.scope, scope):
                new = e
        if new is None and self.new_entries:
            new = self.new_entries[0]
        new_path = self._entry_path(store, new)

        maps = {}
        for which, path in (("current", current_path), ("new", new_path)):
            if path:
                try:
                    maps[which] = self._load(path)
                except Exception:
                    traceback.print_exc()
        self._show(maps)

        scope_s = cal_params.scope_label(scope) if scope else ""
        for which, what, entry, none in (
            ("current", current_what, current, self.NONE_TEXT),
            ("new", "New", new, "Not measured yet"),
        ):
            caption, image, stats_l = self.views[which]
            caption.setText("<b>%s</b>" % what)
            caption.setToolTip(scope_s)
            if which not in maps:
                image.setText(none if entry is None else "Map not found")
            value = entry.value if entry is not None else None
            lines = self.stats_lines(value) if isinstance(value,
                                                          dict) else []
            # Same height either way so the layout doesn't move
            lines += [" "] * (self.STATS_LINES - len(lines))
            stats_l.setText("\n".join(lines))

    def _show(self, maps):
        import numpy as np
        mode = self.mode_cb.currentData()
        if maps:
            good = np.concatenate(
                [values[~mask] for values, mask in maps.values()])
            if good.size == 0:
                good = np.zeros(1)
            lo, hi = np.percentile(good, (self.LO_PCT, self.HI_PCT))
            if hi <= lo:
                hi = lo + 1.0
            if mode == self.MODE_EQUALIZED:
                # One CDF from both maps: same value => same gray in each
                levels = np.sort(good)
                cdf = np.linspace(0.0, 255.0, levels.size)
        unit = " %s" % self.MAP_UNIT if self.MAP_UNIT else ""
        for which, (_caption, image, _stats_l) in self.views.items():
            if which not in maps:
                image.setPixmap(QPixmap())
                image.setToolTip("")
                continue
            values, mask = maps[which]
            if mode == self.MODE_EQUALIZED:
                gray = np.interp(values, levels, cdf)
                tip = ("Histogram equalized over both maps (%0.4g to %0.4g%s)"
                       % (levels[0], levels[-1], unit))
            else:
                gray = (values - lo) / (hi - lo) * 255.0
                tip = ("Gray scale %0.4g to %0.4g%s (shared by both maps)" %
                       (lo, hi, unit))
            gray = np.clip(gray, 0, 255).astype(np.uint8)
            if mask.any():
                gray[mask] = 255
                tip += ". White: hot / stuck pixels"
            gray = np.ascontiguousarray(gray)
            h, w = gray.shape
            qim = QImage(gray.data, w, h, w, QImage.Format_Grayscale8).copy()
            image.setPixmap(QPixmap.fromImage(qim))
            image.setToolTip(tip)


class CalDarkPanel(CalMapPanel):
    """Dark frame level, hot / stuck pixels white"""
    DEFAULT_MODE = CalMapPanel.MODE_RAW
    NONE_TEXT = "No dark frame correction"
    MAP_UNIT = "DN"

    def map_from_tables(self, tables):
        dark = tables.dark
        if dark.ndim == 3:
            dark = dark.mean(axis=2)
        return dark, tables.mask

    def stats_lines(self, value):
        return [
            "Mean (DN): %0.2f" % value.get("mean", 0.0),
            "Std dev (DN): %0.2f" % value.get("std", 0.0),
            "Hot/stuck pixels: %u" % value.get("n_hot", 0),
        ]


class CalFlatPanel(CalMapPanel):
    """Relative illumination (1 / gain): what the correction flattens"""
    NONE_TEXT = "No flat field correction"
    STATS_LINES = 2

    def map_from_tables(self, tables):
        import numpy as np
        gain = tables.gain
        if gain.ndim == 3:
            gain = gain.mean(axis=2)
        return 1.0 / np.maximum(gain, 1e-6), None

    def stats_lines(self, value):
        lines = []
        if value.get("ratio_90_10") is not None:
            lines.append("Illumination 90/10 percentile ratio: %0.3f" %
                         value["ratio_90_10"])
        return lines


# Store key => panel showing it as images instead of a table
MAP_PANELS = {
    "imager.dark": CalDarkPanel,
    "imager.illumination": CalFlatPanel,
}


class CalRunWidget(QWidget):
    """
    Collect / analyze / apply page for one calibration
    The owning CalibrateTab allows one run at a time across all pages
    """
    def __init__(self, ac, name, tab, parent=None):
        super().__init__(parent)
        self.ac = ac
        self.name = name
        self.tab = tab
        self.plugin = None
        self.host = CalScriptHost(parent=self)
        self.host.log_sig.connect(self._log)
        self.host.progress_sig.connect(self._on_progress)
        self.host.prompt_sig.connect(self._on_prompt)
        self.host.done_sig.connect(self._done)
        self.host.show_image_sig.connect(self._show_image)
        cal = get_cal(name)
        layout = QVBoxLayout()

        header = QHBoxLayout()
        self.back_pb = QPushButton("← Back")
        self.back_pb.setToolTip("Return to the list of calibrations")
        self.back_pb.clicked.connect(self.tab.show_menu)
        header.addWidget(self.back_pb)
        title_l = QLabel(cal.title)
        font = title_l.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 2)
        title_l.setFont(font)
        header.addWidget(title_l)
        header.addStretch()
        layout.addLayout(header)

        description_l = QLabel(cal.description)
        description_l.setWordWrap(True)
        layout.addWidget(description_l)

        also = [get_cal(n).title for n in cal_run_names(name)[1:]]
        if also:
            also_l = QLabel("Also runs: %s (required)" % ", ".join(also))
            also_l.setWordWrap(True)
            layout.addWidget(also_l)

        first = cal_run_first_titles(name)
        if first:
            first_l = QLabel(
                "<b>Run first:</b> %s. Use it to set up and verify the "
                "target before collecting data here." % ", ".join(first))
            first_l.setWordWrap(True)
            layout.addWidget(first_l)

        row = QHBoxLayout()
        self.quality_cb = QComboBox()
        self.quality_cb.addItems([Quality.QUICK, Quality.FULL])
        if cal.evaluate_only:
            # Setup steps are run repeatedly while adjusting: keep them fast
            self.quality_cb.setCurrentText(Quality.QUICK)
        else:
            self.quality_cb.setCurrentText(Quality.FULL)
            row.addWidget(QLabel("Quality"))
            row.addWidget(self.quality_cb)
        self.option_cbs = {}
        if cal.evaluate_only and cal.options:
            row.addWidget(QLabel("Tune:"))
        for opt in cal.options:
            cb = QCheckBox(opt.label)
            cb.setChecked(opt.default)
            cb.setToolTip(opt.tooltip)
            self.option_cbs[opt.key] = cb
            row.addWidget(cb)
        self.track_cb = None
        if cal.needs_fiducial:
            row.addWidget(QLabel("Target"))
            self.track_cb = QComboBox()
            self.track_cb.setToolTip(
                "Fiducial dot: white dot on a black background (default). "
                "Stage features: track the texture in view (stage surface, "
                "sample) when no fiducial is available or to check against "
                "the raw stage. Shared by all fiducial calibrations")
            for mode in track.MODES:
                self.track_cb.addItem(track.LABELS[mode], mode)
            self.track_cb.currentIndexChanged.connect(
                lambda _i: self.tab.set_track_mode(self.track_mode()))
            row.addWidget(self.track_cb)
        self.target_cb = None
        if cal.objective_target:
            row.addWidget(QLabel("Applies to"))
            self.target_cb = QComboBox()
            self.target_cb.setToolTip(
                "Global: the 1x scale all objectives are derived from. An "
                "objective: calibrate only that objective (selected and "
                "installed when the run starts)")
            self.target_cb.addItem("Global (all objectives)", None)
            self.target_cb.currentIndexChanged.connect(
                lambda _i: self._target_changed())
            row.addWidget(self.target_cb)
        row.addStretch()
        layout.addLayout(row)

        # calibration name => CalValuePanel. This one first, then required
        # calibrations run along with it
        self.value_panels = {}
        for n in cal_run_names(name):
            other = get_cal(n)
            if not other.cal_keys:
                continue
            panel_cls = CalValuePanel
            if len(other.cal_keys) == 1:
                panel_cls = MAP_PANELS.get(other.cal_keys[0], CalValuePanel)
            panel = panel_cls(
                ac,
                self._panel_targets(n),
                stats=other.cal_stats,
                title=None if n == name else "%s (also run)" % other.title)
            self.value_panels[n] = panel
            layout.addWidget(panel)
        self.value_panel = self.value_panels.get(name)

        btns = QHBoxLayout()
        self.apply_pb = None
        self.reset_pb = None
        self.report_pb = QPushButton("Open report")
        self.report_pb.clicked.connect(self._open_report)
        if cal.evaluate_only:
            evaluate_pb = QPushButton("Evaluate")
            evaluate_pb.setToolTip("Check the current setup without changing it")
            evaluate_pb.clicked.connect(lambda: self._run(tune=False))
            tune_pb = QPushButton("Evaluate + tune")
            tune_pb.setToolTip("Apply the selected tuning steps, then check")
            tune_pb.clicked.connect(lambda: self._run(tune=True))
            self.run_pbs = [evaluate_pb, tune_pb]
            widgets = self.run_pbs + [self.report_pb]
        else:
            run_pb = QPushButton("Collect + analyze")
            run_pb.clicked.connect(lambda: self._run())
            self.run_pbs = [run_pb]
            self.apply_pb = QPushButton("Apply results")
            self.apply_pb.clicked.connect(self._apply)
            widgets = [run_pb, self.apply_pb, self.report_pb]
            if cal.cal_keys:
                self.reset_pb = QPushButton("Factory reset")
                self.reset_pb.setToolTip(
                    "Remove this unit's calibration and go back to the "
                    "factory value")
                self.reset_pb.clicked.connect(self._factory_reset)
                widgets.append(self.reset_pb)
        for w in widgets:
            btns.addWidget(w)
        btns.addStretch()
        layout.addLayout(btns)

        self.progress = QProgressBar()
        layout.addWidget(self.progress)
        self.status = QLabel("Idle")
        layout.addWidget(self.status)

        self.log_te = QTextEdit()
        self.log_te.setReadOnly(True)
        layout.addWidget(self.log_te, 1)
        self.image_l = QLabel()
        self.image_l.setAlignment(Qt.AlignCenter)
        self.image_l.setVisible(False)
        layout.addWidget(self.image_l)
        self.setLayout(layout)
        self.update_buttons()

    def names(self):
        return cal_run_names(self.name)

    def options(self, tune=True):
        ret = {k: tune and cb.isChecked() for k, cb in self.option_cbs.items()}
        if self.target_cb is not None:
            ret["objective"] = self.target_objective()
        ret = {self.name: ret}
        # Required calibrations run along with this one track the same target
        if self.track_cb is not None:
            for n in self.names():
                if get_cal(n).needs_fiducial:
                    ret.setdefault(n, {})[track.OPTION] = self.track_mode()
        return ret

    def track_mode(self):
        if self.track_cb is None:
            return track.FIDUCIAL
        return self.track_cb.currentData()

    def set_track_mode(self, mode):
        if self.track_cb is None:
            return
        self.track_cb.blockSignals(True)
        self.track_cb.setCurrentIndex(max(self.track_cb.findData(mode), 0))
        self.track_cb.blockSignals(False)

    def target_objective(self):
        """Objective selected in Applies to, None => global"""
        if self.target_cb is None:
            return None
        return self.target_cb.currentData()

    def refresh_targets(self):
        """Objective list may have changed (lineup edited)"""
        if self.target_cb is None:
            return
        current = self.target_objective()
        try:
            names = self.ac.microscope.objective_state.names()
        except Exception:
            names = []
        self.target_cb.blockSignals(True)
        while self.target_cb.count() > 1:
            self.target_cb.removeItem(1)
        for name in names:
            self.target_cb.addItem(name, name)
        index = self.target_cb.findData(current) if current else 0
        self.target_cb.setCurrentIndex(max(index, 0))
        self.target_cb.blockSignals(False)
        self._target_changed()

    def _current_scope(self):
        """What calibration values are used for right now"""
        microscope = self.ac.microscope
        ret = {}
        try:
            ret["objective"] = microscope.objective_state.name()
            ret["objectives"] = microscope.objective_state.names()
        except Exception:
            pass
        try:
            ret["wh"] = list(microscope.usc.imager.raw_wh())
        except Exception:
            pass
        imager = getattr(self.ac, "imager", None)
        if imager is not None:
            try:
                ret["pixel_format"] = imager.get_capture_format()
            except Exception:
                pass
        return ret

    def _panel_targets(self, name=None):
        name = name or self.name
        # Applies to only selects for this calibration (required: global)
        objective = self.target_objective() if name == self.name else None
        return get_cal(name).cal_key_scopes(self._current_scope(), objective)

    def refresh_panel(self):
        """Active objective / resolution / store may have changed"""
        for name, panel in self.value_panels.items():
            panel.set_targets(self._panel_targets(name))

    def _set_new_entries(self):
        """Each table shows the results of its own calibration"""
        session = self.plugin.cal_session if self.plugin else None
        for name, panel in self.value_panels.items():
            result = session.results.get(name) if session else None
            panel.set_new_entries(result.entries if result else [])

    def last_run(self):
        """mtime of the newest dataset for this calibration, None if never"""
        try:
            root = session_root(self.ac.microscope)
            sessions = os.listdir(root)
        except Exception:
            return None
        ret = None
        for session in sessions:
            fn = os.path.join(root, session, self.name, "manifest.json")
            if os.path.exists(fn):
                ret = max(ret or 0, os.path.getmtime(fn))
        return ret

    def calibration_status(self):
        """
        (text, ok) for the Calibrate menu
        Calibrations writing values: when the per-unit values in use were
        measured. Others (checks / measurements): when last run
        """
        if not get_cal(self.name).cal_keys:
            when = self.last_run()
            if when is None:
                return "Never run", None
            return "Last run %s" % datetime.datetime.fromtimestamp(
                when).strftime("%Y-%m-%d %H:%M"), None
        store = self.ac.microscope.cal_store
        targets = self._panel_targets()
        entries = [
            store.get(key, scope, include_factory=False)
            for key, scope in targets
        ]
        dates = [e.measured_at for e in entries if e is not None]
        if not dates:
            return "Never calibrated", False
        text = _format_when(max(dates))
        if len(dates) < len(targets):
            return "%s (%u of %u)" % (text, len(dates), len(targets)), False
        return text, True

    def _target_changed(self):
        self.refresh_panel()

    def running(self):
        return self.tab.running_page is self

    def update_buttons(self):
        other = self.tab.running_page
        mine = other is self
        self.back_pb.setEnabled(not mine)
        for cb in self.option_cbs.values():
            cb.setEnabled(not mine)
        if self.target_cb is not None:
            self.target_cb.setEnabled(not mine)
        if self.track_cb is not None:
            # Shared: don't change it under a running calibration
            self.track_cb.setEnabled(other is None)
        for pb in self.run_pbs:
            pb.setEnabled(other is None)
        if other is not None and not mine:
            self.status.setText("%s is running" % get_cal(other.name).title)
        elif other is None and self.status.text().endswith(" is running"):
            self.status.setText("Idle")
        have_results = (not mine and self.plugin is not None
                        and self.plugin.cal_session is not None)
        if self.apply_pb is not None:
            self.apply_pb.setEnabled(have_results)
        if self.reset_pb is not None:
            self.reset_pb.setEnabled(not mine)
        self.report_pb.setEnabled(have_results)

    def _run(self, tune=True):
        if self.tab.running_page is not None:
            return
        quality = self.quality_cb.currentText()
        self.plugin = CalibrationRunPlugin(self.ac,
                                           self.names(),
                                           quality=quality,
                                           host=self.host,
                                           options=self.options(tune=tune))
        self.progress.setValue(0)
        for panel in self.value_panels.values():
            panel.set_new_entries([])
        self.status.setText("Running… (use the main Stop button to stop)")
        self.tab.set_running(self)
        self.plugin.reset()
        self.plugin.start()

    def _log(self, s):
        self.log_te.append(s)

    def _on_progress(self, frac, text):
        self.progress.setValue(int(frac * 100))
        self.status.setText(text)

    def _on_prompt(self, title, text, buttons, box_ev):
        exec_prompt(self, title, text, buttons, box_ev)

    def _show_image(self, im, title):
        im = im.convert("RGB")
        qim = QImage(im.tobytes(), im.width, im.height, 3 * im.width,
                     QImage.Format_RGB888)
        pix = QPixmap.fromImage(qim.copy()).scaled(360, 360,
                                                  Qt.KeepAspectRatio,
                                                  Qt.SmoothTransformation)
        self.image_l.setPixmap(pix)
        self.image_l.setToolTip(title)
        self.image_l.setVisible(True)

    def _done(self, _plugin=None):
        ok = self.plugin and self.plugin.succeeded()
        self.status.setText("Finished" if ok else "Stopped / failed")
        if self.plugin and self.plugin.cal_session:
            for name, result in self.plugin.cal_session.results.items():
                self._log("%s: %s" %
                          (name, "PASS" if result.ok else "FAIL") +
                          (("  " + result.message) if result.message else ""))
            self._set_new_entries()
        self.tab.set_running(None)

    def _apply(self):
        if not self.plugin or not self.plugin.cal_session:
            return
        store = self.ac.microscope.cal_store
        applied = []
        for name, result in self.plugin.cal_session.results.items():
            if not result.entries:
                continue
            try:
                self.plugin.cal_session.apply_one(name, store=store)
                applied.append(name)
            except Exception as e:
                traceback.print_exc()
                self._log("Apply %s failed: %s" % (get_cal(name).title, e))
        self._log("Applied: %s" % (", ".join(applied) or "(none)"))
        self._store_changed()

    def _factory_reset(self):
        store = self.ac.microscope.cal_store
        self.refresh_panel()
        removed = []
        for entry in self.value_panel.user_entries():
            if store.delete(entry.key, entry.scope):
                removed.append(
                    "%s (%s)" % (cal_params.get_param(entry.key).title,
                                 cal_params.scope_label(entry.scope)))
        self._log("Factory reset: %s" %
                  (", ".join(removed) or "already at factory calibration"))
        self._store_changed()

    def _store_changed(self):
        self.refresh_panel()
        calibration_tab = getattr(self.ac.mw, "calibrationTab", None)
        if calibration_tab is not None:
            calibration_tab.reload_table()

    def _open_report(self):
        if not self.plugin or not self.plugin.cal_session:
            return
        fn = os.path.join(self.plugin.cal_session.path, "report.pdf")
        if os.path.exists(fn):
            os.system("xdg-open %s &" % fn)
        else:
            QMessageBox.information(self, "Report", "No PDF yet.")


class CalibrateTab(ArgusTab):
    """
    Expert view: menu of calibrations, each opening a CalRunWidget page
    """
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.running_page = None
        self.pages = {}
        self.state_labels = {}

    storeChanged = pyqtSignal()

    def _post_ui_init(self):
        self.storeChanged.connect(self.refresh)
        self.ac.microscope.cal_store.subscribe(
            lambda _store, _keys: self.storeChanged.emit())
        self.ac.objectiveChanged.connect(lambda _config: self.refresh())
        self.refresh()

    def refresh(self):
        """Menu badges and the visible page's values"""
        for name, label in self.state_labels.items():
            try:
                text, ok = self.pages[name].calibration_status()
            except Exception as e:
                traceback.print_exc()
                text, ok = str(e), None
            label.setText(text)
            if ok is None:
                label.setStyleSheet("QLabel { padding: 2px 6px; }")
            else:
                label.setStyleSheet(
                    "QLabel { padding: 2px 6px; font-weight: bold; "
                    "color: white; background-color: %s; }" %
                    ("#2e7d32" if ok else "#e65100"))
        for name, scroll in self.page_scrolls.items():
            if self.stack.currentWidget() is scroll:
                self.pages[name].refresh_panel()

    def _initUI(self):
        self.stack = QStackedWidget()
        self.stack.addWidget(self._menu_widget())
        # name => QScrollArea holding the page
        self.page_scrolls = {}
        for name in all_cals():
            page = CalRunWidget(self.ac, name, tab=self)
            self.pages[name] = page
            # Pages can be taller than the screen (ex: many objectives):
            # don't let them set the window's minimum size
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.page_scrolls[name] = scroll
            self.stack.addWidget(scroll)
        layout = QVBoxLayout()
        layout.addWidget(self.stack)
        self.setLayout(layout)

    def _menu_widget(self):
        layout = QGridLayout()
        intro = QLabel(
            "Select a calibration. Each page collects and analyzes data, "
            "then lets you review and apply the results to the calibration "
            "store (Settings => Calibration).")
        intro.setWordWrap(True)
        layout.addWidget(intro, 0, 0, 1, 3)
        for row, (name, cal) in enumerate(all_cals().items(), start=1):
            pb = QPushButton(cal.title)
            pb.setToolTip(cal.description)
            pb.clicked.connect(
                lambda _checked, name=name: self.show_page(name))
            layout.addWidget(pb, row, 0)
            description = cal.description
            also = [get_cal(n).title for n in cal_run_names(name)[1:]]
            if also:
                description += " Also runs: %s." % ", ".join(also)
            first = cal_run_first_titles(name)
            if first:
                description += " Run first: %s." % ", ".join(first)
            state_l = QLabel()
            state_l.setToolTip(
                "When the per-unit calibration in use was measured, for the "
                "active objective and camera settings")
            self.state_labels[name] = state_l
            layout.addWidget(state_l, row, 1)
            description_l = QLabel(description)
            description_l.setWordWrap(True)
            layout.addWidget(description_l, row, 2)
        layout.setColumnStretch(2, 1)
        layout.setRowStretch(len(all_cals()) + 1, 1)
        menu = QWidget()
        menu.setLayout(layout)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(menu)
        return scroll

    def show_menu(self):
        self.stack.setCurrentIndex(0)
        self.refresh()

    def show_page(self, name):
        page = self.pages[name]
        page.update_buttons()
        page.refresh_targets()
        # The value may have been edited in Settings => Calibration
        page.refresh_panel()
        self.stack.setCurrentWidget(self.page_scrolls[name])

    def set_running(self, page):
        self.running_page = page
        for other in self.pages.values():
            other.update_buttons()

    def set_track_mode(self, mode):
        """Fiducial calibrations all track the same target"""
        for page in self.pages.values():
            page.set_track_mode(mode)

    def _shutdown_request(self, phase):
        if phase == ShutdownPhase.INITIAL and self.running_page is not None:
            self.running_page.plugin.shutdown()


def _status_brush(status):
    if status.startswith("calibrated"):
        return QBrush(QColor(0, 120, 0))
    if status.startswith("disabled"):
        return QBrush(QColor(150, 150, 150))
    return None


def _row_ident(row):
    return (row.key, _scope_tuple(row.scope))


def _format_number(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return "%0.6g" % v
    return str(v)


class CalValueEditor(QWidget):
    """Typed editor for one calibration value"""
    edited = pyqtSignal()

    def __init__(self, param, parent=None):
        super().__init__(parent)
        self.param = param
        self.les = {}
        self.text = None
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        if not param.editable:
            self.text = QTextEdit()
            self.text.setReadOnly(True)
            self.text.setMaximumHeight(120)
            layout.addWidget(self.text)
        elif isinstance(param, cal_params.FieldsParam):
            for name, label, _type in param.fields:
                layout.addWidget(QLabel(label))
                le = QLineEdit()
                le.setMaximumWidth(90)
                le.textEdited.connect(lambda _s: self.edited.emit())
                self.les[name] = le
                layout.addWidget(le)
        else:
            le = QLineEdit()
            le.setMaximumWidth(160)
            le.textEdited.connect(lambda _s: self.edited.emit())
            self.les[None] = le
            layout.addWidget(le)
        if param.unit and param.editable:
            layout.addWidget(QLabel(param.unit))
        if self.text is None:
            layout.addStretch()
        self.setLayout(layout)

    def set_value(self, value):
        if self.text is not None:
            self.text.setPlainText("" if value is None else json.dumps(
                value, indent=2, sort_keys=True))
        elif isinstance(self.param, cal_params.FieldsParam):
            fields = self.param.get_fields(value)
            for name, le in self.les.items():
                le.setText(_format_number(fields.get(name)))
        else:
            self.les[None].setText(_format_number(value))

    def value(self, old_value):
        """Parse the edited value. Raises ValueError"""
        if isinstance(self.param, cal_params.FieldsParam):
            fields = {}
            for name, label, type_ in self.param.fields:
                s = self.les[name].text().strip()
                try:
                    fields[name] = type_(float(s)) if type_ is int else type_(s)
                except ValueError:
                    raise ValueError("%s: can't parse '%s'" % (label, s))
            return self.param.set_fields(old_value, fields)
        s = self.les[None].text().strip()
        try:
            return self.param.parse(s)
        except ValueError as e:
            if not s:
                raise ValueError("%s: value required" % self.param.title)
            raise ValueError("%s: %s" % (self.param.title, e))


class CalibrationTab(ArgusTab):
    """
    Every calibration parameter with its nominal (microscope.j5), calibrated
    (calibration.j5) and effective (in use) value. Select one to edit it
    """
    storeChanged = pyqtSignal()

    COL_PARAM, COL_SCOPE, COL_EFFECTIVE, COL_STATUS, COL_NOMINAL = range(5)

    def _initUI(self):
        self.rows = []
        self.row = None
        self.value_dirty = False
        self.extras_dirty = False
        self.notes_dirty = False
        self.editor = None
        self.extra_cbs = {}

        layout = QVBoxLayout()

        buttons = QHBoxLayout()
        self.run_pb = QPushButton("Run calibration…")
        self.run_pb.setToolTip("Go to the Calibrate tab (expert view)")
        self.run_pb.clicked.connect(lambda: self.ac.mw.show_calibrate_tab())
        self.reload_pb = QPushButton("Reload")
        self.reload_pb.setToolTip("Reload calibration files from disk")
        self.reload_pb.clicked.connect(self._reload_files)
        self.import_pb = QPushButton("Import…")
        self.import_pb.clicked.connect(self._import)
        self.export_pb = QPushButton("Export…")
        self.export_pb.clicked.connect(self._export)
        self.folder_pb = QPushButton("Open folder")
        self.folder_pb.clicked.connect(self._open_folder)
        for w in (self.run_pb, self.reload_pb, self.import_pb, self.export_pb,
                  self.folder_pb):
            buttons.addWidget(w)
        buttons.addStretch()
        layout.addLayout(buttons)

        self.paths_l = QLabel("")
        self.paths_l.setWordWrap(True)
        self.paths_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.paths_l)

        splitter = QSplitter(Qt.Horizontal)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(
            ["Parameter", "Applies to", "Effective", "Status", "Nominal"])
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        splitter.addWidget(self.tree)

        splitter.addWidget(self._detail_widget())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([700, 380])
        layout.addWidget(splitter, 1)

        self.setLayout(layout)

    def _detail_widget(self):
        detail = QWidget()
        layout = QVBoxLayout()

        self.title_l = QLabel("Select a parameter")
        font = self.title_l.font()
        font.setBold(True)
        self.title_l.setFont(font)
        layout.addWidget(self.title_l)
        self.help_l = QLabel("")
        self.help_l.setWordWrap(True)
        layout.addWidget(self.help_l)

        form = QFormLayout()
        self.scope_l = QLabel("")
        form.addRow("Applies to", self.scope_l)
        self.status_l = QLabel("")
        form.addRow("Status", self.status_l)
        self.nominal_l = QLabel("")
        self.nominal_l.setToolTip("microscope.j5 / built in value, used "
                                  "when there is no enabled calibration")
        form.addRow("Nominal", self.nominal_l)
        self.effective_l = QLabel("")
        self.effective_l.setToolTip("Value the system is using now")
        form.addRow("Effective", self.effective_l)

        self.editor_holder = QVBoxLayout()
        self.editor_holder.setContentsMargins(0, 0, 0, 0)
        holder = QWidget()
        holder.setLayout(self.editor_holder)
        form.addRow("Calibrated value", holder)

        self.extras_holder = QVBoxLayout()
        self.extras_holder.setContentsMargins(0, 0, 0, 0)
        holder = QWidget()
        holder.setLayout(self.extras_holder)
        form.addRow("", holder)

        self.enabled_cb = QCheckBox("Use calibrated value")
        self.enabled_cb.setToolTip(
            "Unchecked: keep the value but use nominal instead")
        self.enabled_cb.clicked.connect(self._enabled_clicked)
        form.addRow("", self.enabled_cb)

        self.notes_le = QLineEdit()
        self.notes_le.textEdited.connect(self._notes_edited)
        form.addRow("Notes", self.notes_le)

        self.stats_l = QLabel("")
        form.addRow("Uncertainty", self.stats_l)
        self.measured_l = QLabel("")
        form.addRow("Measured", self.measured_l)
        self.source_l = QLabel("")
        self.source_l.setWordWrap(True)
        form.addRow("Source", self.source_l)
        self.file_l = QLabel("")
        self.file_l.setWordWrap(True)
        self.file_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
        form.addRow("File", self.file_l)
        layout.addLayout(form)

        self.restart_l = QLabel("")
        self.restart_l.setWordWrap(True)
        self.restart_l.setStyleSheet("color: #b05000")
        layout.addWidget(self.restart_l)

        buttons = QHBoxLayout()
        self.save_pb = QPushButton("Save")
        self.save_pb.clicked.connect(self._save)
        self.discard_pb = QPushButton("Discard edits")
        self.discard_pb.clicked.connect(self._discard)
        self.remove_pb = QPushButton("Remove calibration")
        self.remove_pb.setToolTip(
            "Delete the user value: falls back to factory, then nominal")
        self.remove_pb.clicked.connect(self._remove)
        for w in (self.save_pb, self.discard_pb, self.remove_pb):
            buttons.addWidget(w)
        buttons.addStretch()
        layout.addLayout(buttons)
        layout.addStretch()

        detail.setLayout(layout)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(detail)
        return scroll

    def _post_ui_init(self):
        # Store can be changed from any thread (ex: scripts)
        self.storeChanged.connect(self.reload_table)
        self._store().subscribe(lambda _store, _keys: self.storeChanged.emit())
        # Effective values depend on objectives (names, scalars, settle)
        self.ac.objectiveChanged.connect(lambda _config: self.reload_table())
        self.ac.imageGeometryChanged.connect(self.reload_table)
        self.reload_table()

    def _store(self):
        return self.ac.microscope.cal_store

    """
    Tree
    """

    def reload_table(self):
        store = self._store()
        self.paths_l.setText(
            "Calibrated values override nominal values from microscope.j5. "
            "Saved to %s" % store.path)
        self.paths_l.setToolTip("Factory calibration: %s" %
                                (store.factory_path or "none"))
        keep = _row_ident(self.row) if self.row else None
        self.rows = cal_params.rows(self.ac.microscope)

        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            select = None
            for group in cal_params.GROUPS:
                group_rows = [r for r in self.rows if r.param.group == group]
                if not group_rows:
                    continue
                group_item = QTreeWidgetItem([group])
                font = group_item.font(0)
                font.setBold(True)
                group_item.setFont(0, font)
                self.tree.addTopLevelItem(group_item)
                params = []
                for row in group_rows:
                    if row.param not in params:
                        params.append(row.param)
                for param in params:
                    param_rows = [r for r in group_rows if r.param is param]
                    if len(param_rows) == 1:
                        item = self._row_item(param_rows[0], param.title,
                                              param_rows[0].scope_label())
                        group_item.addChild(item)
                    else:
                        per = param.scope_field or "scope"
                        item = QTreeWidgetItem([param.title, "per " + per])
                        group_item.addChild(item)
                        for row in param_rows:
                            item.addChild(
                                self._row_item(row, row.scope_label(), ""))
            self.tree.expandAll()
            for i in range(self.tree.columnCount()):
                self.tree.resizeColumnToContents(i)

            if keep:
                it = self._find_item(keep)
                if it is not None:
                    select = it
            if select is not None:
                self.tree.setCurrentItem(select)
        finally:
            self.tree.blockSignals(False)
        self._selection_changed()

    def _row_item(self, row, label, scope):
        param = row.param
        effective = param.format_unit(row.effective())
        for name, label_, _choices in param.extras:
            v = row.extra(name)
            if v is not None:
                effective += ", %s %s" % (label_.lower(),
                                          "%+d" % v if v else "off")
        status = row.status()
        item = QTreeWidgetItem([
            label, scope, effective, status,
            param.format_unit(row.nominal())
        ])
        item.setData(0, Qt.UserRole, self.rows.index(row))
        brush = _status_brush(status)
        if brush is not None:
            item.setForeground(self.COL_STATUS, brush)
        if row.user_entry is not None and row.user_entry.needs_restart:
            item.setToolTip(self.COL_STATUS, "Takes effect after restart")
        return item

    def _find_item(self, ident):
        stack = [
            self.tree.topLevelItem(i)
            for i in range(self.tree.topLevelItemCount())
        ]
        while stack:
            item = stack.pop()
            index = item.data(0, Qt.UserRole)
            if index is not None and _row_ident(self.rows[index]) == ident:
                return item
            stack.extend(item.child(i) for i in range(item.childCount()))
        return None

    def _selected_row(self):
        items = self.tree.selectedItems()
        if not items:
            return None
        index = items[0].data(0, Qt.UserRole)
        if index is None:
            return None
        return self.rows[index]

    def _selection_changed(self):
        self._show_row(self._selected_row())

    """
    Detail panel
    """

    def _dirty(self):
        return self.value_dirty or self.extras_dirty or self.notes_dirty

    def _clear_dirty(self):
        self.value_dirty = False
        self.extras_dirty = False
        self.notes_dirty = False

    def _show_row(self, row):
        """Fill the detail panel. Keeps in progress edits to the same row"""
        same = (row is not None and self.row is not None
                and _row_ident(row) == _row_ident(self.row))
        keep_edits = same and self._dirty()
        self.row = row

        widgets = (self.save_pb, self.discard_pb, self.remove_pb,
                   self.enabled_cb, self.notes_le)
        if row is None:
            self.title_l.setText("Select a parameter")
            for label in (self.help_l, self.scope_l, self.status_l,
                          self.nominal_l, self.effective_l, self.stats_l,
                          self.measured_l, self.source_l, self.file_l,
                          self.restart_l):
                label.setText("")
            self._set_editor(None)
            for w in widgets:
                w.setEnabled(False)
            return

        param = row.param
        entry = row.entry
        self.title_l.setText(param.title)
        self.help_l.setText(param.help or param.key)
        self.help_l.setToolTip(param.key)
        self.scope_l.setText(row.scope_label())
        self.status_l.setText(row.status())
        self.nominal_l.setText(param.format_unit(row.nominal()) or "none")
        effective = row.effective()
        effective_s = param.format_unit(effective) or "none"
        describe = row.describe(effective)
        if describe:
            effective_s += "\n" + describe
        if row.inherits():
            effective_s += "\n(from the default)"
        self.effective_l.setText(effective_s)

        if entry is None:
            self.stats_l.setText("")
            self.measured_l.setText("")
            self.source_l.setText("")
            self.file_l.setText("")
        else:
            stats = []
            if entry.std is not None:
                stats.append("± %0.4g%s" % (entry.std, (" " + entry.unit)
                                            if entry.unit else ""))
            if entry.n is not None:
                stats.append("n = %u" % entry.n)
            self.stats_l.setText(", ".join(stats))
            measured = (entry.measured_at or "?")[:19].replace("T", " ")
            self.measured_l.setText(measured)
            self.measured_l.setToolTip("pyuscope %s" %
                                       (entry.pyuscope_version or "?"))
            source = entry.source or ""
            if row.user_entry is None:
                source = "factory calibration.j5" + (
                    ": " + source if source else "")
            self.source_l.setText(source)
            self.file_l.setText(entry.file or entry.extra.get(
                "dataset_file", ""))
        restart = []
        if param.needs_restart:
            restart.append("Changes take effect after restarting Argus.")
        if param.key == "optics.z_offset":
            restart.append("Enabled: Z moves by the offset difference "
                           "whenever the objective changes.")
        self.restart_l.setText(" ".join(restart))

        self.enabled_cb.setEnabled(entry is not None)
        self.enabled_cb.setChecked(entry is not None and entry.enabled)
        self.remove_pb.setEnabled(row.user_entry is not None)

        if not keep_edits:
            self._set_editor(row)
            self.notes_le.setText(entry.notes if entry else "")
            self._clear_dirty()
        editable = param.editable
        self.notes_le.setEnabled(entry is not None or editable)
        self._update_buttons()

    def _set_editor(self, row):
        if self.editor is not None:
            self.editor_holder.removeWidget(self.editor)
            # deleteLater() alone leaves it painted until the event loop runs
            self.editor.setParent(None)
            self.editor.deleteLater()
            self.editor = None
        while self.extras_holder.count():
            w = self.extras_holder.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self.extra_cbs = {}
        if row is None:
            return

        param = row.param
        self.editor = CalValueEditor(param)
        value = row.calibrated()
        # Nothing stored yet: start from what is in use
        if value is None and param.editable:
            value = row.effective() if row.inherits() else row.nominal()
        self.editor.set_value(value)
        self.editor.edited.connect(self._value_edited)
        self.editor_holder.addWidget(self.editor)

        for name, label, choices in param.extras:
            w = QWidget()
            layout = QHBoxLayout()
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(QLabel(label))
            cb = QComboBox()
            for value, text in choices:
                cb.addItem(text, value)
            current = row.extra(name)
            cb.setCurrentIndex(cb.findData(current) if current is not None
                               else -1)
            cb.activated.connect(self._extras_edited)
            layout.addWidget(cb)
            layout.addStretch()
            w.setLayout(layout)
            self.extras_holder.addWidget(w)
            self.extra_cbs[name] = cb

    def _value_edited(self):
        self.value_dirty = True
        self._update_buttons()

    def _extras_edited(self, _index=None):
        self.extras_dirty = True
        self._update_buttons()

    def _notes_edited(self, _text=None):
        self.notes_dirty = True
        self._update_buttons()

    def _update_buttons(self):
        dirty = self._dirty()
        self.save_pb.setEnabled(dirty)
        self.discard_pb.setEnabled(dirty)

    def _save(self):
        row = self.row
        if row is None:
            return
        try:
            value = None
            if self.value_dirty and row.param.editable:
                value = self.editor.value(row.calibrated())
            extras = {}
            if self.extras_dirty:
                for name, cb in self.extra_cbs.items():
                    if cb.currentIndex() >= 0:
                        extras[name] = cb.currentData()
            notes = self.notes_le.text() if self.notes_dirty else None
        except ValueError as e:
            QMessageBox.warning(self, "Calibration", str(e))
            return
        if row.entry is None and not row.param.editable:
            return
        try:
            cal_params.set_value(self._store(),
                                 row,
                                 value=value,
                                 extras=extras,
                                 notes=notes)
        except Exception as e:
            traceback.print_exc()
            QMessageBox.warning(self, "Calibration", "Save failed: %s" % e)
            return
        self.ac.log("Calibration: set %s (%s)" %
                    (row.param.title, row.scope_label()))
        if row.param.needs_restart:
            self.ac.log("Calibration: restart Argus to apply %s" %
                        row.param.title)
        self._clear_dirty()
        # Store notification reloads the tree
        self.reload_table()

    def _discard(self):
        self._clear_dirty()
        self._show_row(self.row)

    def _enabled_clicked(self, checked):
        row = self.row
        if row is None or row.entry is None:
            return
        cal_params.set_enabled(self._store(), row, checked)
        self.ac.log("Calibration: %s %s (%s)" %
                    ("enabled" if checked else "disabled", row.param.title,
                     row.scope_label()))

    def _remove(self):
        row = self.row
        if row is None or row.user_entry is None:
            return
        if row.factory_entry:
            fallback = "factory value"
        elif (row.scope and row.param.inherits_default and self._store().get(
                row.key, {}) is not None):
            fallback = "default (%s)" % row.param.unscoped_label
        else:
            fallback = "nominal value"
        ans = QMessageBox.question(
            self, "Remove calibration",
            "Remove the calibrated %s (%s)?\n\nThe %s will be used instead." %
            (row.param.title, row.scope_label(), fallback),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans != QMessageBox.Yes:
            return
        self._clear_dirty()
        cal_params.remove_user(self._store(), row)
        self.ac.log("Calibration: removed %s (%s)" %
                    (row.param.title, row.scope_label()))

    """
    Files
    """

    def _reload_files(self):
        store = self._store()
        store.load()
        store.migrate_crop_pixels()
        store._notify([e.key for e in store.entries()])

    def _open_folder(self):
        d = self._store().dir
        if not d:
            return
        os.makedirs(d, exist_ok=True)
        subprocess.Popen(["xdg-open", d])

    def _export(self):
        fn, _f = QFileDialog.getSaveFileName(self, "Export calibration",
                                             "calibration.j5",
                                             "JSON (*.j5 *.json)")
        if not fn:
            return
        writej(fn, readj(self._store().path) if os.path.exists(self._store().path)
               else {"schema_version": 1, "entries": []})

    def _import(self):
        fn, _f = QFileDialog.getOpenFileName(self, "Import calibration", "",
                                             "JSON (*.j5 *.json)")
        if not fn:
            return
        j = readj(fn)
        store = self._store()
        for ej in j.get("entries") or []:
            store.set(CalEntry.from_j(ej), notify=False)
        store.save()
        store._notify([e.get("key") for e in j.get("entries") or []])


class OpticsTab(ArgusTab):
    """
    Magnification scalar and the resulting per objective image scale
    """
    storeChanged = pyqtSignal()

    COLUMNS = ("Objective", "Magnification", "NA", "um / pixel",
               "Field of view (mm)", "Settle (s)", "Parfocal Z (mm)")

    def _initUI(self):
        layout = QVBoxLayout()

        def magnification_gb():
            layout = QGridLayout()
            layout.addWidget(QLabel("Global magnification scalar"), 0, 0)
            self.global_scalar_le = QLineEdit()
            self.global_scalar_le.setPlaceholderText("1.0")
            self.global_scalar_le.setMaximumWidth(120)
            self.global_scalar_le.returnPressed.connect(
                self.global_scalar_apply)
            layout.addWidget(self.global_scalar_le, 0, 1)
            apply_pb = QPushButton("Apply")
            apply_pb.clicked.connect(self.global_scalar_apply)
            layout.addWidget(apply_pb, 0, 2)
            reset_pb = QPushButton("Reset")
            reset_pb.setToolTip("No correction (1.0)")
            reset_pb.clicked.connect(self.global_scalar_reset)
            layout.addWidget(reset_pb, 0, 3)
            layout.setColumnStretch(4, 1)
            help_l = QLabel(
                "Multiplies every objective's magnification. Use for a "
                "barlow / relay lens change or to correct a systematic scale "
                "error. Saved per microscope serial number. Blank: 1.0")
            help_l.setWordWrap(True)
            layout.addWidget(help_l, 1, 0, 1, 5)
            gb = QGroupBox("Magnification")
            gb.setLayout(layout)
            return gb

        def scale_gb():
            layout = QFormLayout()
            self.um_raw_l = QLabel("")
            layout.addRow("Raw sensor pixel at 1x", self.um_raw_l)
            self.image_scalar_l = QLabel("")
            layout.addRow("Image scalar (microscope.j5)", self.image_scalar_l)
            self.final_wh_l = QLabel("")
            layout.addRow("Final image size", self.final_wh_l)
            gb = QGroupBox("Image scale")
            gb.setLayout(layout)
            return gb

        def objectives_gb():
            layout = QVBoxLayout()
            self.objectives_table = QTableWidget(0, len(self.COLUMNS))
            self.objectives_table.setHorizontalHeaderLabels(self.COLUMNS)
            self.objectives_table.setEditTriggers(
                QAbstractItemView.NoEditTriggers)
            self.objectives_table.verticalHeader().setVisible(False)
            self.objectives_table.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeToContents)
            layout.addWidget(self.objectives_table)
            note = QLabel("um / pixel = raw sensor pixel at 1x / (objective "
                          "magnification × global scalar × image scalar). "
                          "Edit calibrated values on the Calibration page.")
            note.setWordWrap(True)
            layout.addWidget(note)
            gb = QGroupBox("Objectives (effective, active in bold)")
            gb.setLayout(layout)
            return gb

        layout.addWidget(magnification_gb())
        layout.addWidget(scale_gb())
        layout.addWidget(objectives_gb())
        self.setLayout(layout)

    def _post_ui_init(self):
        self.storeChanged.connect(self.refresh)
        self.ac.microscope.cal_store.subscribe(
            lambda _store, _keys: self.storeChanged.emit())
        self.ac.objectiveChanged.connect(lambda _config: self.refresh())
        self.ac.imageGeometryChanged.connect(self.refresh)
        self.refresh()

    def _state(self):
        return self.ac.microscope.objective_state

    def global_scalar_apply(self):
        s = str(self.global_scalar_le.text()).strip()
        if not s:
            self._state().set_global_scalar(None)
            return
        try:
            val = float(s)
        except ValueError:
            self.ac.log("Failed to parse global magnification scalar")
            return
        if val <= 0:
            self.ac.log("Global magnification scalar must be > 0")
            return
        self._state().set_global_scalar(val)

    def global_scalar_reset(self):
        self.global_scalar_le.setText("")
        self._state().set_global_scalar(None)

    def refresh(self):
        state = self._state()
        usc = self.ac.usc
        store = self.ac.microscope.cal_store

        if not self.global_scalar_le.hasFocus():
            v = state.global_scalar
            self.global_scalar_le.setText("" if v is None else "%g" % v)

        try:
            um_raw = usc.optics.um_per_pixel_raw_1x()
        except Exception:
            um_raw = None
        if store.get("optics.um_per_pixel_raw_1x") is not None:
            where = "calibrated"
        else:
            where = "nominal, microscope.j5"
        if um_raw:
            raw_w, raw_h = usc.imager.raw_wh()
            self.um_raw_l.setText(
                "%s um/pix at %ux%u (%s um/pix native, %s)" %
                (_format_number(um_raw), raw_w, raw_h,
                 _format_number(usc.optics.um_per_pixel_native_1x()), where))
        else:
            self.um_raw_l.setText("unknown: objectives must specify x_view")
        self.image_scalar_l.setText("%g" % usc.imager.scalar())
        try:
            w, h = usc.imager.final_wh()
            self.final_wh_l.setText("%u x %u pixels (after crop and scalar)" %
                                    (w, h))
        except Exception as e:
            self.final_wh_l.setText(str(e))

        global_scalar = state.global_scalar or 1.0
        objectives = state.full_config()
        active = state.name()
        table = self.objectives_table
        table.setRowCount(len(objectives))
        for i, (name, obj) in enumerate(objectives.items()):
            mag = obj.get("magnification")
            if mag is None:
                mag_s = ""
            elif global_scalar != 1.0:
                mag_s = "%gX × %g = %gX" % (mag, global_scalar,
                                           mag * global_scalar)
            else:
                mag_s = "%gX" % mag
            z = store.get("optics.z_offset", {"objective": name},
                          include_disabled=True)
            if z is None:
                z_s = ""
            else:
                z_s = "%0.4f%s" % (z.value, "" if z.enabled else " (off)")
            cells = (
                name,
                mag_s,
                _format_number(obj.get("na")),
                "%0.4f%s" % (obj["um_per_pixel"], " (objective cal)"
                             if state.um_per_pixel_calibrated(name) else ""),
                "%0.3f x %0.3f" % (obj["x_view"], obj.get("y_view") or 0.0),
                "%0.3f" % obj["tsettle_motion"],
                z_s,
            )
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if name == active:
                    font = QFont(item.font())
                    font.setBold(True)
                    item.setFont(font)
                table.setItem(i, col, item)
