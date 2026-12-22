"""Virtualized, keyboard-accessible conversion queue."""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QHeaderView, QStyle, QStyledItemDelegate, QTableView

from ..domain import size_label
from .jobs import ACTIVE
from .style import C, font, pix, table_config

COLORS = {
    "image": ("image", "plum", "mauve"),
    "camera": ("image", "plum", "mauve"),
    "pdf": ("file", "danger", "error"),
    "video": ("video", "blue", "sky"),
    "audio": ("audio", "accent", "soft"),
    "midi": ("audio", "accent", "soft"),
    "archive": ("archive", "warn", "amber"),
    "comic": ("image", "warn", "amber"),
    "table": ("table", "accent", "soft"),
    "data": ("table", "accent", "soft"),
    "slides": ("file", "warn", "amber"),
    "subtitle": ("editor", "blue", "sky"),
    "bitmap-subtitle": ("editor", "blue", "sky"),
    "transcript": ("editor", "plum", "mauve"),
}


class QueueModel(QAbstractTableModel):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.rows = []
        self.lookup = {}
        controller.rows_changed.connect(self.update_rows)
        controller.changed.connect(self.changed)

    def update_rows(self):
        self.beginResetModel()
        self.rows = list(self.controller.entries)
        self.lookup = {entry: i for i, entry in enumerate(self.rows)}
        self.endResetModel()

    def changed(self, entry):
        if entry in self.lookup:
            n = self.lookup[entry]
            self.dataChanged.emit(self.index(n, 0), self.index(n, 3))

    def rowCount(self, parent=None):
        return len(self.rows) if parent is None or not parent.isValid() else 0

    def columnCount(self, parent=None):
        return 4 if parent is None or not parent.isValid() else 0

    def headerData(self, section, orientation, role):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return ["Source file", "Output", "Status", ""][section]

    def data(self, idx, role=Qt.ItemDataRole.DisplayRole):
        if not idx.isValid() or idx.row() >= len(self.rows):
            return None
        entry = self.rows[idx.row()]
        if role == Qt.ItemDataRole.UserRole:
            return entry
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return [
                entry.name,
                entry.route.label if entry.route else "Choose output",
                entry.state,
                "Cancel" if entry.state in ACTIVE else "Remove",
            ][idx.column()]
        if role == Qt.ItemDataRole.ToolTipRole:
            return [
                str(entry.paths[0]),
                entry.route.note if entry.route else "Choose output",
                entry.message or entry.state,
                "Cancel" if entry.state in ACTIVE else "Remove",
            ][idx.column()]


