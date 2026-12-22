"""Palette tokens, hand-drawn line icons and shared desktop controls."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
)

LIGHT = dict(
    bg="#ffffff",
    side="#f4f6f9",
    sub="#f7f9fb",
    hover="#edf1f6",
    line="#e1e6ed",
    border="#cdd5df",
    ink="#172337",
    muted="#59697f",
    hint="#697a90",
    accent="#087b70",
    deep="#06675f",
    soft="#e3f4f0",
    light="#f2faf8",
    danger="#b7353d",
    error="#fff2f1",
    warn="#8b5516",
    amber="#fff6e6",
    plum="#7851b2",
    mauve="#f3ecff",
    blue="#336aba",
    sky="#eaf2ff",
    inverse="#ffffff",
    disabled="#e8edf2",
    rail="#c3cdd8",
)
DARK = dict(
    bg="#171d28",
    side="#111722",
    sub="#1d2533",
    hover="#263144",
    line="#2b3748",
    border="#3c495e",
    ink="#eff3fb",
    muted="#b6c3d6",
    hint="#9eacc0",
    accent="#4dd4bd",
    deep="#74e1d0",
    soft="#173e3d",
    light="#1b3437",
    danger="#ff9198",
    error="#3a2229",
    warn="#f3c67b",
    amber="#382e20",
    plum="#c9a6ff",
    mauve="#352b4c",
    blue="#8cb9fc",
    sky="#223550",
    inverse="#09231f",
    disabled="#293344",
    rail="#3a495e",
)
C = dict(LIGHT)

PATHS = {
    "convert": "M3 7h17l-4-4m4 4-4 4M21 17H4l4 4m-4-4 4-4",
    "history": "M3 11a9 9 0 1 1 2.2 7M3 4v7h7M12 7v5l3 2",
    "models": "M12 2 2 7l10 5 10-5-10-5ZM2 12l10 5 10-5M2 17l10 5 10-5",
    "settings": "M3 6h6m4 0h8M3 12h12m4 0h2M3 18h3m4 0h11M9 4h4v4H9zM15 10h4v4h-4zM6 16h4v4H6z",
    "editor": "M12 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-7M17 3a2.8 2.8 0 0 1 4 4L11 17l-5 1 1-5Z",
    "plus": "M12 5v14M5 12h14",
    "folder": "M3 7V5a1 1 0 0 1 1-1h5l2 3h9a1 1 0 0 1 1 1v2M3 7v12a1 1 0 0 0 1 1h15l3-10H6L3 20",
    "file": "M5 3h9l5 5v13H5zM14 3v6h5M8 13h8M8 17h6",
    "check": "m4 12 5 5L20 6",
    "close": "m6 6 12 12M6 18 18 6",
    "down": "m6 9 6 6 6-6",
    "next": "m9 5 7 7-7 7",
    "arrow": "M4 12h16m-6-6 6 6-6 6",
    "up": "m6 15 6-6 6 6",
    "download": "M12 2v13l-5-5m5 5 5-5M4 16v4h16v-4",
    "lock": "M6 10V8a6 6 0 0 1 12 0v2M5 10h14v11H5zM12 14v3",
    "audio": "M3 10v4m4-9v14m5-17v20m5-16v12m4-8v4",
    "video": "M3 5h12v14H3zM15 10l6-4v12l-6-4",
    "scan": "M3 9V4h5m8 0h5v5M3 15v5h5m8 0h5v-5M8 9h8m-8 3h8m-8 3h5",
    "voice": "M3 9h4l5-4v14l-5-4H3zM16 8a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14",
    "image": "M3 4h18v16H3zM3 17l6-6 5 5 3-3 4 4M15 8a1 1 0 1 0 2 0 1 1 0 1 0-2 0Z",
    "table": "M3 4h18v16H3zM3 9h18M3 14h18M10 9v11",
    "archive": "M4 8v13h16V8M2 3h20v5H2zM9 12h6",
    "combine": "M6 3v3q0 4 6 7v8m6-18v3q0 4-6 7M8 17l4 4 4-4",
    "search": "M17 10a7 7 0 1 0-14 0 7 7 0 1 0 14 0Zm-2 5 6 6",
    "trash": "M3 6h18M5 6l1 15h12l1-15M9 6V3h6v3M10 10v7m4-7v7",
    "more": "M4 12h.5m7.2 0h.5m7.3 0h.5",
    "refresh": "M21 10a9 9 0 1 0-1.6 7M21 4v6h-6",
    "stop": "M5 5h14v14H5z",
    "play": "M6 3l14 9-14 9z",
    "pause": "M8 5v14M16 5v14",
    "external": "M13 4h7v7M20 4l-9 9M10 5H4v15h15v-6",
    "warning": "M12 3 2 21h20L12 3Zm0 6v5m0 3v.3",
    "info": "M21 12a9 9 0 1 0-18 0 9 9 0 1 0 18 0ZM12 11v6M12 7.5v.5",
    "save": "M4 3h13l4 4v14H4zM8 3v6h8V3M8 21v-7h9v7",
    "copy": "M8 8h13v13H8zM16 5V3H3v13h2",
    "clock": "M21 12a9 9 0 1 0-18 0 9 9 0 1 0 18 0ZM12 7v5l3 2",
    "expand": "M8 4H4v4m12-4h4v4m-4 12h4v-4M8 20H4v-4",
    "drop": "M12 16V3L7 8m5-5 5 5M4 15v5h16v-5",
}


@lru_cache(maxsize=512)
def _pix(name, color, size):
    data = f'<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="{PATHS[name]}" fill="none" stroke="{color}" stroke-width="{3.5 if name == "more" else 1.8}" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    pix = QPixmap(size * 3, size * 3)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    QSvgRenderer(QByteArray(data.encode())).render(p)
    p.end()
    pix.setDevicePixelRatio(3)
    return pix


def pix(name, color="muted", size=18):
    return _pix(name, C.get(color, color), size)


def icon(name, color="muted", size=18):
    return QIcon(pix(name, color, size))


def font(size, weight=400):
    f = QFont("Segoe UI")
    f.setPixelSize(size)
    f.setWeight(QFont.Weight(weight))
    return f


def box(parent=None, horizontal=False, margins=0, gap=0):
    layout = QHBoxLayout(parent) if horizontal else QVBoxLayout(parent)
    layout.setContentsMargins(*((margins,) * 4 if isinstance(margins, int) else margins))
    layout.setSpacing(gap)
    return layout


def row(parent=None, margins=0, gap=8):
    return box(parent, True, margins, gap)


def label(text="", role="", wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setObjectName(role)
    widget.setWordWrap(wrap)
    return widget


def button(text, name="", role="", fn=None, hint=None):
    w = QPushButton(text)
    w.setObjectName(role)
    if name:
        w.setProperty("iconName", name)
        refresh_icon(w)
    if hint:
        w.setToolTip(hint)
        w.setAccessibleName(hint)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    if fn:
        w.clicked.connect(fn)
    return w


def mini(name, hint, fn=None):
    w = button("", name, "mini", fn, hint)
    w.setFixedSize(30, 30)
    return w


def refresh_icon(w):
    name = w.property("iconName")
    if name:
        color = {"primary": "inverse", "link": "accent", "danger": "danger"}.get(w.objectName(), "muted")
        if w.objectName() == "nav" and w.isChecked():
            color = "accent"
        w.setIcon(icon(name, color, 18))
        w.setIconSize(QSize(18, 18))


def divider(vertical=False):
    widget = QFrame()
    widget.setObjectName("line")
    if vertical:
        widget.setFixedWidth(1)
    else:
        widget.setFixedHeight(1)
    return widget


def scroll(content):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(content)
    return area


def table_config(view, heights=46):
    view.setShowGrid(False)
    view.setFrameShape(QFrame.Shape.NoFrame)
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    view.setAlternatingRowColors(False)
    view.setWordWrap(False)
    view.setMouseTracking(True)
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(heights)
    view.horizontalHeader().setHighlightSections(False)
    view.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    view.horizontalHeader().setFixedHeight(35)
    view.horizontalHeader().setStretchLastSection(False)
    view.horizontalHeader().setMinimumSectionSize(26)
    view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)


def error(parent, title, message, detail=""):
    prompt = QMessageBox(QMessageBox.Icon.Warning, title, "", QMessageBox.StandardButton.Ok, parent)
    prompt.setTextFormat(Qt.TextFormat.PlainText)
    prompt.setText(str(message)[:1400])
    if detail:
        prompt.setDetailedText(detail)
    prompt.exec()


def elide(widget, text, width, middle=False):
    return widget.fontMetrics().elidedText(
        text, Qt.TextElideMode.ElideMiddle if middle else Qt.TextElideMode.ElideRight, max(10, int(width))
    )


def apply_theme(mode="System"):
    app = QApplication.instance()
    dark = mode == "Dark" or (mode == "System" and app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
    C.update(DARK if dark else LIGHT)
    palette = QPalette()
    for role, key in {
        "Window": "bg",
        "WindowText": "ink",
        "Base": "bg",
        "AlternateBase": "sub",
        "ToolTipBase": "ink",
        "ToolTipText": "bg",
        "Text": "ink",
        "Button": "bg",
        "ButtonText": "ink",
        "Highlight": "accent",
        "HighlightedText": "inverse",
        "Link": "accent",
        "PlaceholderText": "hint",
        "Light": "line",
        "Mid": "border",
    }.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(C[key]))
    app.setPalette(palette)
    app.setFont(font(14))
    import re

    css = """
