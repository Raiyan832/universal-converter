"""Inspect an encoded still without publishing an output or history entry."""

from __future__ import annotations

import base64
import threading

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPixmap
from PySide6.QtWidgets import QComboBox, QDialog, QProgressBar, QSizePolicy, QWidget

from .. import client
from ..domain import size_label
from .style import C, box, button, divider, label, row


def dimensions(details, size):
    parts = [size_label(size)]
    if details.get("width") and details.get("height"):
        parts.insert(0, f"{details['width']} × {details['height']}")
    if details.get("frames", 1) > 1:
        parts.append(f"{details['frames']} frames")
    return "  ·  ".join(parts)


class Surface(QWidget):
    def __init__(self, title):
        super().__init__()
        self.setAccessibleName(title)
        self.pixels = QPixmap()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(80, 80)

    def load(self, data):
        if not self.pixels.loadFromData(base64.b64decode(data), "PNG"):
            raise ValueError("Unreadable preview image.")
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as pen:
            pen.fillRect(self.rect(), QColor(C["sub"]))
            if self.pixels.isNull():
                return
            size = self.pixels.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            rect = QRect(0, 0, size.width(), size.height())
            rect.moveCenter(self.rect().center())
            if self.pixels.hasAlphaChannel():
                tile = QPixmap(20, 20)
                tile.fill(QColor(C["side"]))
                with QPainter(tile) as brush:
                    brush.fillRect(0, 0, 10, 10, QColor(C["line"]))
                    brush.fillRect(10, 10, 10, 10, QColor(C["line"]))
                pen.fillRect(rect, QBrush(tile))
            pen.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            pen.drawPixmap(rect, self.pixels)


class Pane(QWidget):
    def __init__(self, title):
        super().__init__()
        layout = box(self, gap=8)
        self.title = label(title, "strong")
        self.summary = label("", "muted", True)
        self.surface = Surface(title)
        layout.addWidget(self.title)
        layout.addWidget(self.surface, 1)
        layout.addWidget(self.summary)


class ImageComparison(QDialog):
    def __init__(self, parent, info, route, options, ctrl):
        super().__init__(parent)
        self.setWindowTitle("Preview output")
        self.setAttribute(
            Qt.WidgetAttribute.WA_DontShowOnScreen,
            parent.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen),
        )
        self.setMinimumSize(570, 370)
        self.resize(920, 582)
        self.stop = threading.Event()
        self.finished.connect(lambda _code: self.stop.set())
        self.complete = False
        self.data = None
        layout = box(self, margins=20, gap=14)
        top = row()
        top.addWidget(label("Image comparison", "headline"), 1)
        self.view = QComboBox()
        self.view.setAccessibleName("Preview arrangement")
        self.view.addItems(["Side by side", "Original only", "Output only"])
        self.view.setEnabled(False)
        top.addWidget(self.view)
        layout.addLayout(top)
        layout.addWidget(divider())
        self.busy = QProgressBar()
        self.busy.setAccessibleName("Preparing preview")
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        layout.addWidget(self.busy)
        pair = row(gap=16)
        self.before = Pane("Original  ·  " + info.fmt.upper())
        self.after = Pane("Output  ·  " + route.target.upper())
        self.before.summary.setText(dimensions(info.details, info.size))
        self.after.summary.setText("Encoding a temporary copy…")
        pair.addWidget(self.before, 1)
        pair.addWidget(self.after, 1)
        layout.addLayout(pair, 1)
        self.view.currentIndexChanged.connect(self.change_view)
        self.note = label("You can cancel this preview without changing the queue.", "muted", True)
        layout.addWidget(self.note)
        layout.addWidget(divider())
        bottom = row()
        self.delta = label("", "strong", True)
        bottom.addWidget(self.delta, 1)
        self.back = button("Cancel preview", role="primary", fn=self.reject)
        bottom.addWidget(self.back)
        layout.addLayout(bottom)
        prefs = ctrl.prefs.copy()
        tools = ctrl.tools
        values = {**options, "threads": prefs["threads"]}
        token = self.stop
        self.source_size = info.size

        def work():
            return client.preview_output(
                info,
                route.key,
                values,
                tools,
                cancel=token,
                memory_mb=prefs["memory"],
                timeout=prefs["timeout"] * 60,
            )

        self.task = ctrl.tasks.submit(work, self.loaded)

    def change_view(self, index):
        self.before.setVisible(index != 2)
        self.after.setVisible(index != 1)

    def loaded(self, data, problem):
        if self.stop.is_set():
            return
        self.busy.hide()
        self.back.setText("Back to settings")
        self.complete = True
        if not problem:
            try:
                self.before.surface.load(data["original"])
                self.after.surface.load(data["output"])
            except ValueError as exc:
                problem = exc
        if problem:
            self.note.setText(str(problem)[:440])
            self.after.summary.setText("Preview unavailable")
            self.before.hide()
            self.after.surface.hide()
            return
        self.data = data
        self.view.setEnabled(True)
        self.after.summary.setText(dimensions(data, data["size"]))
        change = (data["size"] / self.source_size - 1) * 100
        self.delta.setText(
            "Same file size"
            if data["size"] == self.source_size
            else f"{abs(change):,.1f}% {'smaller' if change < 0 else 'larger'} than original"
        )
        note = "Scaled preview of the encoded file. No output was saved."
        if data["frames"] > 1 or data["frame"] > 1:
            note = (
                f"Showing source frame {data['frame']} and the first output frame. No output was saved."
            )
        self.note.setText(" ".join([note, *data["warnings"]])[:440])
