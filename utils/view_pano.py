#!/usr/bin/env -S uv run
"""Explore a pyuscope tiled panorama without decoding the whole file."""

import argparse
from pathlib import Path
from PyQt5.QtWidgets import QApplication
from uscope.gui.panorama_viewer import PanoramaViewer

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Pushbroom scan directory or panorama.tif")
    path = parser.parse_args().path
    app = QApplication([])
    window = PanoramaViewer(path / "pushbroom" / "panorama.tif"
                            if path.is_dir() else path)
    window.show()
    app.exec_()
