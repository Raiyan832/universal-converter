"""Local, searchable help. No browser, external navigation or asset loading."""

from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QTextBrowser,
    QTextEdit,
)

from .style import C, box, button, divider, icon, label, row


class Reader(QTextBrowser):
    def loadResource(self, kind, name):
        # Even a replaced guide cannot fetch a remote resource or open a file.
        return None


class GuideDialog(QDialog):
    def __init__(self, parent, guide):
        super().__init__(parent)
        self.setWindowTitle("Universal Converter · User guide")
        self.setMinimumSize(694, 428)
        screen = self.screen().availableGeometry()
        self.resize(min(950, screen.width() - 48), min(682, screen.height() - 68))
        sections = re.split(r"(?m)^## +", guide)[1:]
        self.topics = [part.strip().partition("\n")[::2] for part in sections]
        if not self.topics:
            self.topics = [("User guide", guide)]

        outer = box(self, margins=22, gap=16)
        top = row(gap=18)
        top.addWidget(label("User guide", "headline"), 1)
        self.search = QLineEdit()
        self.search.setAccessibleName("Search the user guide")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Find in guide  ·  Ctrl+F")
        self.search.setFixedWidth(276)
        self.search.setMaxLength(128)
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        top.addWidget(self.search)
        outer.addLayout(top)
        outer.addWidget(divider())
        body = row(gap=16)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setAccessibleName("Help topics")
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setFixedWidth(232)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body.addWidget(self.list)
        body.addWidget(divider(True))
        column = box(gap=7)
        self.heading = label("", "headline", True)
        column.addWidget(self.heading)
        self.content = Reader()
        self.content.setFrameShape(QFrame.Shape.NoFrame)
        self.content.setOpenLinks(False)
        self.content.setOpenExternalLinks(False)
        self.content.setStyleSheet(f"QTextBrowser {{ background: {C['bg']}; font-size: 15px; }}")
        self.content.setAccessibleName("Instructions")
        self.content.setTabChangesFocus(True)
        column.addWidget(self.content, 1)
        body.addLayout(column, 1)
        outer.addLayout(body, 1)
        outer.addWidget(divider())
        footer = row()
        self.count = label("", "small")
        footer.addWidget(self.count, 1)
        close = button("Close", fn=self.accept)
        close.setAutoDefault(False)
        footer.addWidget(close)
        outer.addLayout(footer)

        self.list.currentItemChanged.connect(self.read)
        self.search.textChanged.connect(self.filter_topics)
        self.search.returnPressed.connect(self.list.setFocus)
        self.find = QShortcut(QKeySequence.StandardKey.Find, self)
        self.find.activated.connect(self.focus_search)
        self.filter_topics("")
        self.focus_search()

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def filter_topics(self, query):
        term = query.strip().casefold()
        previous = self.list.currentItem()
        keep = previous.text() if previous else ""
        self.list.clear()
        pick = 0
        for index, (heading, body) in enumerate(self.topics):
            if term not in (heading + "\n" + body).casefold():
                continue
            item = QListWidgetItem(heading)
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setToolTip(heading)
            if heading == keep:
                pick = self.list.count()
            self.list.addItem(item)
        total = self.list.count()
        self.count.setText("1 topic" if total == 1 else f"{total} topics")
        if total:
            self.list.setCurrentRow(pick)
        else:
            self.read(None)

    def read(self, item, *_):
        self.content.setExtraSelections([])
        if item is None:
            self.heading.setText("No matching topics")
            self.content.setPlainText("Try a shorter phrase or clear the search to browse all topics.")
            return
        heading, body = self.topics[item.data(Qt.ItemDataRole.UserRole)]
        self.heading.setText(heading)
        self.content.setMarkdown(body)
        doc = self.content.document()
        block = doc.begin()
        while block.isValid():
            cursor = QTextCursor(block)
            fmt = cursor.blockFormat()
            fmt.setBottomMargin(8 if block.textList() else 12)
            cursor.setBlockFormat(fmt)
            block = block.next()
        term = self.search.text().strip()
        hits = []
        if term:
            cursor = doc.find(term)
            while not cursor.isNull():
                match = QTextEdit.ExtraSelection()
                match.cursor = cursor
                match.format.setForeground(QColor(C["deep"]))
                match.format.setBackground(QColor(C["soft"]))
                hits.append(match)
                cursor = doc.find(term, cursor)
        self.content.setExtraSelections(hits)
        if hits:
            target = QTextCursor(hits[0].cursor)
            target.clearSelection()
            self.content.setTextCursor(target)
            self.content.ensureCursorVisible()
        else:
            self.content.moveCursor(QTextCursor.MoveOperation.Start)