QWidget {color:@ink; font-family:"Segoe UI"; font-size:14px; selection-background-color:@accent; selection-color:@inverse;}
QMainWindow, QDialog, QStackedWidget, QScrollArea, QScrollArea>QWidget>QWidget, QWidget#paper {background:@bg;}
QWidget#sidebar {background:@side;}
QFrame#line {background:@line; border:none;}
QFrame#card {background:@bg; border:1px solid @line; border-radius:10px;}
QFrame#subtle, QLabel#preview {background:@sub; border:1px solid @line; border-radius:9px;}
QLabel {background:transparent;}
QLabel#title {font-size:25px; font-weight:650; letter-spacing:-0.5px;}
QLabel#headline {font-size:19px; font-weight:600;}
QLabel#h3 {font-size:15px; font-weight:600;}
QLabel#brand {font-size:16px; font-weight:650; letter-spacing:-0.3px;}
QLabel#section {font-size:12px; font-weight:650; color:@muted; letter-spacing:0.9px;}
QLabel#strong {font-weight:600;}
QLabel#muted {color:@muted;}
QLabel#small {color:@muted;font-size:13px;}
QLabel#micro {color:@hint;font-size:12px;}
QLabel#hint {color:@muted; font-size:13px; background:@sub; border-radius:7px; padding:10px;}
QLabel#warn {background:@amber;color:@warn;font-size:13px;padding:10px;border-radius:7px;}
QLabel#failure {background:@error;color:@danger;padding:10px;border-radius:7px;}
QLabel#green {color:@accent;font-size:13px;font-weight:600;}
QLabel#count {background:@hover;color:@muted;border-radius:10px;padding:2px 8px;font-size:12px;font-weight:600;}
QPushButton {border:1px solid @border;background:@bg;border-radius:7px; padding:7px 13px; min-height:18px;
 font-size:13px; font-weight:550;}
