"""View the JPEG-tiled pyramid emitted by imagep.pushbroom_stitch."""

from collections import OrderedDict
import math
from pathlib import Path

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QPainter, QPixmap
from PyQt5.QtWidgets import QWidget


class PanoramaViewer(QWidget):
    def __init__(self, path, parent=None):
        import tifffile

        super().__init__(parent, Qt.Window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        folder = Path(path).parent
        self.setWindowTitle(f"{folder.parent.name} — {folder.name}")
        self.resize(1100, 850)
        self.tif = tifffile.TiffFile(path)
        self.cache = OrderedDict()
        self.drag = None
        self.fitted = True
        try:
            self.pages = [level.pages[0] for level in self.tif.series[0].levels]
            for p in self.pages:
                if (not p.is_tiled or p.compression != 7 or p.jpegtables or
                        p.tilewidth != 512 or p.tilelength != 512):
                    raise ValueError("Expected a pyuscope JPEG tile pyramid")
            self.w, self.h = self.pages[0].imagewidth, self.pages[0].imagelength
        except Exception:
            self.tif.close()
            raise
        self.fit()

    def fit(self):
        self.fitted = True
        self.scale = min(self.width() / self.w, self.height() / self.h)
        self.origin = QPointF((self.width() - self.w * self.scale) / 2,
                              (self.height() - self.h * self.scale) / 2)
        self.update()

    def resizeEvent(self, event):
        if self.fitted:
            self.fit()

    def closeEvent(self, event):
        self.tif.close()
        super().closeEvent(event)

    def zoom(self, pos, scale):
        self.fitted = False
        scale = max(min(scale, 8.), .25 * min(self.width() / self.w,
                                               self.height() / self.h))
        self.origin = pos - (pos - self.origin) * (scale / self.scale)
        self.scale = scale
        self.update()

    def wheelEvent(self, event):
        self.zoom(event.position(), self.scale * 2**(event.angleDelta().y()/360))

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_1:
            self.zoom(QPointF(self.rect().center()), 1.)
        elif key in (Qt.Key_0, Qt.Key_Home):
            self.fit()
        elif key == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag = event.localPos() - self.origin
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            self.fitted = False
            self.origin = event.localPos() - self.drag
            self.update()

    def mouseReleaseEvent(self, event):
        self.drag = None
        self.unsetCursor()

    def tile(self, level, i):
        key = (level, i)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        page = self.pages[level]
        fp = self.tif.filehandle
        fp.seek(page.dataoffsets[i])
        image = QPixmap()
        image.loadFromData(fp.read(page.databytecounts[i]), "JPEG")
        self.cache[key] = image
        if len(self.cache) > 96:
            self.cache.popitem(last=False)
        return image

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#15191d"))
        p.setRenderHint(QPainter.SmoothPixmapTransform, self.scale < 1)
        level = min(len(self.pages)-1, max(0, round(-math.log2(self.scale))))
        page = self.pages[level]
        pitch = self.scale * (2**level) * page.tilewidth
        x, y = self.origin.x(), self.origin.y()
        cols = math.ceil(page.imagewidth / page.tilewidth)
        rows = math.ceil(page.imagelength / page.tilelength)
        p.setClipRect(QRectF(x, y, self.w * self.scale, self.h * self.scale))
        for row in range(max(0, math.floor(-y / pitch)),
                         min(rows, math.ceil((self.height()-y) / pitch))):
            for col in range(max(0, math.floor(-x / pitch)),
                             min(cols, math.ceil((self.width()-x) / pitch))):
                target = QRectF(x + col*pitch, y + row*pitch, pitch, pitch)
                pix = self.tile(level, row * cols + col)
                if pix.isNull():
                    p.fillRect(target, QColor("#a02050"))
                else:
                    p.drawPixmap(target, pix, QRectF(pix.rect()))
        p.setClipping(False)
        status = (f"{self.w:,} × {self.h:,}    {self.scale:.2%}    "
                  "Scroll to zoom    Drag to pan    1 actual size    0 fit")
        width = p.fontMetrics().horizontalAdvance(status)
        p.fillRect(10, self.height()-38, width+20, 28, QColor(16, 24, 32, 225))
        p.setPen(Qt.white)
        p.drawText(20, self.height()-19, status)
