from uscope import app_log

from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QTextEdit


class LogWidget(QTextEdit):
    """
    The application log (ac.log), also written to the GUI log file and the
    running scan's log
    Owned by ArgusCommon so it exists before any tab; a tab places it
    """
    def __init__(self, ac, parent=None):
        super().__init__(parent)
        self.ac = ac
        self.setReadOnly(True)
        # Styled by main.qss
        self.setObjectName("log_widget")
        # Terminal output goes to a separate console log (see app_log.install())
        self.app_log = app_log.open_gui_log(
            ac.microscope.usc.bc.get_data_dir(), ac.microscope.name)

    def write(self, s='', newline=True):
        # This is a "high risk" way for non main thread things to modify GUI
        self.ac.check_thread_safety()

        s = str(s)
        if newline:
            s += '\n'

        c = self.textCursor()
        c.clearSelection()
        c.movePosition(QTextCursor.End)
        c.insertText(s)
        self.setTextCursor(c)

        self.app_log.write_log(s)
        if self.ac.scan_runner:
            self.ac.scan_runner.scan_log_write(s)
