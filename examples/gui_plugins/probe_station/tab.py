"""
Probe sites tab: save named stage positions and move back to them
"""

from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAction,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from uscope.gui.widgets import ArgusTab

AXES = ("x", "y")


class ProbeSitesTab(ArgusTab):
    def __init__(self, ac, aname=None, parent=None):
        super().__init__(ac=ac, aname=aname, parent=parent)
        # [{"name": str, "x": float, "y": float}, ...]
        self.sites = []

    def _initUI(self):
        layout = QVBoxLayout()

        layout.addWidget(
            QLabel("Moves XY only: lift the probes before going to a site"))

        row = QHBoxLayout()
        row.addWidget(QLabel("Name"))
        self.name_le = QLineEdit()
        self.name_le.setPlaceholderText("ex: VDD pad")
        self.name_le.returnPressed.connect(self.add_current)
        row.addWidget(self.name_le)
        self.add_pb = QPushButton("Save current position")
        self.add_pb.clicked.connect(self.add_current)
        row.addWidget(self.add_pb)
        layout.addLayout(row)

        self.table = QTableWidget(0, 1 + len(AXES))
        self.table.setHorizontalHeaderLabels(
            ["Name"] + [axis.upper() for axis in AXES])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.Stretch)
        self.table.cellDoubleClicked.connect(
            lambda row, _col: self.go_to(row))
        layout.addWidget(self.table)

        row = QHBoxLayout()
        self.go_pb = QPushButton("Go to")
        self.go_pb.clicked.connect(lambda: self.go_to(self.selected_row()))
        row.addWidget(self.go_pb)
        self.remove_pb = QPushButton("Remove")
        self.remove_pb.clicked.connect(
            lambda: self.remove(self.selected_row()))
        row.addWidget(self.remove_pb)
        layout.addLayout(row)

        self.setLayout(layout)

    def create_menus(self, mw):
        self.save_site_action = QAction("Save probe site", mw)
        self.save_site_action.triggered.connect(self.add_current)
        mw.motionMenu.addAction(self.save_site_action)

    def selected_row(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        return rows[0].row()

    def refresh_table(self):
        self.table.setRowCount(len(self.sites))
        for row, site in enumerate(self.sites):
            self.table.setItem(row, 0, QTableWidgetItem(site["name"]))
            for col, axis in enumerate(AXES, 1):
                self.table.setItem(row, col,
                                   QTableWidgetItem("%0.3f" % site[axis]))

    def add_current(self):
        pos = self.ac.motion_thread.get_pos_cache()
        if not pos:
            self.ac.log("Probe sites: position unknown")
            return
        name = self.name_le.text().strip() or "Site %u" % (len(self.sites) +
                                                           1, )
        site = {"name": name}
        for axis in AXES:
            site[axis] = float(pos[axis])
        self.sites.append(site)
        self.name_le.clear()
        self.refresh_table()
        self.ac.log("Probe sites: saved %s at %s" %
                    (name, self.ac.usc.motion.format_positions(site_pos(site))))

    def go_to(self, row):
        if row is None or not 0 <= row < len(self.sites):
            return
        if not self.ac.is_idle():
            self.ac.log("Probe sites: busy, not moving")
            return
        site = self.sites[row]
        pos = site_pos(site)
        self.ac.log("Probe sites: go to %s at %s" %
                    (site["name"], self.ac.usc.motion.format_positions(pos)))
        self.ac.motion_thread.move_absolute(pos)

    def remove(self, row):
        if row is None or not 0 <= row < len(self.sites):
            return
        del self.sites[row]
        self.refresh_table()

    # Stage coordinates only make sense on the same microscope
    def _cache_sn_save(self, cachej):
        cachej["probe_sites"] = list(self.sites)

    def _cache_sn_load(self, cachej):
        self.sites = []
        for site in cachej.get("probe_sites", []):
            try:
                self.sites.append({
                    "name": str(site["name"]),
                    **{axis: float(site[axis])
                       for axis in AXES}
                })
            except (KeyError, TypeError, ValueError):
                self.ac.log("Probe sites: ignoring bad cached site %r" %
                            (site, ))
        self.refresh_table()


def site_pos(site):
    return {axis: site[axis] for axis in AXES}