QPushButton:hover {background:@sub;border-color:@rail;}
QPushButton:pressed {background:@hover;}
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {border-color:@accent;}
QPushButton#primary {color:@inverse;border-color:@accent;background:@accent;font-weight:600;}
QPushButton#primary:hover {border-color:@deep;background:@deep;}
QPushButton#primary:pressed {background:@deep;}
QPushButton#primary:focus {border-color:@ink;}
QPushButton#quiet, QPushButton#mini, QPushButton#nav, QPushButton#link {border:1px solid transparent;background:transparent;color:@muted;}
QPushButton#quiet {padding:6px 9px;}
QPushButton#mini {padding:0px;}
QPushButton#link {color:@accent;padding:5px 6px;}
QPushButton#nav {min-height:26px; text-align:left; padding:7px 11px; font-size:14px;font-weight:500;border-radius:8px;}
QPushButton#nav:hover, QPushButton#quiet:hover, QPushButton#mini:hover, QPushButton#link:hover {background:@hover;color:@ink;}
QPushButton#nav:checked {background:@soft;color:@deep;font-weight:600;}
QPushButton#nav:focus, QPushButton#quiet:focus, QPushButton#mini:focus, QPushButton#link:focus {border-color:@accent;}
QPushButton#danger {color:@danger;}
QPushButton#danger:hover {background:@error;border-color:@danger;}
QPushButton#picker {text-align:left;padding:9px 12px; font-size:14px;}
QPushButton#picker:hover {border-color:@accent;}
QPushButton:disabled, QPushButton#primary:disabled, QPushButton#danger:disabled {color:@hint;background:@disabled;border-color:@disabled;}
QPushButton#mini:disabled, QPushButton#quiet:disabled, QPushButton#link:disabled {color:@rail;background:transparent;}
QPushButton::menu-indicator {image:none;width:0px;}
QMenu {background:@bg;border:1px solid @line;border-radius:8px;padding:5px;}
QMenu::item {border-radius:5px;padding:7px 26px 7px 12px;}
QMenu::item:selected {background:@soft;color:@deep;}
QMenu::item:disabled {color:@hint;}
QMenu::separator {background:@line;height:1px;margin:5px;}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
 background:@bg;border:1px solid @border;border-radius:6px;padding:6px 9px;min-height:20px;}
