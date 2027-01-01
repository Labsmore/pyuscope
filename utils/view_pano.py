#!/usr/bin/env -S uv run
"""Explore a pyuscope tiled panorama without decoding the whole file."""

import argparse
from pathlib import Path
from PyQt5.QtWidgets import QApplication
from uscope.gui.panorama_viewer import PanoramaViewer

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Scan directory or panorama.tif")
    path = parser.parse_args().path
    if path.is_dir():
        choices = [path / engine / "panorama.tif"
                   for engine in ("", "pushbroom", "xystitch-grid")]
        found = [p for p in choices if p.is_file()]
        if len(found) != 1:
            parser.error("Specify a single panorama.tif file")
        path = found[0]
    app = QApplication([])
    window = PanoramaViewer(path)
    window.show()
    app.exec_()
