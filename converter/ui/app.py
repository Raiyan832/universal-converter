"""Windows desktop shell. External converters never run on this thread."""

from __future__ import annotations

import sys
import traceback

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QMainWindow,
    QMessageBox,
    QSizePolicy,
    QStackedWidget,
    QWidget,
)

from ..journal import Journal
from ..resources import ASSETS
from .convert import ConvertPane
from .editor import Editor
from .jobs import Controller, Tasks, preferences
from .pages import Engines, History, Preferences
from .style import apply_theme, box, button, divider, error, label, mini, pix, refresh_icon, row


class Window(QMainWindow):
    def __init__(self, journal, files=()):
        super().__init__()
        self.journal = journal
        self.tasks = Tasks()
        self.ctrl = Controller(journal, self.tasks)
        self.setWindowTitle("Universal Converter")
        self.setWindowIcon(QIcon(str(ASSETS / "mark.svg")))
        self.setAcceptDrops(True)
        self.setMinimumSize(858, 528)
        screen = self.screen().availableGeometry()
        self.resize(min(1240, screen.width() - 44), min(802, screen.height() - 65))
        main = QWidget()
        self.setCentralWidget(main)
        layout = row(main, gap=0)
        self.side = QFrame()
        self.side.setObjectName("sidebar")
        self.side.setFixedWidth(207)
        nav = box(self.side, margins=(14, 26, 14, 20), gap=5)
        brand = row(margins=(8, 0, 0, 22), gap=10)
        logo = label()
        logo.setPixmap(self.windowIcon().pixmap(40, 40))
        brand.addWidget(logo)
        self.brand = label("Universal\nConverter", "brand")
        brand.addWidget(self.brand, 1)
        nav.addLayout(brand)
        layout.addWidget(self.side)
        layout.addWidget(divider(True))
        content = box(gap=0)
        self.message = QFrame()
        self.message.setObjectName("subtle")
        banner = row(self.message, margins=(20, 4, 10, 4))
        self.status = label("", "small", True)
        banner.addWidget(self.status, 1)
        banner.addWidget(mini("close", "Dismiss notice", self.message.hide))
        self.message.hide()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.message.hide)
        content.addWidget(self.message)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        content.addWidget(self.stack, 1)
        layout.addLayout(content, 1)
        self.convert = ConvertPane(self.ctrl)
        self.editor = Editor(self.ctrl)
        self.history = History(self.ctrl)
        self.engines = Engines(self.ctrl)
        self.prefs = Preferences(self.ctrl)
        self.buttons = QButtonGroup(self)
        self.buttons.setExclusive(True)
        help_key = QShortcut(QKeySequence("F1"), self)
        help_key.activated.connect(self.prefs.guide)
        self.shortcuts = [help_key]
        for i, (name, key, page) in enumerate(
            [
                ("Convert", "convert", self.convert),
                ("Transcripts", "editor", self.editor),
                ("History", "history", self.history),
                ("Engines & models", "models", self.engines),
                ("Preferences", "settings", self.prefs),
            ]
        ):
            if i == 3:
                nav.addSpacing(11)
                nav.addWidget(divider())
                nav.addSpacing(11)
            shortcut = QShortcut(QKeySequence("Ctrl+" + str(i + 1)), self)
            shortcut.activated.connect(lambda number=i: self.navigate(number))
            self.shortcuts.append(shortcut)
            w = button("  " + name.replace("&", "&&"), key, "nav")
            w.setAccessibleName(name)
            w.setToolTip(f"{name}  ·  Ctrl+{i + 1}")
            w.setCheckable(True)
            self.buttons.addButton(w, i)
            self.stack.addWidget(page)
            nav.addWidget(w)
        nav.addStretch()
        self.device = label("", "small", True)
        self.device.setContentsMargins(10, 0, 8, 12)
        nav.addWidget(self.device)
        nav.addWidget(divider())
        nav.addSpacing(9)
        privacy = row(margins=(9, 0, 0, 0), gap=8)
        self.lock = label()
        privacy.addWidget(self.lock)
        self.privacy = label("Local processing", "green")
        self.lock.setToolTip("Local processing")
        privacy.addWidget(self.privacy, 1)
        nav.addLayout(privacy)
        self.buttons.idClicked.connect(self.navigate)
        self.ctrl.alert.connect(self.notice)
        self.ctrl.capabilities.connect(self.component_status)
        self.ctrl.stats.connect(self.status_title)
        self.convert.engines_requested.connect(lambda: self.navigate(3))
        self.convert.edit_requested.connect(self.open_editor)
        self.history.restore.connect(self.restore)
        self.prefs.saved.connect(self.preferences_changed)
        self._mode = self.ctrl.prefs["theme"]
        self.recolor()
        self.navigate(0)
        if self.journal.volatile:
            self.notice(
                "Local storage is unavailable. History and settings will last only for this session."
            )
        elif "preferences" in self.journal.invalid_preferences:
            self.notice(
                "Some saved settings were unreadable. Review defaults in Preferences before converting."
            )
        self.ctrl.discover()
        if files:
            self.ctrl.import_paths(files)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "privacy"):
            return
        compact = self.width() < 1040
        if getattr(self, "_compact", None) == compact:
            return
        self._compact = compact
        self.side.setFixedWidth(76 if compact else 207)
        self.brand.setVisible(not compact)
        self.privacy.setVisible(not compact)
        self.device.setVisible(not compact)
        for item in self.buttons.buttons():
            item.setText("" if compact else "  " + item.accessibleName().replace("&", "&&"))

    def recolor(self):
        self.lock.setPixmap(pix("lock", "accent", 16))
        for w in self.buttons.buttons():
            refresh_icon(w)

    def navigate(self, i):
        self.buttons.button(i).setChecked(True)
        self.stack.setCurrentIndex(i)
        self.recolor()
        if i == 0:
            self.convert.path_label()

    def preferences_changed(self):
        if self._mode != self.ctrl.prefs["theme"]:
            self._mode = self.ctrl.prefs["theme"]
            apply_theme(self._mode)
            self.engines.refresh()
        self.convert.path_label()
        self.convert.panel.display(self.convert.table.current())

    def component_status(self):
        self.editor.sync()
        if self.ctrl.discovering:
            self.device.setText("Checking engines…")
        elif self.ctrl.tools:
            self.device.setText("")
        else:
            self.device.setText("Check Engines & models")

    def status_title(self):
        n = len(self.ctrl.active)
        self.setWindowTitle((f"{n} active  ·  " if n else "") + "Universal Converter")

    def notice(self, text):
        self.status.setText(text[:500])
        self.message.show()
        self.timer.start(6500)

    def open_editor(self, path, recording=None):
        self.navigate(1)
        self.editor.load(path, recording)

    def restore(self, spec):
        self.navigate(0)
        self.ctrl.restore(spec)
        self.notice(
            "Added to queue. Check settings before running. Private recognition hints are not stored."
        )

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and all(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        files = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if files:
            event.acceptProposedAction()
            self.navigate(0)
            self.ctrl.import_paths(files)

    def closeEvent(self, event):
        if not self.ctrl.closing:
            if not self.editor.confirm():
                return event.ignore()
            if self.ctrl.active or self.engines.pending or self.editor.loading:
                choice = QMessageBox.question(
                    self,
                    "Stop current work?",
                    "Cancel remaining work and close Universal Converter? Completed files will be kept.",
                )
                if choice != QMessageBox.StandardButton.Yes:
                    return event.ignore()
            self.ctrl.closing = True
            self.editor.stop_playback()
            self.engines.cancel()
            if self.editor.stop_event:
                self.editor.stop_event.set()
            self.ctrl.cancel(self.ctrl.active)
            for entry in self.ctrl.entries:
                entry.event.set()
        if (
            self.ctrl.running
            or self.ctrl.reading
            or self.engines.pending
            or self.editor.loading
            or self.editor.playing
        ):
            self.notice("Finishing cancellation…")
            QTimer.singleShot(125, self.close)
            return event.ignore()
        self.tasks.pool.shutdown(wait=False, cancel_futures=True)
        event.accept()


def launch(files):
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Universal Converter")
    app.setOrganizationName("Universal Converter")
    app.setStyle("Fusion")

    def report(kind, exc, tb):
        error(
            None,
            "Universal Converter",
            str(exc),
            "".join(traceback.format_exception(kind, exc, tb))[-3000:],
        )

    sys.excepthook = report
    journal = Journal.for_desktop()
    apply_theme(preferences(journal)["theme"])
    window = Window(journal, files)
    window.show()
    return app.exec()
