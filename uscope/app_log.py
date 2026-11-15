"""
Application log files, one pair per launch:
-GUI log: what the GUI log window shows
    data/log/<launch time>[_<microscope>][_<tag>].txt
    ex: data/log/2026-08-19T01-18-16_lip-m2.txt
-Console log: everything written to the terminal (stdout + stderr)
    data/log/<launch time>[_<microscope>][_<tag>]_console.txt
    ex: data/log/2026-08-19T01-18-16_lip-m2_console.txt
    Each line timestamped and prefixed with "stdout: " / "stderr: "

The microscope name isn't known until the config is resolved (possibly via
GRBL auto config), so the console log is opened without it and renamed
once known

The console log works at the file descriptor level: fds 1 and 2 are pipes
read by a tee child process (this file run as a script) that writes to the
terminal as before and to the log file. This captures native code
(ex: GStreamer warnings), child processes and faulthandler dumps
Being a separate process, it keeps draining after the app crashes
"""

import datetime
import faulthandler
import os
import select
import signal
import subprocess
import sys
import threading

# The ConsoleLog installed by install(), if any
_console_log = None
# Logs to rename once the microscope is known
_renamable = []
# Shared by all log files from this process so they can be matched up
_launch_ts = None

CONSOLE_TAG = "console"


def launch_ts():
    global _launch_ts

    if _launch_ts is None:
        _launch_ts = datetime.datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    return _launch_ts


def log_dir(data_dir, mkdir=True):
    ret = os.path.join(data_dir, "log")
    if mkdir:
        os.makedirs(ret, exist_ok=True)
    return ret


def log_fn(data_dir, microscope=None, tag=None, mkdir=True):
    """
    ex: log_fn("data", "lip-m2", "script")
    => data/log/2026-08-19T01-18-16_lip-m2_script.txt
    """
    parts = [launch_ts()]
    if microscope:
        parts.append(microscope.replace(os.sep, "-"))
    if tag:
        parts.append(tag)
    return os.path.join(log_dir(data_dir, mkdir=mkdir),
                        "_".join(parts) + ".txt")


def console_tag(tag):
    return "_".join(filter(None, (tag, CONSOLE_TAG)))


class AppLog:
    """
    GUI log file: text written as is
    """
    def __init__(self, fn, mode="w"):
        self.fn = fn
        self.fd = open(fn, mode)
        self.lock = threading.Lock()

    def rename(self, fn):
        """Move the (open) log file. Writes continue to the same file"""
        with self.lock:
            if os.path.exists(fn):
                raise FileExistsError(fn)
            os.replace(self.fn, fn)
            self.fn = fn

    def write_log(self, s):
        with self.lock:
            self.fd.write(s)
            self.fd.flush()

    def close(self):
        with self.lock:
            self.fd.close()


class ConsoleLog:
    """
    Redirects fds 1 and 2 through a tee child process into fn
    """
    def __init__(self, fn):
        self.fn = fn
        # Fails if it exists (see install())
        # Opened here so a rename can't race the tee opening it
        log_fd = os.open(fn, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND,
                         0o664)
        r_out, w_out = os.pipe()
        r_err, w_err = os.pipe()
        try:
            # Own session: ^C / terminal hangup go to the app, not the tee
            self.proc = subprocess.Popen(
                # -I: uscope/ modules must not shadow the stdlib
                [sys.executable, "-I", __file__,
                 str(log_fd), str(r_out), str(r_err)],
                pass_fds=(log_fd, r_out, r_err),
                stdin=subprocess.DEVNULL,
                start_new_session=True)
        finally:
            os.close(log_fd)
            os.close(r_out)
            os.close(r_err)
        self._flush_std()
        # Restored by close()
        self.saved_fds = (os.dup(1), os.dup(2))
        os.dup2(w_out, 1)
        os.dup2(w_err, 2)
        os.close(w_out)
        os.close(w_err)

    def _flush_std(self):
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except Exception:
                pass

    def rename(self, fn):
        """Move the log file. The tee keeps writing to the same file"""
        if os.path.exists(fn):
            raise FileExistsError(fn)
        os.replace(self.fn, fn)
        self.fn = fn

    def close(self, timeout=3.0):
        """
        Restore the terminal and wait for the tee to finish
        Child processes still holding the pipes keep the tee running
        """
        self._flush_std()
        os.dup2(self.saved_fds[0], 1)
        os.dup2(self.saved_fds[1], 2)
        for fd in self.saved_fds:
            os.close(fd)
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass


