"""Desktop conversion workflow and file inspector."""

from __future__ import annotations

import base64
import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QLineEdit,
    QMenu,
    QProgressBar,
    QSizePolicy,
    QStackedWidget,
    QWidget,
)

from .. import client
from ..domain import size_label
from ..registry import combined_routes, common_routes, fields
from .art import DropPanel, FileArt, QuickTask
from .dialogs import Details, FormatDialog, OptionsDialog, RawDialog
from .jobs import ACTIVE, ENDING
from .queue_table import QueueTable
from .style import box, button, divider, elide, error, icon, label, mini, row, scroll


def open_path(parent, path):
    if not Path(path).exists() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
        error(
            parent,
            "Could not open",
            "The item may have been moved, or no application is associated with this format.",
        )


class Inspector(QWidget):
    def __init__(self, pane):
        super().__init__()
        self.pane = pane
        self.ctrl = pane.ctrl
        self.entry = None
        self.setMinimumWidth(260)
        self.setMaximumWidth(325)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        wrap = box(self)
        panel = QWidget()
        outer = box(panel, margins=(18, 2, 6, 7), gap=8)
        top = row()
        self.heading = label("File details", "h3")
        top.addWidget(self.heading, 1)
        top.addWidget(mini("info", "File information and verification", self.details))
        outer.addLayout(top)
        self.image = label("", "preview")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumWidth(0)
        self.image.setFixedHeight(120)
        self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        outer.addWidget(self.image)
        self.excerpt = label("", "hint", True)
        self.excerpt.setMaximumHeight(106)
        self.excerpt.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.excerpt)
        self.desc = label("", "small", True)
        outer.addWidget(self.desc)
        self.notice = label("", "warn", True)
        outer.addWidget(self.notice)
        self.out_label = label("Convert to", "strong")
        outer.addWidget(self.out_label)
        self.picker = button("", "down", "picker", self.pick)
        self.picker.setAccessibleName("Choose output format")
        self.picker.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.picker.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        outer.addWidget(self.picker)
        self.op = label("", "small", True)
        outer.addWidget(self.op)
        self.options = button("Conversion settings", "settings", fn=self.configure)
        outer.addWidget(self.options)
        self.apply = button("Apply to compatible files", "copy", "link", self.apply_others)
        outer.addWidget(self.apply)
        self.renamer = QLineEdit()
        self.renamer.setAccessibleName("Output filename without extension")
        self.renamer.setMaxLength(180)
        self.renamer.textEdited.connect(self.rename)
        self.filename_label = label("Output name", "strong")
        outer.addWidget(self.filename_label)
        name_line = row()
        name_line.addWidget(self.renamer, 1)
        self.extension = label("", "small")
        name_line.addWidget(self.extension)
        outer.addLayout(name_line)
        self.location = button("Set a different folder", "folder", "quiet", self.set_directory)
        self.location.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        outer.addWidget(self.location)
        self.status = label("", "hint", True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        outer.addWidget(self.progress)
        self.access = QWidget()
        access = row(self.access, gap=6)
        access.addWidget(button("Open file", "external", "primary", self.open_result), 1)
        access.addWidget(button("Folder", "folder", fn=self.open_folder))
        outer.addWidget(self.access)
        self.editor = button("Edit transcript", "editor", fn=self.edit_transcript)
        outer.addWidget(self.editor)
        self.action = button("Retry", fn=self.act)
        outer.addWidget(self.action)
        outer.addStretch()
        wrap.addWidget(scroll(panel))

    def display(self, item):
        self.entry = item
        self.setVisible(item is not None)
        if not item:
            return
        self.heading.setText(elide(self.heading, item.name, 206, True))
        self.heading.setToolTip("\n".join(str(p) for p in item.paths))
        info = item.info
        self.desc.setText(info.summary if info else "")
        self.desc.setVisible(bool(info))
        self.excerpt.hide()
        self.image.hide()
        if info and self.ctrl.prefs["previews"]:
            if item.thumbnail:
                self.show_image(item.thumbnail)
            elif info.kind in (
                "image",
                "pdf",
                "camera",
                "video",
                "audio",
                "comic",
                "codec-image",
                "bitmap-subtitle",
                "fixed",
            ):
                if not item.preview_started:
                    item.preview_started = True

                    def done(data, issue):
                        if data:
                            item.thumbnail = data
                            if self.entry is item and self.ctrl.prefs["previews"]:
                                self.show_image(data)

                    self.ctrl.tasks.submit(
                        lambda: client.preview(info, self.ctrl.tools, item.event), done
                    )
            elif sample := info.details.get("excerpt"):
                self.excerpt.setText(sample[:165].strip())
                self.excerpt.show()
        if len(item.sources) > 1:
            self.desc.setText(f"{len(item.sources)} inputs in queue order")
        self.notice.setVisible(bool(info and info.warnings))
        self.notice.setText("\n".join(info.warnings) if info else "")
        done = item.state == "Complete"
        self.out_label.setVisible(bool(info))
        self.picker.setVisible(bool(info))
        self.picker.setEnabled(item.editing)
        self.picker.setText(
            elide(
                self.picker,
                (
                    f"{item.route.group}   ·   {item.route.suffix.upper()}"
                    if item.route
                    else "Choose format"
                ),
                206,
            )
        )
        self.picker.setToolTip(item.route.label if item.route else "Choose output format")
        self.op.setVisible(bool(item.route))
        self.op.setText(
            (item.route.label + ("\n" + item.route.note if item.route.note else "")) if item.route else ""
        )
        self.options.setVisible(
            bool(item.route and item.editing and not done and fields(info, item.route, self.ctrl.tools))
        )
        self.options.setText("Conversion settings" + ("  •" if item.opts else ""))
        self.apply.setVisible(
            bool(self.options.isVisibleTo(self) and len(self.ctrl.entries) > 1 and len(item.sources) == 1)
        )
        editable = bool(item.route and item.editing and not done)
        for w in (self.renamer, self.filename_label, self.extension, self.location):
            w.setVisible(editable)
        if not self.renamer.hasFocus() or self.renamer.text() != item.stem:
            self.renamer.setText(item.stem)
        self.renamer.setPlaceholderText(item.paths[0].stem + (" combined" if len(item.paths) > 1 else ""))
        self.extension.setText("." + item.route.suffix if item.route else "")
        self.location.setText(
            elide(
                self.location,
                Path(item.directory).name if item.directory else "Set a different folder",
                184,
                True,
            )
        )
        self.location.setToolTip(item.directory or "Override the batch destination for this item")
        self.progress.setVisible(item.state in ACTIVE)
        self.access.setVisible(done)
        self.editor.setVisible(self.is_caption(item))
        self.action.setVisible(item.state in ACTIVE | ENDING | {"Unavailable"})
        self.action.setEnabled(item.state != "Stopping")
        self.action.setText(
            "Cancel job"
            if item.state in ACTIVE
            else "Change conversion"
            if done
            else "Check engines"
            if item.state == "Unavailable"
            else "Retry"
        )
        self.update_progress(item)

    def update_progress(self, item):
        if item is not self.entry:
            return
        self.status.setVisible(item.state != "Ready")
        self.status.setText(item.message or item.state)
        if item.result:
            self.status.setText(
                f"Verified  ·  {size_label(item.result.size)}  ·  {item.result.seconds:.1f} s\n"
                f"{Path(item.result.path).name}" + ("\n" + item.message if item.message else "")
            )
            self.status.setToolTip(item.result.path)
        else:
            self.status.setToolTip(item.detail or item.message)
        self.progress.setValue(round(1000 * item.progress))

    def show_image(self, data):
        pixmap = QPixmap()
        if pixmap.loadFromData(base64.b64decode(data)):
            image = pixmap.scaled(
                490, 226, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            image.setDevicePixelRatio(2)
            self.image.setPixmap(image)
            self.image.show()

    @staticmethod
    def has_timed_result(item):
        from ..engines.captions import TIMED

        return bool(
            item.result
            and (
                item.route.suffix in TIMED
                or item.route.suffix == "json"
                and item.result.verification.get("segments")
            )
        )

    def is_caption(self, item):
        return self.has_timed_result(item) or bool(
            item.info and item.info.kind in ("subtitle", "transcript")
        )

    def edit_transcript(self):
        entry = self.entry
        source = Path(entry.result.path) if self.has_timed_result(entry) else entry.paths[0]

        recording = None
        if entry.result and entry.info and entry.info.streams("audio"):
            settings = entry.request.options if entry.request else entry.opts
            offset = settings.get("start", 0.0)
            if entry.result.verification.get("time_origin") == "source":
                offset = 0.0
            recording = (entry.info, settings.get("audio_stream"), offset)
        self.pane.edit_requested.emit(str(source), recording)

    def details(self):
        entry = self.entry
        data = {"Inputs": [str(p) for p in entry.paths]}
        if entry.info:
            data.update(
                Detection=entry.info.evidence,
                Format=entry.info.fmt,
                **{k: v for k, v in entry.info.details.items() if k != "excerpt"},
            )
        if entry.result:
            data.update(Output=entry.result.path, Verification=entry.result.verification)
        if entry.message:
            data.update(Message=entry.message, Details=entry.detail)
        Details(self, "File details", json.dumps(data, indent=2, ensure_ascii=False)).exec()

    def pick(self):
        self.pane.choose(self.entry)

    def configure(self):
        item = self.entry
        if not item or not item.route or not item.editing:
            return
        dlg = OptionsDialog(
            self,
            item.info,
            item.route,
            self.ctrl.tools,
            item.opts,
            self.ctrl.journal,
            controller=self.ctrl,
        )
        if dlg.exec():
            self.ctrl.edit(item, opts=dlg.values)
        dlg.deleteLater()

    def apply_others(self):
        item = self.entry
        opts = {
            k: v
            for k, v in item.opts.items()
            if k
            not in (
                "video_stream",
                "audio_stream",
                "subtitle_stream",
                "page",
                "pages",
                "frame",
                "input_encoding",
                "subsong",
            )
        }
        n = 0
        for other in self.ctrl.entries:
            if other is not item and other.state == "Ready" and len(other.sources) == 1:
                route = next(
                    (
                        r
                        for r in other.choices(self.ctrl.tools)
                        if r.key == item.route.key and not r.requires
                    ),
                    None,
                )
                if route:
                    other.route = route
                    self.ctrl.edit(other, route, self.ctrl.shared_options(other, opts))
                    n += 1
        self.ctrl.alert.emit(f"Applied {item.route.label} to {n} other compatible file(s).")

    def rename(self, value):
        if self.entry:
            self.entry.stem = value

    def set_directory(self):
        entry = self.entry
        folder = QFileDialog.getExistingDirectory(
            self, "Output folder for this file", entry.directory or self.ctrl.directory
        )
        if folder:
            entry.directory = folder
            self.display(entry)

    def act(self):
        if self.entry.state in ACTIVE:
            self.ctrl.cancel([self.entry])
        elif self.entry.state == "Unavailable":
            self.pane.engines_requested.emit()
        elif self.entry.state == "Complete":
            self.ctrl.edit(self.entry)
        else:
            self.ctrl.retry(self.entry)

    def open_result(self):
        open_path(self, self.entry.result.path)

    def open_folder(self):
        open_path(self, Path(self.entry.result.path).parent)


class ConvertPane(QWidget):
    edit_requested = Signal(str, object)
    engines_requested = Signal()

    def __init__(self, controller):
        super().__init__()
        self.ctrl = controller
        outer = box(self, margins=(28, 23, 28, 21), gap=16)
        head = row(gap=11)
        self.title = label("Convert files", "title")
        self.count = label("", "count")
        head.addWidget(self.title)
        head.addWidget(self.count)
        head.addStretch()
        self.add = button("Add files", "plus", "primary", self.pick_files, "Choose files  ·  Ctrl+O")
        head.addWidget(self.add)
        self.raw_import = button("Import raw media…", role="link", fn=self.pick_raw)
        head.addWidget(self.raw_import)
        self.add_other = mini("more", "More import options", self.add_menu)
        head.addWidget(self.add_other)
        outer.addLayout(head)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.stack.addWidget(self.empty_page())
        self.stack.addWidget(self.loaded_page())
        outer.addWidget(divider())
        footer = row(gap=8)
        folder = mini("folder", "Choose batch output folder", self.location)
        footer.addWidget(folder)
        path = box(gap=2)
        path.addWidget(label("Save to", "micro"))
        self.path = label("", "strong")
        self.path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        path.addWidget(self.path)
        footer.addLayout(path, 1)
        self.browse = button("Change…", role="link", fn=self.location)
        footer.addWidget(self.browse)
        self.reset_folder = mini("refresh", "Use Converted beside each source", self.reset_destination)
        footer.addWidget(self.reset_folder)
        footer.addSpacing(15)
        self.pause = mini("pause", "Pause after running jobs", self.toggle_pause)
        self.stop = mini("stop", "Cancel all pending and running jobs", self.cancel_all)
        footer.addWidget(self.pause)
        footer.addWidget(self.stop)
        self.run = button("Convert", "convert", "primary", self.convert)
        self.run.setFixedHeight(42)
        self.run.setMinimumWidth(139)
        footer.addWidget(self.run)
        outer.addLayout(footer)
        self.ctrl.stats.connect(self.stats)
        self.ctrl.changed.connect(self.changed)
        self.ctrl.rows_changed.connect(self.reset_rows)
        self.ctrl.imported.connect(self.table.focus)
        self.ctrl.capabilities.connect(self.stats)
        self.stats()
        self._shortcuts = []
        for sequence, fn in [
            ("Ctrl+O", self.pick_files),
            ("Ctrl+Shift+O", self.pick_folder),
            ("Ctrl+Return", self.convert),
            ("Ctrl+E", self.panel.configure),
        ]:
            s = QShortcut(
                QKeySequence(sequence), self, context=Qt.ShortcutContext.WidgetWithChildrenShortcut
            )
            s.activated.connect(fn)
            self._shortcuts.append(s)

    def empty_page(self):
        empty = QWidget()
        layout = box(empty, gap=13)
        drop = self.drop_panel = DropPanel()
        center = box(drop, margins=(12, 13, 12, 17), gap=7)
        center.addStretch(2)
        self.artwork = FileArt()
        center.addWidget(self.artwork, 0, Qt.AlignmentFlag.AlignCenter)
        center.addWidget(label("Drop files or folders here", "headline"), 0, Qt.AlignmentFlag.AlignCenter)
        center.addWidget(
            label("Mix formats and set a different output for each file.", "muted"),
            0,
            Qt.AlignmentFlag.AlignCenter,
        )
        center.addSpacing(9)
        buttons = row(gap=10)
        buttons.addStretch()
        buttons.addWidget(button("Choose files", "plus", "primary", self.pick_files))
        buttons.addWidget(button("Add folder", "folder", fn=self.pick_folder))
        buttons.addStretch()
        center.addLayout(buttons)
        center.addStretch(3)
        drop.setMinimumHeight(254)
        layout.addWidget(drop, 1)
        layout.addSpacing(4)
        layout.addWidget(label("Start with a task", "h3"))
        tasks = QGridLayout()
        tasks.setHorizontalSpacing(14)
        tasks.setVerticalSpacing(11)
        for n, (key, title, description, fg, bg, intent) in enumerate(
            [
                (
                    "audio",
                    "Transcribe speech",
                    "Audio or video to text and captions",
                    "plum",
                    "mauve",
                    "transcribe:json",
                ),
                (
                    "scan",
                    "Recognize text",
                    "Scans and images to searchable PDF",
                    "blue",
                    "sky",
                    "ocr:pdf",
                ),
                (
                    "voice",
                    "Read aloud",
                    "Documents and ebooks to speech",
                    "accent",
                    "soft",
                    "narrate:wav",
                ),
                (
                    "combine",
                    "Combine files",
                    "Merge PDFs, images or recordings",
                    "warn",
                    "amber",
                    "combine",
                ),
            ]
        ):
            tasks.addWidget(
                QuickTask(
                    key, title, description, fg, bg, lambda checked=False, val=intent: self.task(val)
                ),
                n // 2,
                n % 2,
            )
        layout.addLayout(tasks)
        return empty

    def loaded_page(self):
        pane = QWidget()
        layout = row(pane, gap=3)
        left = box(gap=9)
        tools = row(gap=4)
        self.batch = button("Set output", "settings", "quiet", self.choose_shared)
        self.combine_btn = button("Combine", "combine", "quiet", self.combine)
        self.clear_btn = mini("trash", "Remove all finished files", self.clear_finished)
        self.menu = mini("more", "Queue actions", self.queue_menu)
        tools.addWidget(self.batch)
        tools.addWidget(self.combine_btn)
        tools.addStretch()
        tools.addWidget(self.clear_btn)
        tools.addWidget(self.menu)
        left.addLayout(tools)
        self.table = QueueTable(self.ctrl)
        self.panel = Inspector(self)
        self.panel.setFixedWidth(304)
        self.table.focus_entry.connect(self.focus)
        self.table.action.connect(self.action)
        self.table.choose.connect(self.choose)
        self.table.delete_items.connect(self.remove_selected)
        self.table.menu_requested.connect(self.queue_menu)
        left.addWidget(self.table, 1)
        self.summary = label("", "small")
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        left.addWidget(self.summary)
        layout.addLayout(left, 1)
        layout.addWidget(divider(True))
        layout.addWidget(self.panel)
        return pane

    def task(self, name):
        files, _ = QFileDialog.getOpenFileNames(self, "Choose files", "", "All files (*)")
        if files:
            if name == "combine":
                self.wait_combine = set(str(Path(f).absolute()) for f in files)
                if len(files) < 2:
                    self.ctrl.alert.emit("Add at least two files to combine.")
                    self.wait_combine.clear()
                self.ctrl.import_paths(files)
            else:
                self.ctrl.import_paths(files, name)

    def add_menu(self):
        menu = QMenu(self)
        menu.addAction("Add files…", self.pick_files)
        menu.addAction("Add folder…", self.pick_folder)
        menu.addAction("Import raw audio or video…", self.pick_raw)
        menu.exec(self.add_other.mapToGlobal(self.add_other.rect().bottomLeft()))

    def pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Choose files", "", "All files (*)")
        self.ctrl.import_paths(files)

    def pick_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose folder")
        if folder:
            self.ctrl.import_paths([folder])

    def pick_raw(self):
        dlg = RawDialog(self)
        if dlg.exec():
            file, _ = QFileDialog.getOpenFileName(self, "Choose raw media")
            if file:
                self.ctrl.import_paths([file], raw=dlg.values())

    def location(self):
        folder = QFileDialog.getExistingDirectory(self, "Save converted files to", self.ctrl.directory)
        if folder:
            self.ctrl.directory = folder
            self.path_label()

    def reset_destination(self):
        self.ctrl.directory = ""
        self.path_label()

    def path_label(self):
        text = self.ctrl.directory or "Converted folder beside each source"
        self.path.setToolTip(text)
        self.path.setText(elide(self.path, text, max(145, self.path.width() - 2), True))
        self.reset_folder.setVisible(bool(self.ctrl.directory))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "artwork"):
            compact = self.height() < 640
            self.artwork.setVisible(not compact)
            self.drop_panel.setMinimumHeight(144 if compact else 254)
        QTimer.singleShot(0, self.path_label)

    def reset_rows(self):
        self.stack.setCurrentIndex(int(bool(self.ctrl.entries)))
        if self.ctrl.entries and self.table.current() is None:
            self.table.focus(self.ctrl.entries[0])
        elif not self.ctrl.entries:
            self.panel.display(None)
        self.stats()

    def stats(self):
        entries = self.ctrl.entries
        total = len(entries)
        ready = sum(i.state == "Ready" for i in entries)
        active = len(self.ctrl.active)
        done = sum(i.state == "Complete" for i in entries)
        reading = sum(i.state == "Reading" for i in entries)
        pending = bool(reading or self.ctrl.folders)
        self.title.setText("Conversion queue" if total else "Convert files")
        self.count.setVisible(bool(total))
        self.count.setText(str(total))
        self.add.setVisible(bool(total))
        self.raw_import.setVisible(not total)
        self.add_other.setVisible(bool(total))
        self.batch.setEnabled(ready > 0)
        self.combine_btn.setEnabled(sum(i.state == "Ready" and len(i.paths) == 1 for i in entries) > 1)
        self.clear_btn.setEnabled(any(i.state in ENDING for i in entries))
        self.run.setVisible(bool(total))
        self.run.setEnabled(bool(ready and not pending and not self.ctrl.closing))
        self.run.setText(
            "Reading…" if pending else (f"Convert {ready} files" if ready > 1 else "Convert")
        )
        self.run.setToolTip("Convert ready files  ·  Ctrl+Enter")
        self.pause.setVisible(bool(active or self.ctrl.paused))
        self.stop.setVisible(bool(active))
        self.path_label()
        issues = total - ready - active - done - reading
        summary = [
            f"{n} {name}"
            for n, name in [
                (reading, "reading"),
                (ready, "ready"),
                (active, "in progress"),
                (done, "complete"),
                (issues, "needs attention" if issues == 1 else "need attention"),
            ]
            if n
        ]
        if self.ctrl.paused:
            summary.insert(0, "Queue paused")
        self.summary.setText("  ·  ".join(summary))
        if getattr(self, "wait_combine", None) and not pending:
            items = [e for e in entries if str(e.paths[0]) in self.wait_combine and e.state == "Ready"]
            self.wait_combine = None
            if len(items) > 1:
                QTimer.singleShot(0, lambda: self.combine_items(items))
            else:
                self.ctrl.alert.emit("Two or more readable files are needed to combine.")

    def focus(self, item):
        self.panel.display(item)

    def changed(self, item):
        if item is self.panel.entry:
            if item.state == "Converting" and self.panel.progress.isVisibleTo(self.panel):
                self.panel.update_progress(item)
            else:
                self.panel.display(item)

    def action(self, item):
        if item.state in ACTIVE:
            self.ctrl.cancel([item])
        else:
            self.ctrl.remove([item])

    def choose(self, item):
        if not item or not item.editing or not item.info:
            return
        choices = item.choices(self.ctrl.tools)
        if not choices:
            self.ctrl.alert.emit(item.message or "No routes are available.")
            return
        dlg = FormatDialog(self, choices, item.route.key if item.route else "")
        if dlg.exec():
            self.ctrl.edit(item, dlg.chosen)

    def selected_or_all(self):
        selection = self.table.selected()
        return [
            e
            for e in (selection if len(selection) >= 2 else self.ctrl.entries)
            if e.state == "Ready" and len(e.paths) == 1
        ]

    def choose_shared(self):
        items = self.selected_or_all()
        choices = common_routes([e.info for e in items], self.ctrl.tools)
        if not choices:
            return self.ctrl.alert.emit(
                "No shared format. Select similar files with Ctrl+click, or choose each output separately."
            )
        dlg = FormatDialog(self, choices, title=f"Set output for {len(items)} file(s)")
        if dlg.exec():
            for e in items:
                self.ctrl.edit(e, dlg.chosen)

    def combine(self):
        self.combine_items(self.selected_or_all())

    def combine_items(self, items):
        if len(items) < 2:
            return self.ctrl.alert.emit("Select two or more ready files with Ctrl+click.")
        choices = combined_routes([e.info for e in items], self.ctrl.tools)
        dlg = FormatDialog(self, choices, title=f"Combine {len(items)} files")
        if dlg.exec():
            self.ctrl.combine(items, dlg.chosen)

    def queue_menu(self, position=None):
        item = self.table.current()
        menu = QMenu(self)
        if item:
            if item.state == "Ready":
                menu.addAction("Convert selected", lambda: self.ctrl.enqueue(self.table.selected()))
            if item.state in ACTIVE:
                menu.addAction("Cancel selected", lambda: self.ctrl.cancel(self.table.selected()))
            if item.state in {"Ready", "Queued"}:
                menu.addAction("Move to top", lambda: self.ctrl.move(item, -len(self.ctrl.entries)))
                menu.addAction("Move up", lambda: self.ctrl.move(item, -1))
                menu.addAction("Move down", lambda: self.ctrl.move(item, 1))
            if len(item.sources) > 1 and item.editing:
                menu.addAction("Separate files", lambda: self.ctrl.split(item))
            if item.directory and item.editing:

                def clear():
                    item.directory = ""
                    self.panel.display(item)

                menu.addAction("Use batch destination", clear)
            menu.addAction("File details…", self.panel.details)
            menu.addAction("Remove selected", self.remove_selected)
            menu.addSeparator()
        menu.addAction("Select all", self.table.selectAll)
        menu.addAction("Clear finished jobs", self.clear_finished)
        menu.addAction("Clear inactive files", lambda: self.ctrl.remove(list(self.ctrl.entries)))
        menu.exec(
            self.table.viewport().mapToGlobal(position)
            if hasattr(position, "x")
            else self.menu.mapToGlobal(self.menu.rect().bottomLeft())
        )

    def remove_selected(self):
        self.ctrl.remove(self.table.selected())

    def clear_finished(self):
        self.ctrl.remove([e for e in self.ctrl.entries if e.state in ENDING])

    def convert(self):
        if self.run.isEnabled():
            self.ctrl.enqueue(list(self.ctrl.entries))

    def toggle_pause(self):
        self.ctrl.paused = not self.ctrl.paused
        self.pause.setProperty("iconName", "play" if self.ctrl.paused else "pause")
        self.pause.setIcon(icon(self.pause.property("iconName")))
        self.pause.setToolTip("Resume queue" if self.ctrl.paused else "Pause after running jobs")
        self.ctrl.pump()

    def cancel_all(self):
        self.ctrl.cancel(self.ctrl.active)
