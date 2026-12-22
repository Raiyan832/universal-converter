"""Resolution-independent queue artwork and accessible task shortcuts."""

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from .style import C, font, pix


class FileArt(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(176, 106)
        self.setAccessibleName("Files")

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C["hover"]))
        p.drawEllipse(QRectF(21, 89, 134, 9))
        for x, y, tilt, key, fg, bg in [
            (53, 57, -15, "image", "blue", "sky"),
            (122, 55, 15, "audio", "plum", "mauve"),
            (88, 45, 1, "file", "accent", "soft"),
        ]:
            p.save()
            p.translate(x, y)
            p.rotate(tilt)
            p.setBrush(QColor(C["bg"]))
            p.setPen(QPen(QColor(C["border"]), 1.1))
            p.drawRoundedRect(QRectF(-27, -34, 54, 68), 7, 7)
            p.setBrush(QColor(C[bg]))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(-20, -27, 40, 35), 4, 4)
            p.drawPixmap(-11, -21, pix(key, fg, 22))
            p.setPen(QPen(QColor(C["border"]), 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(-18, 16, 17, 16)
            p.drawLine(-18, 23, 4, 23)
            p.restore()
        p.setPen(QPen(QColor(C["bg"]), 3))
        p.setBrush(QColor(C["accent"]))
        p.drawEllipse(QPointF(90, 78), 18, 18)
        p.drawPixmap(80, 68, pix("convert", "inverse", 20))
        p.end()


class QuickTask(QAbstractButton):
    def __init__(self, name, title, description, fg, bg, fn):
        super().__init__()
        self.name, self.title, self.description = name, title, description
        self.fg, self.bg = fg, bg
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(description)
        self.setAccessibleName(title)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(fn)

    def sizeHint(self):
        return QSize(280, 74)

    def minimumSizeHint(self):
        return QSize(190, 68)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        hovered = self.underMouse() or self.hasFocus()
        p.setBrush(QColor(C["sub" if hovered else "bg"]))
        p.setPen(QPen(QColor(C["accent" if hovered else "line"]), 1))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.7, 0.7, -0.7, -0.7), 10, 10)
        mid = self.height() // 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C[self.bg]))
        p.drawRoundedRect(QRectF(16, mid - 19, 38, 38), 10, 10)
        p.drawPixmap(25, mid - 10, pix(self.name, self.fg, 20))
        for y, text, color, size, weight in [
            (mid - 16, self.title, "ink", 14, 600),
            (mid + 3, self.description, "muted", 13, 400),
        ]:
            p.setFont(font(size, weight))
            p.setPen(QColor(C[color]))
            span = self.width() - 103
            p.drawText(
                67,
                y,
                span,
                19,
                Qt.AlignmentFlag.AlignVCenter,
                p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, span),
            )
        p.drawPixmap(self.width() - 31, mid - 8, pix("next", "hint", 16))
        p.end()


class DropPanel(QWidget):
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(C["sub"]))
        pen = QPen(QColor(C["rail"]), 1.45)
        pen.setDashPattern([4, 4])
        p.setPen(pen)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 14, 14)
        p.end()
