#!/usr/bin/env -S uv run
"""
Log file plumbing: GUI log and console log (stdout + stderr) files
"""

import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

from uscope import app_log

REPO_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", ".."))

TS_RE = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}"
# Log file name timestamp
FN_TS_RE = r"\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d"


def child_env(data_dir=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = REPO_DIR
    if data_dir:
        env["PYUSCOPE_DATA_DIR"] = data_dir
    return env


class AppLogTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pyuscope-test-app-log-")
        self.fn = os.path.join(self.tmp, "log.txt")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def log_files(self, data_dir=None):
        return sorted(
            glob.glob(os.path.join(data_dir or self.tmp, "log", "*.txt")))

    def read(self, fn):
        with open(fn) as f:
            return f.read()

    def run_child(self, code, check=True):
        """
        Run code in a fresh interpreter (console capture swaps fds 1 / 2)
        DATA_DIR is defined for it
        """
        code = "DATA_DIR = %r\n" % (self.tmp, ) + textwrap.dedent(code)
        out = subprocess.run([sys.executable, "-c", code],
                             cwd=REPO_DIR,
                             env=child_env(),
                             capture_output=True,
                             text=True,
                             timeout=60)
        if check:
            self.assertEqual(out.returncode, 0, out.stderr)
        return out


class TestAppLog(AppLogTestCase):
    def test_gui_log(self):
        log = app_log.AppLog(self.fn)
        log.write_log("a")
        log.write_log("b\nc\n")
        log.close()
        self.assertEqual(self.read(self.fn), "ab\nc\n")

    def test_log_fn(self):
        fn = app_log.log_fn(self.tmp, "lip-m2", "script")
        self.assertEqual(os.path.dirname(fn), os.path.join(self.tmp, "log"))
        self.assertTrue(os.path.isdir(os.path.dirname(fn)))
        self.assertRegex(os.path.basename(fn),
                         "^" + FN_TS_RE + "_lip-m2_script.txt$")
        self.assertRegex(os.path.basename(app_log.log_fn(self.tmp)),
                         "^" + FN_TS_RE + ".txt$")
        # Same timestamp for all files from this process
        self.assertEqual(
            os.path.basename(app_log.log_fn(self.tmp))[:-4],
            os.path.basename(fn).split("_")[0])

    def test_gui_log_named(self):
        log = app_log.open_gui_log(self.tmp, "lip-m2")
        log.close()
        self.assertRegex(os.path.basename(log.fn),
                         "^" + FN_TS_RE + "_lip-m2.txt$")


class TestConsole(AppLogTestCase):
    def test_console_capture(self):
        """Python, native and child process output, terminal unchanged"""
        out = self.run_child("""
            import os, subprocess, sys, threading
            from uscope import app_log
            app_log.install(DATA_DIR)
            print("python stdout")
            print("python stderr", file=sys.stderr)
            sys.stdout.flush()
            os.write(1, b"native stdout\\n")
            os.write(2, b"native stderr\\n")
            subprocess.run(["sh", "-c", "echo child stdout; echo child stderr >&2"])
            def crash():
                raise RuntimeError("thread crash")
            t = threading.Thread(target=crash)
            t.start()
            t.join()
            print("partial", end="")
            app_log.uninstall()
            print("after uninstall")
        """)
        for s in ("python stdout", "native stdout", "child stdout",
                  "after uninstall"):
            self.assertIn(s, out.stdout)
        for s in ("python stderr", "native stderr", "child stderr",
                  "RuntimeError: thread crash"):
            self.assertIn(s, out.stderr)
        self.assertNotIn("stdout: ", out.stdout)
        self.assertNotIn("stderr: ", out.stderr)

        fns = self.log_files()
        self.assertEqual(len(fns), 1, fns)
        self.assertRegex(os.path.basename(fns[0]),
                         "^" + FN_TS_RE + "_console.txt$")
        content = self.read(fns[0])
        for tag, s in (("stdout", "python stdout"), ("stderr", "python stderr"),
                       ("stdout", "native stdout"), ("stderr", "native stderr"),
                       ("stdout", "child stdout"), ("stderr", "child stderr"),
                       ("stderr", "RuntimeError: thread crash"),
                       ("stdout", "partial")):
            self.assertRegex(content, "%s %s: %s\n" % (TS_RE, tag, s))
        self.assertNotIn("after uninstall", content)

    def test_segfault(self):
        """faulthandler dump is logged even though the app died"""
        out = self.run_child("""
            import faulthandler
            from uscope import app_log
            app_log.install(DATA_DIR)
            print("before crash", flush=True)
            faulthandler._sigsegv()
        """,
                             check=False)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("Fatal Python error", out.stderr)
        content = self.read(self.log_files()[0])
        self.assertRegex(content, TS_RE + " stdout: before crash\n")
        self.assertRegex(content, TS_RE + " stderr: Fatal Python error")

    def test_rename(self):
        """Console and GUI logs pick up the microscope name"""
        self.run_child("""
            from uscope import app_log
            app_log.install(DATA_DIR, tag="headless")
            print("before")
            gui = app_log.open_gui_log(DATA_DIR)
            gui.write_log("gui only\\n")
            app_log.set_microscope_name("lip-m2")
            # Only the first microscope renames
            app_log.set_microscope_name("other")
            print("after")
            gui.close()
            app_log.uninstall()
        """)
        fns = [os.path.basename(fn) for fn in self.log_files()]
        self.assertEqual(len(fns), 2, fns)
        console = [fn for fn in fns if fn.endswith("_console.txt")]
        gui = [fn for fn in fns if not fn.endswith("_console.txt")]
        self.assertRegex(console[0],
                         "^" + FN_TS_RE + "_lip-m2_headless_console.txt$")
        self.assertRegex(gui[0], "^" + FN_TS_RE + "_lip-m2.txt$")
        content = self.read(os.path.join(self.tmp, "log", console[0]))
        self.assertRegex(content, TS_RE + " stdout: before\n")
        self.assertRegex(content, TS_RE + " stdout: after\n")
        self.assertNotIn("gui only", content)
        self.assertEqual(self.read(os.path.join(self.tmp, "log", gui[0])),
                         "gui only\n")

    def test_rename_fail(self):
        out = self.run_child("""
            import os
            from uscope import app_log
            app_log.install(DATA_DIR)
            # Occupy the target name
            with open(app_log.log_fn(DATA_DIR, "lip-m2", "console"), "w") as f:
                f.write("someone else")
            app_log.set_microscope_name("lip-m2")
            print("still logging")
            app_log.uninstall()
        """)
        self.assertIn("WARNING: failed to rename log", out.stderr)
        fns = [
            fn for fn in self.log_files()
            if re.search("^" + FN_TS_RE + "_console.txt$",
                         os.path.basename(fn))
        ]
        self.assertEqual(len(fns), 1, self.log_files())
        content = self.read(fns[0])
        self.assertIn("WARNING: failed to rename log", content)
        self.assertIn("still logging", content)

    def test_no_clobber(self):
        out = self.run_child("""
            from uscope import app_log
            first = app_log.install(DATA_DIR).fn
            app_log.uninstall()
            # Same second, same app
            second = app_log.install(DATA_DIR).fn
            app_log.uninstall()
            print(first)
            print(second)
        """)
        first, second = out.stdout.split()
        self.assertNotEqual(first, second)
        self.assertEqual(self.log_files(), sorted([first, second]))

    def test_qt_message_handler(self):
        try:
            import PyQt5.QtCore  # noqa: F401
        except ImportError:
            self.skipTest("PyQt5 not available")
        self.run_child("""
            from PyQt5.QtCore import qWarning
            from uscope import app_log
            app_log.install(DATA_DIR)
            app_log.install_qt_message_handler()
            qWarning(b"qt says hi")
            app_log.uninstall()
        """)
        self.assertRegex(self.read(self.log_files()[0]),
                         TS_RE + " stderr: Qt warning: qt says hi")


class TestHeadless(unittest.TestCase):
    def test_headless_log(self):
        tmp = tempfile.mkdtemp(prefix="pyuscope-test-app-log-")
        try:
            script = os.path.join(REPO_DIR, "uscope", "script", "test",
                                  "test_exception.py")
            out = subprocess.run([
                sys.executable,
                os.path.join(REPO_DIR, "app", "headless.py"), "--microscope",
                "mock-grbl", "--imager", "mock", script
            ],
                                 cwd=REPO_DIR,
                                 env=child_env(os.path.join(tmp, "data")),
                                 capture_output=True,
                                 text=True,
                                 timeout=120)
            # Terminal output unchanged
            self.assertIn("Traceback", out.stderr)
            self.assertNotIn(" stderr: ", out.stderr)
            fns = glob.glob(
                os.path.join(tmp, "data", "log", "*_console.txt"))
            self.assertEqual(len(fns), 1, fns)
            self.assertRegex(
                os.path.basename(fns[0]),
                "^" + FN_TS_RE + "_mock-grbl_headless_console.txt$")
            with open(fns[0]) as f:
                content = f.read()
            self.assertRegex(content, TS_RE + " stderr: Traceback")
            self.assertRegex(content, TS_RE + " stdout: Script completed")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
