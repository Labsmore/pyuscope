from uscope.scan_runner import ScanRunnerListener

from PyQt5.QtCore import QObject, pyqtSignal


class QScanRunnerListener(QObject, ScanRunnerListener):
    """
    Delivers scan runner events to the GUI thread
    """
    scanStarted = pyqtSignal(dict)
    scanProgress = pyqtSignal(dict)
    scanDone = pyqtSignal(dict, dict)
    queueDone = pyqtSignal(list)

    def scan_started(self, hconfig):
        self.scanStarted.emit(hconfig)

    def scan_progress(self, state):
        self.scanProgress.emit(state)

    def scan_done(self, hconfig, result):
        self.scanDone.emit(hconfig, result)

    def queue_done(self, results):
        self.queueDone.emit(results)


class ScanService(QObject):
    """
    ac.scan: runs scan queues for any tab or script, independent of which
    tabs are loaded. GUI thread only
    Tabs follow runningChanged / listener signals for their own UI
    """
    # True when a queue starts, False when it finishes
    runningChanged = pyqtSignal(bool)

    def __init__(self, ac):
        super().__init__()
        self.ac = ac
        # Settings supplied by whichever tab owns them
        # () => bool: stop the queue at the first failed scan (Batch)
        self.abort_on_failure = lambda: False
        # () => bool: post-process (stitch) completed scans (scan options)
        self.post_process_enabled = lambda: False
        # () => pconfig["ipp"] for a manual stitch, None if no scan options
        self.post_process_ippj = None
        # [() => list of str]: "Start scan?" confirmation lines (ex: stacking)
        self.settings_summaries = []
        # Where scans are set up (Panorama tab), None if not loaded:
        # active_planner_widget(), set_xy2p_corners(), set_xy3p_corners(),
        # planner_widget_xy2p / planner_widget_xy3p
        self.planner = None
        self.listener = QScanRunnerListener()
        self.listener.scanProgress.connect(self._scan_progress)
        self.listener.scanDone.connect(self._scan_done)
        self.listener.queueDone.connect(self._queue_done)
        self.ac.scan_runner.add_listener(self.listener)

    def is_running(self):
        return self.ac.scan_runner.is_running()

    def run(self, hconfigs):
        """
        hconfig["pconfig"]: planner config
        hconfig["callback_done"]: callback
        hconfig["out_dir_config"]: out_dir_config
        """
        hconfigs = list(hconfigs)
        if not hconfigs:
            return
        if not self.ac.is_idle():
            return

        self.runningChanged.emit(True)
        self.ac.control_scroll.enable_user_controls(False)
        try:
            self.ac.scan_runner.run(hconfigs,
                                    dry=False,
                                    abort_on_failure=self.abort_on_failure())
        except:
            self._queue_done([])
            raise

    def _scan_progress(self, state):
        if state["type"] == "image":
            self.ac.log('Captured: %s' % (state["image_filename_rel"], ))
            progress = self.ac.scan_runner.progress_ts()
            if progress:
                self.ac.log('%s' % (progress["eta_message"], ))

    def _scan_done(self, hconfig, result):
        if result["result"] != "ok" or hconfig["dry"]:
            return
        if self.post_process_enabled():
            self.ac.stitch_add(hconfig["out_dir"],
                               hconfig["pconfig"].get("ipp", {}))

    def _queue_done(self, _results):
        self.runningChanged.emit(False)
        self.ac.control_scroll.enable_user_controls(True)