class QueuePainter(QStyledItemDelegate):
    def paint(self, painter, option, index):
        item = index.data(Qt.ItemDataRole.UserRole)
        if not item:
            return
        r = option.rect
        painter.save()
        painter.setClipRect(r)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = option.state & QStyle.StateFlag.State_Selected
        hover = option.state & QStyle.StateFlag.State_MouseOver
        painter.fillRect(r, QColor(C["light" if selected else "sub" if hover else "bg"]))
        painter.setPen(QColor(C["line"]))
        painter.drawLine(r.bottomLeft(), r.bottomRight())
        x, center, w = r.left(), r.top() + r.height() // 2, r.width()

        def text(value, left, top, width, key="ink", px=13, weight=400, middle=False):
            painter.setFont(font(px, weight))
            painter.setPen(QColor(C[key]))
            mode = Qt.TextElideMode.ElideMiddle if middle else Qt.TextElideMode.ElideRight
            content = painter.fontMetrics().elidedText(value, mode, max(1, width))
            painter.drawText(x + left, center + top, width, 20, Qt.AlignmentFlag.AlignVCenter, content)

        if index.column() == 0:
            if selected:
                painter.fillRect(x, r.top(), 3, r.height() - 1, QColor(C["accent"]))
            kind = item.info.kind if item.info else ""
            key, fg, bg = COLORS.get(kind, ("file", "blue", "sky"))
            if len(item.paths) > 1:
                key, fg, bg = "combine", "plum", "mauve"
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(C[bg]))
            painter.drawRoundedRect(QRectF(x + 12, center - 17, 34, 34), 8, 8)
            painter.drawPixmap(x + 19, center - 10, pix(key, fg, 20))
            text(item.name, 57, -20, w - 65, "ink", 14, 600, True)
            desc = (
                item.info.summary
                if item.info
                else ("Inspecting…" if item.state == "Reading" else "Could not identify file")
            )
            if len(item.sources) > 1:
                desc = size_label(sum(i.size for i in item.sources)) + "  ·  Combined output"
            text(desc, 57, 2, w - 65, "muted", 12)
        elif index.column() == 1:
            if item.route:
                painter.setPen(QPen(QColor(C["border"]), 1))
                painter.setBrush(QColor(C["bg"]))
                painter.drawRoundedRect(QRectF(x + 7, center - 15, w - 17, 30), 6, 6)
                text(item.route.suffix.upper(), 16, -10, w - 44, "ink", 12, 600)
                if item.editing:
                    painter.drawPixmap(x + w - 31, center - 7, pix("down", "muted", 14))
            else:
                text("Choose" if item.info else "—", 11, -10, w - 12, "accent" if item.info else "muted")
        elif index.column() == 2:
            if item.state in {"Converting", "Stopping"}:
                text(
                    f"{item.progress:.0%}" if item.progress > 0 else item.message,
                    10,
                    -18,
                    w - 12,
                    "accent",
                    13,
                    600,
                )
                painter.setPen(Qt.PenStyle.NoPen)
                for percent, color in [(1, "line"), (max(0.02, item.progress), "accent")]:
                    painter.setBrush(QColor(C[color]))
                    painter.drawRoundedRect(QRectF(x + 10, center + 7, (w - 19) * percent, 5), 2.5, 2.5)
            else:
                color = {
                    "Complete": "accent",
                    "Unavailable": "warn",
                    "Failed": "danger",
                    "Queued": "blue",
                }.get(item.state, "muted")
                painter.setBrush(QColor(C[color]))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(x + 10, center - 3, 6, 6)
                text(item.state, 23, -10, w - 24, color)
        else:
            painter.drawPixmap(
                x + (w - 16) // 2,
                center - 8,
                pix("stop" if item.state in ACTIVE else "close", "danger" if hover else "hint", 16),
            )
        painter.restore()


class QueueTable(QTableView):
    action = Signal(object)
    choose = Signal(object)
    focus_entry = Signal(object)
    delete_items = Signal()
    menu_requested = Signal(object)

    def __init__(self, controller):
        super().__init__()
        self.setAccessibleName("Files to convert")
        self.model_data = QueueModel(controller)
        self.setModel(self.model_data)
        self.setItemDelegate(QueuePainter(self))
        table_config(self, 68)
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, w in [(1, 99), (2, 117), (3, 37)]:
            self.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.setColumnWidth(column, w)
        self.selectionModel().selectionChanged.connect(self._focus)
        self.selectionModel().currentChanged.connect(self._focus)
        self.clicked.connect(self._click)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu_requested.emit)

    def _click(self, idx):
        entry = idx.data(Qt.ItemDataRole.UserRole)
        if idx.column() == 3:
            self.action.emit(entry)
        elif idx.column() == 1 and entry.editing and entry.info:
            self.choose.emit(entry)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Delete:
            self.delete_items.emit()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.current():
            self.choose.emit(self.current())
        else:
            super().keyPressEvent(event)

    def current(self):
        idx = self.currentIndex()
        return idx.data(Qt.ItemDataRole.UserRole) if idx.isValid() else None

    def selected(self):
        return [
            index.data(Qt.ItemDataRole.UserRole)
            for index in sorted(self.selectionModel().selectedRows(), key=lambda i: i.row())
        ]

    def _focus(self, *_):
        self.focus_entry.emit(self.current())

    def focus(self, item):
        if item and item in self.model_data.lookup:
            self.selectRow(self.model_data.lookup[item])
            self.scrollTo(self.currentIndex())