def get():
    return _console_log


def install(data_dir, tag=None):
    """
    Start the console log in data_dir/log and enable faulthandler
    tag: distinguishes apps that may run at the same time (ex: "headless")
    Returns the ConsoleLog
    """
    global _console_log

    assert _console_log is None, "console log already installed"
    try:
        log = ConsoleLog(log_fn(data_dir, tag=console_tag(tag)))
    except FileExistsError:
        # Another launch of the same app in the same second
        tag = "_".join(filter(None, (tag, "pid%u" % os.getpid())))
        log = ConsoleLog(log_fn(data_dir, tag=console_tag(tag)))
    log.data_dir = data_dir
    log.tag = console_tag(tag)
    log.microscope = None
    _console_log = log
    _renamable.append(log)
    # Block buffered when not a terminal: lines would be lost on a crash
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except Exception:
            pass
    # Fatal signals (ex: segfault in native code): Python stacks to stderr
    faulthandler.enable(all_threads=True)
    return log


def open_gui_log(data_dir, microscope=None, tag=None):
    """
    Open the GUI log for this launch
    Renamed along with the console log if the microscope isn't known yet
    """
    log = AppLog(log_fn(data_dir, microscope=microscope, tag=tag))
    log.data_dir = data_dir
    log.tag = tag
    log.microscope = microscope
    if not microscope:
        _renamable.append(log)
    return log


def uninstall():
    global _console_log

    if _console_log is None:
        return
    if faulthandler.is_enabled():
        faulthandler.disable()
    _console_log.close()
    if _console_log in _renamable:
        _renamable.remove(_console_log)
    _console_log = None


def set_microscope_name(name):
    """
    Add the microscope name to the open log file names
    Only the first call renames: later microscopes in the same process are ignored
    """
    if not name:
        return
    for log in list(_renamable):
        if log.data_dir is None or log.microscope:
            continue
        log.microscope = name
        fn = log_fn(log.data_dir, microscope=name, tag=log.tag)
        try:
            log.rename(fn)
        except Exception as e:
            print("WARNING: failed to rename log %s => %s: %s" %
                  (log.fn, fn, e),
                  file=sys.stderr)


def install_qt_message_handler():
    """
    Label Qt warnings in the console log
    """
    from PyQt5.QtCore import qInstallMessageHandler, QtMsgType

    names = {
        QtMsgType.QtDebugMsg: "debug",
        QtMsgType.QtInfoMsg: "info",
        QtMsgType.QtWarningMsg: "warning",
        QtMsgType.QtCriticalMsg: "critical",
        QtMsgType.QtFatalMsg: "fatal",
    }

    def handler(msg_type, _context, msg):
        try:
            sys.stderr.write("Qt %s: %s\n" %
                             (names.get(msg_type, msg_type), msg))
        except Exception:
            pass

    qInstallMessageHandler(handler)


"""
Tee child process
"""


def tee_main(log_fd, r_out, r_err):
    """
    Copy r_out => fd 1 and r_err => fd 2 unchanged, and both into log_fd
    Runs until both pipes close (every writer exited)
    Errors on one side (ex: terminal closed, disk full) don't stop the other
    """
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    streams = {r_out: (1, b"stdout"), r_err: (2, b"stderr")}
    # Partial line per pipe: the log only gets whole lines
    pending = {r_out: b"", r_err: b""}
    log = open(log_fd, "ab", buffering=0)

    def log_lines(fd, data, final=False):
        data = pending[fd] + data
        lines = data.split(b"\n")
        pending[fd] = b"" if final else lines.pop()
        out = b""
        prefix = ("%s " % datetime.datetime.now().isoformat(
            sep=" ", timespec="milliseconds")).encode() + streams[fd][1] + b": "
        for line in lines:
            if final and not line:
                continue
            out += prefix + line + b"\n"
        if out:
            try:
                log.write(out)
            except Exception:
                pass

    while streams:
        ready, _w, _x = select.select(list(streams), [], [])
        for fd in ready:
            try:
                data = os.read(fd, 65536)
            except OSError:
                data = b""
            if not data:
                log_lines(fd, b"", final=True)
                del streams[fd]
                continue
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(streams[fd][0], view):]
            except OSError:
                pass
            log_lines(fd, data)


if __name__ == "__main__":
    tee_main(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))
