"""Package a completed report directory under its original basename."""
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
from tempfile import NamedTemporaryFile


class ArchiveError(OSError):
    """The report was saved but its archive could not be refreshed."""


def _package(root, path):
    # Large full-sensor runs consist mostly of compressed PNGs. Avoid
    # spending another acquisition cycle recompressing them on one core.
    xz = shutil.which("xz")
    if not xz:
        with tarfile.open(path, 'w:xz', preset=0, dereference=False) as tar:
            tar.add(root, arcname=root.name)
        return
    cmd = [xz, "-c", "-T4", "--lzma2=preset=0,dict=64KiB,nice=8,depth=4"]
    env = {k: v for k, v in os.environ.items()
           if k not in ("XZ_DEFAULTS", "XZ_OPT")}
    with path.open("wb") as out, subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=out, env=env) as proc:
        with proc.stdin as stream, tarfile.open(fileobj=stream, mode="w|",
                                               dereference=False) as tar:
            tar.add(root, arcname=root.name)
        if proc.wait():
            raise ArchiveError(f"xz exited with code {proc.returncode}")


def archive_directory(directory):
    root = Path(directory).resolve()
    dest = root.with_name(root.name + '.tar.xz')
    try:
        # Full-sensor PNGs barely shrink in the tarball. Preserve space
        # for the parent calibration report and settings when packaging.
        png_bytes = sum(p.stat().st_size for p in root.rglob('*.png')
                        if not p.is_symlink() and p.is_file())
        free = shutil.disk_usage(root.parent).free
        if png_bytes and free < png_bytes + 1024**3:
            raise OSError("Insufficient space for a second copy of the PNGs "
                          "while keeping 1 GiB free")
        # PNG captures already compress well. Favor the fastest XZ preset.
        with NamedTemporaryFile(dir=root.parent, delete=False) as tmp:
            path = Path(tmp.name)
        try:
            _package(root, path)
            os.replace(path, dest)
        finally:
            path.unlink(missing_ok=True)
    except Exception as exc:
        raise ArchiveError(f'Report saved. Could not update {dest}: {exc}') from exc
    return dest
