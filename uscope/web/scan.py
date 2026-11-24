"""
XY3P panorama scans started from the web API and the scan results on disk
"""

from uscope.imagep.summary import write_quick_pano
from uscope.scan_runner import ScanRunnerListener
from uscope.scan_util import index_scan_images
from uscope.snapshot import check_user_basename

import os
import threading
import time
import traceback
import zipfile

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".tif", ".tiff", ".png")
QUICK_PANO = os.path.join("summary", "quick_pano.jpg")


class ScanBusy(RuntimeError):
    pass


class ScanTracker(ScanRunnerListener):
    """
    Thread safe
    """

    def __init__(self, session):
        self.session = session
        self.lock = threading.Lock()
        # Between POST /scan and the scan starting (corner autofocus)
        self.starting = False
        self.autofocusing = False
        # {"id", "name"} of the running scan
        self.current = None
        # {"id", "result", "t"} of the last finished scan
        self.last = None
        self.quick_pano = False
        self.postprocessing = 0
        self.thread = None
        session.scan_runner.add_listener(self)

    def close(self):
        self.session.scan_runner.remove_listener(self)

    def is_busy(self):
        with self.lock:
            return self.starting or self.session.is_planner_running()

    def start_xy3p(self, name="scan", autofocus=False, quick_pano=False):
        """
        Validate and start an XY3P scan in the background
        Raises ValueError (bad request) or ScanBusy
        """
        check_user_basename(name)
        xy3p = self.session.xy3p
        with self.lock:
            if self.starting or self.session.is_planner_running():
                raise ScanBusy("A scan is already running")
            # Corners missing etc
            xy3p.make_hconfig(user_basename=name)
            self.starting = True
            self.autofocusing = bool(autofocus)
            self.quick_pano = bool(quick_pano)
            self.current = {"id": None, "name": name}
        self.thread = threading.Thread(target=self._go,
                                       args=(name, autofocus),
                                       name="web-scan-start",
                                       daemon=True)
        self.thread.start()

    def _go(self, name, autofocus):
        started = False
        try:
            started = self.session.xy3p.go(user_basename=name,
                                           autofocus=autofocus)
        except Exception as e:
            self.session.log(f"WARNING: scan failed to start: {e}")
            traceback.print_exc()
        finally:
            with self.lock:
                self.starting = False
                self.autofocusing = False
                if not started:
                    self.current = None
                    self.last = {
                        "id": None,
                        "name": name,
                        "result": "stopped" if started is False else "error",
                        "t": time.time(),
                    }

    def stop(self):
        self.session.microscope.stop()

    def pause(self):
        self.session.scan_runner.pause()

    def resume(self):
        self.session.scan_runner.unpause()

    def status(self):
        """
        state: idle, autofocusing, running, paused
        """
        scan_runner = self.session.scan_runner
        with self.lock:
            if self.autofocusing:
                state = "autofocusing"
            elif scan_runner.is_running():
                state = "paused" if scan_runner.is_paused() else "running"
            elif self.starting:
                state = "running"
            else:
                state = "idle"
            return {
                "state": state,
                "progress": scan_runner.progress_ts(),
                "current": dict(self.current) if self.current else None,
                "last": dict(self.last) if self.last else None,
                "postprocessing": self.postprocessing > 0,
            }

    """
    ScanRunnerListener (scan thread)
    """

    def scan_started(self, hconfig):
        with self.lock:
            self.current = {
                "id": os.path.basename(hconfig["out_dir"]),
                "name": hconfig.get("out_dir_config", {}).get("user_basename"),
            }

    def scan_done(self, hconfig, result):
        scan_id = os.path.basename(hconfig.get("out_dir", "")) or None
        with self.lock:
            self.last = {
                "id": scan_id,
                "name": (self.current or {}).get("name"),
                "result": result.get("result"),
                "t": time.time(),
            }
            self.current = None
            quick_pano = self.quick_pano and result.get(
                "result") == "ok" and not hconfig.get("dry")
            if quick_pano:
                self.postprocessing += 1
        if quick_pano:
            threading.Thread(target=self._quick_pano,
                             args=(hconfig["out_dir"], ),
                             name="web-quick-pano",
                             daemon=True).start()

    def _quick_pano(self, out_dir):
        try:
            self.session.log(f"Quick pano: {out_dir}")
            write_quick_pano(index_scan_images(out_dir))
        except Exception as e:
            self.session.log(f"WARNING: quick pano failed: {e}")
            traceback.print_exc()
        finally:
            with self.lock:
                self.postprocessing -= 1

    def make_quick_pano(self, out_dir):
        """
        Write the quick pano of a finished scan. Blocking
        Raises ScanBusy if it is the running scan, ValueError if it fails
        """
        scan_id = os.path.basename(out_dir)
        with self.lock:
            if self.current and self.current.get("id") == scan_id:
                raise ScanBusy(f"Scan {scan_id} is running")
            self.postprocessing += 1
        try:
            self.session.log(f"Quick pano: {out_dir}")
            write_quick_pano(index_scan_images(out_dir))
        except Exception as e:
            self.session.log(f"WARNING: quick pano failed: {e}")
            raise ValueError(f"Quick pano failed: {e}")
        finally:
            with self.lock:
                self.postprocessing -= 1