QComboBox, QSpinBox, QDoubleSpinBox {padding-right:20px;}
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QLineEdit:disabled {
 color:@muted;background:@disabled;border-color:@line;}
QCheckBox:disabled {color:@hint;}
QCheckBox::indicator:disabled {background:@disabled;border-color:@border;}
QComboBox::drop-down {border:none;width:26px;}
QComboBox::down-arrow {image:url("ASSET/chevron.svg");width:14px;height:14px;}
QSpinBox::up-button, QDoubleSpinBox::up-button {subcontrol-origin:border;subcontrol-position:top right;
 margin:2px 3px 0px 0px;border:none;width:22px;}
QSpinBox::down-button, QDoubleSpinBox::down-button {subcontrol-origin:border;subcontrol-position:bottom right;
 margin:0px 3px 2px 0px;border:none;width:22px;}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover, QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {background:@hover;}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {image:url("ASSET/caret-up.svg");width:12px;height:12px;}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {image:url("ASSET/chevron.svg");width:12px;height:12px;}
QComboBox QAbstractItemView {background:@bg;border:1px solid @line;outline:none;selection-background-color:@soft;selection-color:@ink;}
QCheckBox {spacing:8px;}
QCheckBox::indicator {width:15px;height:15px; border:1px solid @rail; border-radius:4px;background:@bg;}
QCheckBox::indicator:checked {background:#087b70;border-color:#087b70;image:url("ASSET/check.svg");}
QCheckBox::indicator:hover, QCheckBox::indicator:focus {border:1px solid @accent;}
QProgressBar {border:0px;background:@line;border-radius:3px;max-height:6px;}
QProgressBar::chunk {background:@accent;border-radius:3px;}
QTableView, QListWidget {background:@bg;outline:none;gridline-color:@line;selection-background-color:@soft;selection-color:@ink;border:none;}
QTableView::item {border:none;border-bottom:1px solid @line;padding:0px 9px;}
QTableView::item:selected {color:@ink;background:@light;}
QTableView::item:hover {background:@sub;}
QHeaderView::section {background:@sub; color:@muted; font-size:12px; font-weight:600; border:none;
 border-bottom:1px solid @line; padding-left:10px;}
QListWidget::item {padding:8px 12px;border-radius:6px;}
QListWidget::item:selected {background:@soft;color:@deep;}
QListWidget::item:hover:!selected {background:@hover;}
QTabWidget::pane {border:none;border-top:1px solid @line;top:-1px;}
QTabBar::tab {background:transparent;color:@muted;border:0px;border-bottom:2px solid transparent;padding:11px 14px;font-weight:550;}
QTabBar::tab:selected {border-bottom-color:@accent;color:@accent;}
QScrollBar:vertical {background:transparent;width:10px;margin:2px 1px;}
QScrollBar:horizontal {background:transparent;height:10px;margin:1px 2px;}
QScrollBar::handle {background:@rail;border-radius:4px;min-height:32px;min-width:32px;}
QScrollBar::handle:hover {background:@hint;}
QScrollBar::add-line, QScrollBar::sub-line {height:0px;width:0px;}
QScrollBar::add-page, QScrollBar::sub-page {background:transparent;}
QToolTip {color:@ink;background:@sub;border:1px solid @border;padding:4px 7px;}
"""
    from ..resources import ASSETS

    app.setStyleSheet(
        re.sub(r"@(\w+)", lambda m: C[m[1]], css).replace("ASSET/", ASSETS.as_posix() + "/")
    )
    for w in app.allWidgets():
        if isinstance(w, QPushButton):
            refresh_icon(w)
        if hasattr(w, "recolor"):
            w.recolor()
