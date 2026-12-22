"""Local history, engine health, model management and user preferences."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QWidget,
)

from .. import __version__, client, neural
from ..domain import Cancelled, size_label
from ..engines.ocr import NAMES
from ..resources import DATA, ROOT, catalogue, model_files, model_location, uninstall
from .convert import open_path
from .dialogs import Details
from .guide import GuideDialog
from .jobs import LIMITS, THEMES
from .style import C, box, button, divider, elide, error, label, mini, row, scroll, table_config


def page_header(parent, title, desc):
    layout = box(parent, margins=(30, 24, 30, 24), gap=14)
    text = box(gap=5)
    text.addWidget(label(title, "title"))
    text.addWidget(label(desc, "muted", True))
    layout.addLayout(text)
    return layout


def table(columns, sizes):
    w = QTableWidget(0, len(columns))
    w.setHorizontalHeaderLabels(columns)
    table_config(w)
    w.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    for i, width in enumerate(sizes):
        w.horizontalHeader().setSectionResizeMode(
            i, QHeaderView.ResizeMode.Stretch if not width else QHeaderView.ResizeMode.Interactive
        )
        if width:
            w.setColumnWidth(i, width)
    return w


def fill_row(view, n, values):
    for k, value in enumerate(values):
        cell = QTableWidgetItem(str(value))
        cell.setToolTip(str(value))
        view.setItem(n, k, cell)


class History(QWidget):
    restore = Signal(dict)

    def __init__(self, ctrl):
        super().__init__()
        self.ctrl = ctrl
        self.records = []
        outer = page_header(
            self, "History", "Reopen a result or bring an earlier conversion back to the queue."
        )
        if self.ctrl.journal.volatile:
            outer.addWidget(
                label(
                    "History is available for this session only. Local storage is unavailable.",
                    "warn",
                    True,
                )
            )
        tools = row()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search files, formats or status")
        self.search.setClearButtonEnabled(True)
        tools.addWidget(self.search, 1)
        self.clear = button("Clear history", "trash", fn=self.forget)
        tools.addWidget(self.clear)
        outer.addLayout(tools)
        self.view = table(
            ["Source file", "Operation", "Status", "Finished", "Size"], [0, 154, 110, 147, 95]
        )
        self.view.setAccessibleName("Conversion history")
        outer.addWidget(self.view, 1)
        self.empty = label("Completed jobs will appear here.", "hint", True)
        outer.addWidget(self.empty)
        self.notes = label("", "small", True)
        self.notes.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notes.setMaximumHeight(84)
        outer.addWidget(self.notes)
        actions = row()
        self.count = label("", "small")
        actions.addWidget(self.count, 1)
        self.again = button("Add to queue", "refresh", fn=self.requeue)
        self.folder = button("Show folder", "folder", fn=self.show_folder)
        self.open = button("Open file", "external", "primary", self.open_file)
        for btn in (self.again, self.folder, self.open):
            actions.addWidget(btn)
        outer.addLayout(actions)
        self.view.itemSelectionChanged.connect(self.selection)
        self.view.cellDoubleClicked.connect(lambda *_: self.open_file())
        self.search.textChanged.connect(self.refresh)
        self.ctrl.history_changed.connect(self.if_visible)
        self.refresh()

    def if_visible(self):
        if self.isVisible():
            self.refresh()

    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)

    def refresh(self, *_):
        query = self.search.text().lower()
        jobs = self.ctrl._history(self.ctrl.journal.list) or []
        self.records = [
            j
            for j in jobs
            if query
            in " ".join([*j["spec"]["paths"], j["spec"]["route"], j["state"], j["output"] or ""]).lower()
        ]
        self.view.clearContents()
        self.view.setRowCount(len(self.records))
        for n, job in enumerate(self.records):
            paths = job["spec"]["paths"]
            name = Path(paths[0]).name + (f" +{len(paths) - 1}" if len(paths) > 1 else "")
            when = (
                datetime.fromtimestamp(job["finished"]).strftime("%b %d, %I:%M %p")
                if job["finished"]
                else "—"
            )
            fill_row(
                self.view,
                n,
                [
                    name,
                    job["spec"]["route"].replace(":", " → "),
                    job["state"],
                    when,
                    size_label(job["size"]) if job["size"] else "—",
                ],
            )
            self.view.item(n, 0).setToolTip("\n".join(paths))
        self.empty.setVisible(not self.records)
        self.empty.setText(
            "No matching jobs."
            if jobs
            else "No jobs recorded yet. History can be turned off in Preferences."
        )
        skipped = self.ctrl.journal.skipped_records
        extra = f" · {skipped} unreadable" if skipped else ""
        self.count.setText(f"{len(self.records)} recent jobs{extra}")
        self.clear.setEnabled(bool(jobs or skipped))
        if self.records:
            self.view.selectRow(0)
        self.selection()

    def current(self):
        n = self.view.currentRow()
        return self.records[n] if 0 <= n < len(self.records) else None

    def selection(self):
        job = self.current()
        self.again.setEnabled(bool(job))
        out = job and job["output"]
        self.open.setEnabled(bool(out))
        self.folder.setEnabled(bool(out))
        self.notes.setText((out or "") + ("\n" if out else "") + (job.get("detail") or "") if job else "")
        self.notes.setToolTip(self.notes.text())

    def requeue(self):
        if job := self.current():
            self.restore.emit(job["spec"])

    def open_file(self):
        job = self.current()
        if job and job["output"]:
            open_path(self, job["output"])

    def show_folder(self):
        open_path(self, Path(self.current()["output"]).parent)

    def forget(self):
        if (
            QMessageBox.question(
                self, "Clear history?", "Remove local job records? Converted files will stay in place."
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.ctrl._history(self.ctrl.journal.clear)
            self.refresh()


class Engines(QWidget):
    def __init__(self, ctrl):
        super().__init__()
        self.ctrl = ctrl
        self.pending = None
        self.records = []
        outer = page_header(
            self, "Engines & models", "Check local capabilities and manage offline recognition models."
        )
        tabs = QTabWidget()
        outer.addWidget(tabs)
        self.tabs = tabs
        components = QWidget()
        layout = box(components, margins=(0, 16, 0, 0), gap=12)
        self.engines = table(["Component", "Status", "Capabilities"], [198, 130, 0])
        self.engines.setAccessibleName("Engine checks")
        layout.addWidget(self.engines, 1)
        self.summary = label("", "hint", True)
        layout.addWidget(self.summary)
        actions = row()
        self.report = button("Diagnostics", "info", fn=self.details)
        self.refresh_btn = button("Refresh engines", "refresh", "primary", self.ctrl.discover)
        actions.addWidget(self.report)
        actions.addStretch()
        actions.addWidget(self.refresh_btn)
        layout.addLayout(actions)
        tabs.addTab(components, "Components")
        models = QWidget()
        layout = box(models, margins=(0, 16, 0, 0), gap=12)
        controls = row()
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Search language or model")
        self.filter.setClearButtonEnabled(True)
        controls.addWidget(self.filter, 1)
        self.family = QComboBox()
        self.family.addItems(["All models", "Whisper", "Tesseract", "Sherpa ONNX"])
        controls.addWidget(self.family)
        layout.addLayout(controls)
        self.listing = table(["Model", "Engine", "Size", "Location"], [0, 160, 114, 176])
        self.listing.setAccessibleName("Available model packages")
        layout.addWidget(self.listing, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.notice = label("", "hint", True)
        layout.addWidget(self.notice)
        buttons = row()
        buttons.addWidget(button("Model folder", "folder", fn=self.open_directory))
        buttons.addStretch()
        self.stop = button("Cancel download", "stop", "danger", self.cancel)
        self.stop.hide()
        self.remove = button("Remove", "trash", "danger", self.remove_model)
        self.install = button("Download", "download", "primary", self.download)
        for w in (self.remove, self.stop, self.install):
            buttons.addWidget(w)
        layout.addLayout(buttons)
        tabs.addTab(models, "Models")
        self.listing.itemSelectionChanged.connect(self.selection)
        self.ctrl.capabilities.connect(self.refresh)
        self.filter.textChanged.connect(self.populate)
        self.family.currentIndexChanged.connect(self.populate)
        self.download_progress.connect(self.update_progress)
        self.refresh()

    download_progress = Signal(float, str)

    def refresh(self):
        t = self.ctrl.tools
        self.refresh_btn.setEnabled(not self.ctrl.discovering and not self.pending)
        self.refresh_btn.setText("Checking…" if self.ctrl.discovering else "Refresh engines")
        self.report.setEnabled(bool(t))
        self.populate()
        if not t:
            self.summary.setText(
                "Checking local components…"
                if self.ctrl.discovering
                else "Engine check failed. Retry to see installed components."
            )
            return
        model_data = t["models"]
        hardware = (
            ", ".join(t["hardware"]) or "No GPU encoders passed a test. CPU encoding remains available."
        )
        rows = [
            (
                "FFmpeg & FFprobe",
                t["ffmpeg"],
                f"{len(t['encoders'])} encoders  ·  {len(t['decoders'])} decoders",
            ),
            ("Hardware encoding", t["hardware"], hardware),
            ("Whisper", t["faster_whisper"], ", ".join(model_data["whisper"]) or "Install a model"),
            ("Tesseract", t["tesserocr"], ", ".join(model_data["ocr"]) or "Install a language"),
            (
                "Subtitle pictures",
                t.get("bitmap_subtitles"),
                ", ".join(
                    label
                    for codec, label in (("pgssub", "Blu-ray PGS"), ("dvdsub", "DVD / VobSub"))
                    if codec in t.get("bitmap_subtitles", [])
                )
                or "Restore the PyAV subtitle decoders",
            ),
            ("Narration", t["voices"], f"{len(t['voices'])} local voices"),
            (
                "Speaker labels",
                "diarization" in model_data["neural"],
                "Local diarization with Sherpa ONNX",
            ),
            ("Pillow", t["image_in"], f"{len(t['image_in'])} registered readers"),
            ("PDFium", t["pypdfium2"], "Page rendering, text extraction and verification"),
            ("Pandoc", t["pandoc"], f"{len(t['readers'])} readers  ·  {len(t['writers'])} writers"),
            ("Arrow", t["pyarrow"], "Parquet and Arrow IPC tables"),
            (
                "libarchive",
                t.get("libarchive"),
                (
                    f"{t['libarchive']}  ·  Additional archive readers"
                    if t.get("libarchive")
                    else "Restore the optional archive library for RAR, CAB and other formats"
                ),
            ),
            (
                "LibreOffice",
                t["soffice"],
                t["soffice"] or "Install LibreOffice for native Office layout and legacy files",
            ),
            (
                "FluidSynth",
                t["fluidsynth"],
                t["fluidsynth"] or "Optional SoundFont rendering for MIDI scores",
            ),
        ]
        self.engines.setRowCount(len(rows))
        for i, (name, value, detail) in enumerate(rows):
            fill_row(self.engines, i, [name, "Ready" if value else "Unavailable", detail])
            self.engines.item(i, 1).setForeground(QColor(C["accent" if value else "hint"]))
        self.summary.setText(
            "\n".join(t["issues"])
            or "Counts describe the installed engines. The output picker checks each file and hides incompatible routes. "
            "Add optional executables to PATH or the app’s tools folder, then refresh."
        )

    def details(self):
        Details(
            self, "Local engine diagnostics", json.dumps(self.ctrl.tools, indent=2, ensure_ascii=False)
        ).exec()

    def populate(self, *_):
        self.records = []
        query = self.filter.text().casefold()
        installed = self.ctrl.tools.get("models", {"ocr": {}, "whisper": {}})
        for n, (family, engine) in enumerate(
            [("whisper", "Whisper"), ("ocr", "Tesseract"), ("neural", "Sherpa ONNX")], 1
        ):
            if self.family.currentIndex() not in (0, n):
                continue
            for key in neural.PACKS if family == "neural" else catalogue()[family]:
                title = key.capitalize() if family == "whisper" else f"{NAMES.get(key, key)}  ·  {key}"
                if family == "neural":
                    title = neural.TITLES[key]
                if query not in f"{title} {engine}".casefold():
                    continue
                size = (
                    sum(v[1] for v in neural.PACKS[key])
                    if family == "neural"
                    else sum(v["size"] for v in model_files(family, key).values())
                )
                location = installed.get(family, {}).get(key, "Available")
                if location != "Installed" and (DATA / "models" / family / key).is_dir():
                    location = "Incomplete"
                self.records.append((family, key, title, engine, size, location))
        self.listing.clearContents()
        self.listing.setRowCount(len(self.records))
        for i, (_, _, title, engine, size, location) in enumerate(self.records):
            fill_row(self.listing, i, [title, engine, size_label(size), location])
        if self.records:
            self.listing.selectRow(0)
        self.selection()

    def current(self):
        n = self.listing.currentRow()
        return self.records[n] if 0 <= n < len(self.records) else None

    def selection(self):
        item = self.current()
        busy = self.pending is not None
        self.stop.setVisible(busy)
        self.progress.setVisible(busy)
        self.install.setVisible(not busy)
        removable = bool(not busy and item and item[-1] in {"Installed", "Incomplete"})
        self.remove.setVisible(removable)
        self.remove.setEnabled(removable)
        self.install.setEnabled(bool(not busy and item and item[-1] == "Available"))
        if not busy:
            self.notice.setText(
                "Downloads connect to Hugging Face or GitHub and verify SHA-256 checksums. "
                "Conversions stay on this computer. Only app-installed models can be removed here."
            )

    def open_directory(self):
        item = self.current()
        path = (
            (neural.locate(item[1]) if item[0] == "neural" else model_location(*item[:2]))
            if item
            else None
        )
        if not path:
            path = DATA / "models"
            path.mkdir(parents=True, exist_ok=True)
        open_path(self, path)

    def cancel(self):
        if self.pending:
            self.pending.set()

    def update_progress(self, value, message):
        if self.pending:
            self.notice.setText(message)
            self.progress.setValue(round(value * 1000))

    def download(self):
        item = self.current()
        if not item or self.pending or item[-1] != "Available":
            return
        family, key, name, engine, size, _ = item
        host = "Hugging Face" if family == "whisper" else "GitHub"
        answer = QMessageBox.question(
            self,
            "Download model?",
            f"Download {engine} {name} ({size_label(size)}) from {host}? "
            "Your internet connection will be used. No input files will be sent.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.pending = threading.Event()
        self.selection()
        self.update_progress(0, f"Connecting to {host}…")
        self.refresh_btn.setEnabled(False)
        self.ctrl.tasks.submit(
            lambda: client.call(
                "install",
                {"kind": family, "name": key},
                self.download_progress.emit,
                self.pending,
                timeout=7200,
            ),
            self.downloaded,
        )

    def downloaded(self, data, exc):
        self.pending = None
        if exc and not isinstance(exc, Cancelled):
            error(self, "Model installation failed", exc, getattr(exc, "detail", ""))
        elif not exc:
            self.ctrl.alert.emit("Model verified and installed.")
        self.ctrl.discover()

    def remove_model(self):
        item = self.current()
        if not item or item[-1] not in {"Installed", "Incomplete"}:
            return
        if self.ctrl.active:
            return error(self, "Jobs active", "Finish active jobs before removing a model.")
        if (
            QMessageBox.question(
                self, "Remove model?", f"Remove the app-installed {item[2]} data from this PC?"
            )
            == QMessageBox.StandardButton.Yes
        ):
            try:
                if item[0] == "neural":
                    neural.remove(item[1])
                else:
                    uninstall(item[0], item[1])
            except (OSError, ValueError, client.Problem) as exc:
                error(self, "Could not remove model", exc)
            self.ctrl.discover()


class Preferences(QWidget):
    saved = Signal()

    def __init__(self, ctrl):
        super().__init__()
        self.ctrl = ctrl
        storage = (
            "Local storage unavailable. Changes last only for this session."
            if ctrl.journal.volatile
            else "Changes apply to new jobs. Your settings are stored on this PC."
        )
        outer = page_header(self, "Preferences", storage)
        body = QWidget()
        contents = box(body, margins=(0, 5, 12, 10), gap=16)
        self.controls = {}
        contents.addWidget(label("Appearance and files", "h3"))
        self.theme = QComboBox()
        self.theme.addItems(THEMES)
        self.theme.setCurrentText(ctrl.prefs["theme"])
        self.theme.setAccessibleName("Color theme")
        self.theme.setFixedWidth(200)
        line = row()
        line.addWidget(label("Color theme"), 1)
        line.addWidget(self.theme)
        contents.addLayout(line)
        self.theme.currentTextChanged.connect(lambda v: self.save("theme", v))
        self.path = button("", "folder", fn=self.choose_folder)
        self.path.setToolTip(ctrl.prefs["directory"])
        self.path.setText(elide(self.path, ctrl.prefs["directory"] or "Beside each source", 270, True))
        line = row()
        line.addWidget(label("Default destination"), 1)
        line.addWidget(self.path)
        line.addWidget(mini("refresh", "Reset default destination", lambda: self.location("")))
        contents.addLayout(line)
        for name, text in [
            ("previews", "Show local file previews"),
            ("recursive", "Include subfolders on folder import"),
            (
                "history",
                "Keep history for this session"
                if ctrl.journal.volatile
                else "Save conversion history on this PC",
            ),
        ]:
            w = QCheckBox(text)
            w.setChecked(ctrl.prefs[name])
            w.toggled.connect(lambda enabled, key=name: self.save(key, enabled))
            self.controls[name] = w
            contents.addWidget(w)
        contents.addWidget(divider())
        contents.addWidget(label("Processing limits", "h3"))
        for name, text, suffix, step in [
            ("workers", "Parallel conversions", "", 1),
            ("threads", "CPU threads per supported engine", "", 1),
            ("memory", "Memory ceiling per Windows job", " MB", 512),
            ("timeout", "Time limit per job", " min", 5),
        ]:
            line = row()
            w = QSpinBox()
            w.setRange(*LIMITS[name])
            w.setValue(ctrl.prefs[name])
            w.setSingleStep(step)
            w.setSuffix(suffix)
            if name == "timeout":
                w.setSpecialValueText("No time limit")
            w.setFixedWidth(200)
            w.setAccessibleName(text)
            w.valueChanged.connect(lambda v, k=name: self.save(k, v))
            line.addWidget(label(text), 1)
            line.addWidget(w)
            contents.addLayout(line)
            self.controls[name] = w
        contents.addWidget(
            label(
                "Speech recognition runs one job at a time to limit GPU memory use. "
                "Some native libraries manage their own CPU threads.",
                "small",
                True,
            )
        )
        contents.addWidget(divider())
        tail = row()
        tail.addWidget(label(f"Universal Converter  {__version__}", "small"), 1)
        tail.addWidget(button("Data folder", "folder", fn=lambda: open_path(self, DATA)))
        tail.addWidget(button("User guide", "file", fn=self.guide, hint="User guide · F1"))
        contents.addLayout(tail)
        contents.addStretch()
        outer.addWidget(scroll(body), 1)

    def choose_folder(self):
        directory = QFileDialog.getExistingDirectory(
            self, "Default destination", self.ctrl.prefs["directory"]
        )
        if directory:
            self.location(directory)

    def location(self, value):
        self.path.setText(elide(self.path, value or "Beside each source", 270, True))
        self.path.setToolTip(value)
        self.ctrl.directory = value
        self.save("directory", value)

    def save(self, key, value):
        self.ctrl.prefs[key] = value
        self.ctrl._history(self.ctrl.journal.set, "preferences", self.ctrl.prefs)
        if key == "workers":
            self.ctrl.pump()
        self.saved.emit()

    def guide(self):
        doc = ROOT / "docs" / "USER_GUIDE.md"
        try:
            guide = doc.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return error(
                self, "Missing guide", "Restore the documentation included in the application folder."
            )
        dialog = GuideDialog(self, guide)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()