"""
Results on disk
"""


def check_entry_name(name):
    """
    A file / directory name a client passed back. Raises ValueError
    """
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise ValueError(f"Invalid name {name!r}")


def list_scans(scan_dir, limit=None):
    """
    Newest first
    """
    ret = []
    if not os.path.isdir(scan_dir):
        return ret
    for entry in os.scandir(scan_dir):
        if not entry.is_dir():
            continue
        ret.append(scan_info(scan_dir, entry.name, st=entry.stat()))
    ret.sort(key=lambda x: x["mtime"], reverse=True)
    if limit is not None:
        ret = ret[:limit]
    return ret


def scan_info(scan_dir, scan_id, st=None):
    """
    URLs are relative to the server root
    """
    path = os.path.join(scan_dir, scan_id)
    if st is None:
        st = os.stat(path)
    images = 0
    for fn in os.listdir(path):
        if os.path.splitext(fn)[1].lower() in IMAGE_EXTENSIONS:
            images += 1
    size = 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            try:
                size += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    quick_pano = os.path.exists(os.path.join(path, QUICK_PANO))
    return {
        "id": scan_id,
        "mtime": st.st_mtime,
        "images": images,
        "size": size,
        "quick_pano": quick_pano,
        "zip_url": f"api/v1/scans/{scan_id}.zip",
        "quick_pano_url":
        f"api/v1/scans/{scan_id}/quick_pano" if quick_pano else None,
    }


def scan_path(scan_dir, scan_id):
    """
    Raises ValueError on a bad id, FileNotFoundError if it doesn't exist
    """
    check_entry_name(scan_id)
    path = os.path.join(scan_dir, scan_id)
    if not os.path.isdir(path):
        raise FileNotFoundError(f"No scan {scan_id}")
    return path


class _ZipStream:
    """
    Unseekable file zipfile writes into, drained by iter_zip()
    """

    def __init__(self):
        self.chunks = []

    def write(self, b):
        self.chunks.append(bytes(b))
        return len(b)

    def flush(self):
        pass

    def take(self):
        ret = b"".join(self.chunks)
        self.chunks = []
        return ret


def iter_zip(path, arcbase, chunk_size=1 << 20):
    """
    Stream a directory as a zip file (bytes chunks) without a temp file
    Stored, not compressed: scan images are already compressed
    """
    stream = _ZipStream()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as zf:
        for root, dirs, files in os.walk(path):
            dirs.sort()
            for fn in sorted(files):
                src = os.path.join(root, fn)
                arcname = os.path.join(arcbase, os.path.relpath(src, path))
                zinfo = zipfile.ZipInfo.from_file(src, arcname)
                with open(src,
                          "rb") as fin, zf.open(zinfo,
                                                "w",
                                                force_zip64=zinfo.file_size
                                                > 0x7FFFFFFF) as fout:
                    while True:
                        buf = fin.read(chunk_size)
                        if not buf:
                            break
                        fout.write(buf)
                        yield stream.take()
                yield stream.take()
    yield stream.take()
