"""Package a completed report directory under its original basename."""
import os
from pathlib import Path
import tarfile
from tempfile import NamedTemporaryFile


class ArchiveError(OSError):
    """The report was saved but its archive could not be refreshed."""


def archive_directory(directory):
    root = Path(directory).resolve()
    dest = root.with_name(root.name + '.tar.xz')
    try:
        # PNG captures already compress well. Favor the fastest XZ preset.
        with NamedTemporaryFile(dir=root.parent, delete=False) as tmp:
            path = Path(tmp.name)
        try:
            with tarfile.open(path, 'w:xz', preset=0, dereference=False) as tar:
                tar.add(root, arcname=root.name)
            os.replace(path, dest)
        finally:
            path.unlink(missing_ok=True)
    except Exception as exc:
        raise ArchiveError(f'Report saved. Could not update {dest}: {exc}') from exc
    return dest
