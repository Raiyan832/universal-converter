"""Editable caption/transcript workspace with loss-aware exports."""

from __future__ import annotations

import html
import json
import os
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHeaderView,
    QInputDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from .. import client
from ..domain import Cancelled, Problem, Request, clock_label
from ..engines import captions
from .convert import open_path
from .dialogs import Details
from .pages import page_header
from .style import button, divider, elide, error, icon, label, mini, refresh_icon, row, table_config

GAPS_ROLE = Qt.ItemDataRole.UserRole + 1


class Editor(QWidget):
    def __init__(self, ctrl):
        super().__init__()
        self.ctrl = ctrl
        self.current_file = None
        self.dirty = False
        self.loading = False
        self.stop_event = None
        self.last = None
        self.document = {"schema": captions.SCHEMA, "metadata": {}, "segments": []}
        self.active_track = "segments"
        self.recording = None
        self.playing = None
        self.review_rows = []
        outer = page_header(
            self,
            "Transcript editor",
            "Review timing, speaker labels and wording. Exports always create a new file.",
        )
        actions = row()
        self.open = button("Open transcript", "folder", fn=self.browse)
        actions.addWidget(self.open)
        self.name = label("SRT, VTT, ASS, JSON and other timed text", "small")
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        actions.addWidget(self.name, 1)
        self.track = QComboBox()
        self.track.setAccessibleName("Transcript track")
        self.track.currentIndexChanged.connect(self.change_track)
        self.track.hide()
        actions.addWidget(self.track)
        self.next_mark = button(
            "Review",
            "warning",
            fn=self.next_flagged,
            hint="Go to the next visible cue with a low score, uncertain timing, speech gap or second pass (F4)",
        )
        self.next_mark.hide()
        actions.addWidget(self.next_mark)
        self.next_key = QShortcut(QKeySequence("F4"), self)
        self.prev_key = QShortcut(QKeySequence("Shift+F4"), self)
        self.next_key.activated.connect(self.next_flagged)
        self.prev_key.activated.connect(lambda: self.next_flagged(backwards=True))
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find text or speaker")
        self.find.setClearButtonEnabled(True)
        self.find.setFixedWidth(200)
        self.find.textChanged.connect(self.filter)
        actions.addWidget(self.find)
        self.review = mini("more", "Transcript actions", self.review_menu)
        actions.addWidget(self.review)
        outer.addLayout(actions)
        self.view = QTableWidget(0, 5)
        table_config(self.view, 50)
        self.view.setAccessibleName("Editable cues")
        self.view.setHorizontalHeaderLabels(["Start", "End", "Speaker", "Text", "Score"])
        self.view.horizontalHeaderItem(4).setToolTip("Estimated recognition confidence, if available")
        self.view.horizontalHeader().setStretchLastSection(False)
        self.view.setColumnWidth(4, 83)
        self.view.cellDoubleClicked.connect(self.open_score)
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.view.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        for index, width in enumerate([116, 116, 108]):
            self.view.setColumnWidth(index, width)
        self.view.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.view.setWordWrap(True)
        self.view.verticalHeader().show()
        self.view.itemChanged.connect(self.edited)
        outer.addWidget(self.view, 1)
        edit = row()
        self.listen = button("Play cue", "play", fn=self.play_cue)
        self.listen.setVisible(os.name == "nt")
        edit.addWidget(self.listen)
        self.gap_button = button("Play gap", "play", "link", self.play_gap, "Hear possible missed speech")
        edit.addWidget(self.gap_button)
        self.add = button("Add cue", "plus", fn=self.add_cue)
        self.remove = button("Delete selected", "trash", fn=self.remove_cues)
        edit.addWidget(self.add)
        edit.addWidget(self.remove)
        self.count = label("0 cues", "small")
        edit.addWidget(self.count, 1)
        self.timestamps = QCheckBox("Include timestamps")
        edit.addWidget(self.timestamps)
        outer.addLayout(edit)
        self.notes = label(
            "Choose editable JSON when transcribing to keep word timing and confidence. "
            "Editing a cue drops word-level information for that cue.",
            "hint",
            True,
        )
        outer.addWidget(self.notes)
        self.base_note = self.notes.text()
        outer.addWidget(divider())
        exports = row()
        self.reveal = button("Show last export", "folder", fn=self.reveal_export)
        self.reveal.hide()
        exports.addWidget(self.reveal)
        exports.addStretch()
        exports.addWidget(label("Export as", "muted"))
        self.ext = QComboBox()
        for key, title in captions.EXPORTS.items():
            self.ext.addItem(f"{key.upper()}  ·  {title}", key)
        self.ext.addItem("HTML  ·  Lecture timeline", "html")
        self.ext.setCurrentIndex(self.ext.findData("json"))
        self.ext.currentIndexChanged.connect(self.sync)
        exports.addWidget(self.ext)
        self.export = button("Export…", "download", "primary", self.save)
        exports.addWidget(self.export)
        outer.addLayout(exports)
        self.view.currentCellChanged.connect(self.sync)
        self.sync()

    def sync(self, *_):
        has = self.view.rowCount() > 0
        current = self.view.currentRow()
        visible = current >= 0 and not self.view.isRowHidden(current)
        self.next_mark.setEnabled(not self.loading)
        self.next_key.setEnabled(bool(self.review_rows) and not self.loading)
        self.prev_key.setEnabled(bool(self.review_rows) and not self.loading)
        self.export.setEnabled(has and bool(self.ctrl.tools) and not self.loading)
        self.open.setEnabled(not self.loading and bool(self.ctrl.tools))
        self.remove.setEnabled(visible and not self.loading)
        self.add.setEnabled(not self.loading)
        self.track.setEnabled(not self.loading)
        self.review.setEnabled(has and not self.loading)
        self.listen.setEnabled(not self.loading and (self.playing is not None or visible))
        self.listen.setText("Stop" if self.playing is not None else "Play cue")
        self.listen.setProperty("iconName", "stop" if self.playing is not None else "play")
        refresh_icon(self.listen)
        self.listen.setToolTip(
            (
                "Play from " + self.recording[0].file.name
                if self.recording
                else "Choose a recording to hear this cue"
            )
            + " · up to 30 seconds"
        )
        score = self.view.item(current, 4) if visible else None
        self.gap_button.setVisible(os.name == "nt" and bool(score and score.data(GAPS_ROLE)))
        self.gap_button.setEnabled(not self.loading and self.playing is None)
        if score and (message := score.data(Qt.ItemDataRole.UserRole)):
            self.notes.setText(f"Cue {current + 1}  ·  {message}. Double-click its score for details.")
        elif self.document.get("tracks"):
            self.notes.setText(
                "Editable JSON and the HTML timeline include all tracks. "
                "Other exports use only the selected track. Edits to text or timing clear word scores."
            )
        else:
            self.notes.setText(self.base_note)
        self.timestamps.setVisible(self.ext.currentData() in ("txt", "docx", "md", "pdf"))
        count = self.view.rowCount()
        self.count.setText(
            f"{count} cue" + ("s" if count != 1 else "") + ("   ·   Unsaved edits" if self.dirty else "")
        )

    def confirm(self):
        return (
            not self.dirty
            or QMessageBox.question(
                self,
                "Discard edits?",
                "Transcript changes have not been saved to editable JSON. Discard these edits?",
            )
            == QMessageBox.StandardButton.Yes
        )

    def browse(self):
        file, _ = QFileDialog.getOpenFileName(
            self,
            "Open timed text",
            "",
            "Transcripts (*.srt *.vtt *.ass *.ssa *.json *.sub *.ttml *.dfxp *.lrc *.smi *.sbv *.mpl2 *.stl *.scc);;All files (*)",
        )
        if file:
            self.load(file)

    def load(self, path, recording=None):
        if self.loading or not self.confirm():
            return
        self.stop_playback()
        self.loading = True
        self.stop_event = threading.Event()
        self.sync()

        def read():
            info = client.inspect(path, self.ctrl.tools, cancel=self.stop_event)
            if info.kind not in {"subtitle", "transcript"}:
                raise Problem(
                    "Choose a subtitle file or an editable Universal Converter JSON transcript.",
                    "direction",
                )
            return client.call("transcript", {"info": asdict(info)}, cancel=self.stop_event)

        def done(doc, exc):
            self.loading = False
            self.stop_event = None
            self.sync()
            if exc:
                return error(self, "Cannot open transcript", exc, getattr(exc, "detail", ""))
            self.current_file = Path(path)
            self.document = doc
            self.recording = recording
            self.last = None
            self.reveal.hide()
            self.track.blockSignals(True)
            self.track.clear()
            self.track.addItem("Transcript", "segments")
            for key in doc.get("tracks", {}):
                self.track.addItem("Screen text" if key == "screen" else "Captions", key)
            self.track.setVisible(self.track.count() > 1)
            self.track.blockSignals(False)
            self.base_note = (
                "Score shows estimated recognition confidence. Editing text or timing clears "
                "word information for that cue. Export JSON to keep word timing and scores."
            )
            self.name.setText(elide(self.name, self.current_file.name, 300, True))
            self.name.setToolTip(str(path))
            self.dirty = False
            self.show_track("segments")

        self.ctrl.tasks.submit(read, done)

    def store_track(self, cues):
        if self.active_track == "segments":
            self.document["segments"] = cues
        else:
            self.document["tracks"][self.active_track] = cues

    def show_track(self, key):
        self.active_track = key
        cues = self.document["segments"] if key == "segments" else self.document["tracks"][key]
        self.view.blockSignals(True)
        self.find.clear()
        self.view.setRowCount(0)
        self.view.setRowCount(len(cues))
        for i, cue in enumerate(cues):
            self.populate(i, cue)
        self.view.setCurrentCell(0, 3)
        self.view.blockSignals(False)
        self.update_review()
        self.sync()

    def change_track(self, *_):
        self.stop_playback()
        try:
            self.store_track(self.collect())
        except Problem as exc:
            self.track.blockSignals(True)
            self.track.setCurrentIndex(self.track.findData(self.active_track))
            self.track.blockSignals(False)
            return error(self, "Check transcript", exc)
        self.show_track(self.track.currentData())

    def populate(self, row_index, cue):
        for i, text in enumerate(
            [
                clock_label(cue["start"], True),
                clock_label(cue["end"], True),
                cue.get("speaker", ""),
                cue["text"],
            ]
        ):
            item = QTableWidgetItem(text)
            if i == 3:
                item.setData(Qt.ItemDataRole.UserRole, json.dumps(cue, ensure_ascii=False))
            item.setToolTip(html.escape(text) if "<" in text else text)
            self.view.setItem(row_index, i, item)
        score = QTableWidgetItem()
        score.setFlags(score.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.set_score(score, cue)
        self.view.setItem(row_index, 4, score)
        self.view.setRowHeight(row_index, min(150, 48 + 18 * (len(cue["text"]) // 45)))

    @staticmethod
    def set_score(score, cue):
        reason = captions.review_reason(cue)
        score.setText(f"{cue['confidence']:.0%}" if "confidence" in cue else "—")
        score.setIcon(icon("warning", "warn", 16) if reason else QIcon())
        score.setData(Qt.ItemDataRole.UserRole, reason)
        score.setData(GAPS_ROLE, cue.get("speech_gaps", []))
        score.setData(Qt.ItemDataRole.AccessibleDescriptionRole, reason)
        tip = (
            reason + ". " if reason else ""
        ) + "Double-click for cue and word details. Scores are estimates."
        score.setToolTip(html.escape(tip) if "<" in tip else tip)

    def update_review(self):
        self.review_rows = [
            n
            for n in range(self.view.rowCount())
            if not self.view.isRowHidden(n)
            and (score := self.view.item(n, 4))
            and score.data(Qt.ItemDataRole.UserRole)
        ]
        self.next_mark.setVisible(bool(self.review_rows))
        self.next_mark.setText(f"Review ({len(self.review_rows)})")

    def next_flagged(self, checked=False, *, backwards=False):
        if self.loading or not self.review_rows:
            return
        current = self.view.currentRow()
        if backwards:
            target = next((i for i in reversed(self.review_rows) if i < current), self.review_rows[-1])
        else:
            target = next((i for i in self.review_rows if i > current), self.review_rows[0])
        self.view.setCurrentCell(target, 3)
        self.view.scrollToItem(self.view.item(target, 3), QAbstractItemView.ScrollHint.PositionAtCenter)
        self.view.setFocus()

    def open_score(self, row_index, column):
        if column == 4 and not self.loading:
            self.view.setCurrentCell(row_index, 4)
            self.cue_details()

    def filter(self, text):
        first = -1
        for n in range(self.view.rowCount()):
            content = " ".join(self.view.item(n, i).text() for i in (2, 3) if self.view.item(n, i))
            hidden = text.casefold() not in content.casefold()
            self.view.setRowHidden(n, hidden)
            if not hidden and first < 0:
                first = n
        self.view.clearSelection()
        if self.view.currentRow() < 0 or self.view.isRowHidden(self.view.currentRow()):
            self.view.setCurrentCell(first, 3 if first >= 0 else -1)
        self.update_review()
        self.sync()

    def edited(self, item):
        self.dirty = True
        self.view.blockSignals(True)
        item.setToolTip(html.escape(item.text()) if "<" in item.text() else item.text())
        if item.column() in {0, 1, 3} and (score := self.view.item(item.row(), 4)):
            original = json.loads(self.view.item(item.row(), 3).data(Qt.ItemDataRole.UserRole))
            try:
                a, b = (captions.seconds(self.view.item(item.row(), i).text()) for i in range(2))
                same = self.unchanged(original, a, b, self.view.item(item.row(), 3).text().strip())
            except (ValueError, TypeError, OverflowError):
                same = False
            self.set_score(score, original if same else {"speech_gaps": original.get("speech_gaps", [])})
            self.update_review()
        self.view.blockSignals(False)
        self.sync()

    def review_menu(self):
        menu = QMenu(self)
        menu.addAction("Cue and word details…", self.cue_details).setEnabled(self.view.currentRow() >= 0)
        if self.selected_gaps():
            menu.addAction("Mark gaps at this cue as reviewed", self.dismiss_gaps)
        menu.addAction("Rename speaker throughout track…", self.rename_speaker)
        if os.name == "nt":
            menu.addSeparator()
            menu.addAction("Choose recording for playback…", self.choose_recording)
            if self.recording:
                menu.addAction("Disconnect recording", self.disconnect_recording)
        menu.exec(self.review.mapToGlobal(self.review.rect().bottomLeft()))

    def cue_details(self):
        row_index = self.view.currentRow()
        if row_index < 0:
            return
        try:
            cue = self.collect()[row_index]
        except Problem as exc:
            return error(self, "Check transcript", exc)
        lines = [
            f"{clock_label(cue['start'], True)} – {clock_label(cue['end'], True)}",
            "",
            captions.labeled(cue),
        ]
        if "confidence" in cue:
            lines += ["", f"Estimated confidence {cue['confidence']:.1%}"]
        if note := captions.review_reason(cue):
            lines += ["", note]
        if gaps := cue.get("speech_gaps"):
            lines += ["", "Possible speech without matching text"]
            for gap in gaps:
                channel = f"  ·  Channel {gap['channel']}" if "channel" in gap else ""
                lines.append(
                    f"{clock_label(gap['start'], True)} – {clock_label(gap['end'], True)}{channel}"
                )
        if "no_speech_probability" in cue:
            lines.append(f"Estimated probability of no speech {cue['no_speech_probability']:.1%}")
        if cue.get("words"):
            lines += ["", "Time range    ·    Probability    ·    Word", ""]
            for word in cue["words"]:
                rate = f"{word['probability']:.0%}" if "probability" in word else "—"
                lines.append(
                    f"{clock_label(word['start'], True)} – {clock_label(word['end'], True)}"
                    f"    {rate}    {word.get('text', word.get('word', ''))}"
                )
        else:
            lines += [
                "",
                "This cue has no word timing. Choose editable JSON and enable word timing when transcribing.",
            ]
        Details(self, f"Cue {row_index + 1}", "\n".join(lines)).exec()

    def rename_speaker(self):
        current = self.view.item(self.view.currentRow(), 2)
        source = current.text().strip() if current else ""
        if not source:
            return self.ctrl.alert.emit("Select a cue with a speaker label first.")
        dest, ok = QInputDialog.getText(
            self, "Rename speaker", "New name for every occurrence in this track", text=source
        )
        if ok and dest.strip() and dest.strip() != source:
            self.replace_speaker(source, dest.strip())

    def replace_speaker(self, source, dest):
        self.view.blockSignals(True)
        changed = 0
        for n in range(self.view.rowCount()):
            item = self.view.item(n, 2)
            if item.text().strip() == source:
                item.setText(dest)
                item.setToolTip(html.escape(dest) if "<" in dest else dest)
                changed += 1
        self.view.blockSignals(False)
        self.dirty |= bool(changed)
        self.filter(self.find.text())
        self.sync()
        self.ctrl.alert.emit(f"Updated {changed} speaker labels.")

    def disconnect_recording(self):
        self.stop_playback()
        self.recording = None
        self.sync()

    def choose_recording(self, checked=False, play=False, *, gap=None):
        if self.loading:
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose the original recording",
            str(self.current_file.parent) if self.current_file else "",
            "Audio or video (*)",
        )
        if path:
            self.attach_recording(path, play, gap=gap)

    def attach_recording(self, path, play=False, *, gap=None):
        self.stop_playback()
        self.loading = True
        self.stop_event = threading.Event()
        self.sync()

        def done(info, issue):
            self.loading = False
            self.stop_event = None
            self.sync()
            if self.ctrl.closing:
                return
            if issue:
                return error(self, "Cannot read recording", issue)
            audio = info.streams("audio")
            if not audio:
                return error(self, "No audio", "Choose a file with a readable audio track.")
            meta = self.document.get("metadata", {})
            chosen = next((s for s in audio if s["index"] == meta.get("audio_stream")), audio[0])
            if len(audio) > 1:
                items = [
                    f"#{s['index']}  ·  {s['codec']}  {s.get('tags', {}).get('language', '')}"
                    for s in audio
                ]
                name, ok = QInputDialog.getItem(
                    self, "Choose audio track", "Listen to", items, audio.index(chosen), False
                )
                if not ok:
                    return
                chosen = audio[items.index(name)]
            offset = meta.get("selection_start", 0) if meta.get("time_origin") == "selection" else 0
            if type(offset) not in (float, int) or not 0 <= offset < 1e9:
                offset = 0
            self.recording = (info, chosen["index"], offset)
            self.sync()
            self.ctrl.alert.emit("Playback linked to " + info.file.name)
            if play:
                self.play_cue(gap=gap)

        self.ctrl.tasks.submit(
            lambda: client.inspect(path, self.ctrl.tools, cancel=self.stop_event), done
        )

    def stop_playback(self):
        if self.playing is not None:
            self.playing.set()

    def selected_gaps(self):
        index = self.view.currentRow()
        if index < 0 or self.view.isRowHidden(index):
            return []
        return self.view.item(index, 4).data(GAPS_ROLE) or []

    def dismiss_gaps(self):
        if not self.selected_gaps():
            return
        item = self.view.item(self.view.currentRow(), 3)
        original = json.loads(item.data(Qt.ItemDataRole.UserRole))
        original.pop("speech_gaps", None)
        item.setData(Qt.ItemDataRole.UserRole, json.dumps(original, ensure_ascii=False))

    def play_gap(self):
        gaps = self.selected_gaps()
        if not gaps or self.loading or self.playing is not None:
            return
        gap = gaps[0]
        if len(gaps) > 1:
            options = [
                f"{n + 1}. {clock_label(g['start'], True)} – {clock_label(g['end'], True)}"
                + (f"  ·  Channel {g['channel']}" if "channel" in g else "")
                for n, g in enumerate(gaps)
            ]
            selected, ok = QInputDialog.getItem(
                self, "Play gap", "Possible missed speech", options, 0, False
            )
            if not ok:
                return
            gap = gaps[options.index(selected)]
        self.play_cue(gap=gap)

    def play_cue(self, *, gap=None):
        if self.playing is not None:
            return self.stop_playback()
        index = self.view.currentRow()
        if index < 0 or self.loading or self.view.isRowHidden(index):
            return
        if not self.recording:
            return self.choose_recording(play=True, gap=gap)
        info, stream, offset = self.recording
        if stream is None:
            stream = info.streams("audio")[0]["index"]
        try:
            if gap:
                start, end = gap["start"], gap["end"]
            else:
                start, end = (captions.seconds(self.view.item(index, i).text()) for i in range(2))
            if not 0 <= start < end < 1e9:
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            return error(self, "Check timing", "Enter a valid time range before listening.")
        if end - start > 30:
            self.ctrl.alert.emit("Playing the first 30 seconds of this selection.")
        data = dict(
            info=asdict(info),
            tools=self.ctrl.tools,
            stream=stream,
            channel=gap.get("channel") if gap else None,
            start=start + offset,
            end=min(end, start + 30) + offset,
        )
        self.playing = event = threading.Event()
        self.sync()

        def finished(result, issue):
            self.playing = None
            self.sync()
            if issue and not isinstance(issue, Cancelled) and not self.ctrl.closing:
                error(self, "Cannot play cue", issue, getattr(issue, "detail", ""))

        self.ctrl.tasks.submit(lambda: client.call("listen", data, cancel=event, timeout=55), finished)

    def add_cue(self):
        self.find.clear()
        n = self.view.currentRow() + 1 if self.view.currentRow() >= 0 else self.view.rowCount()
        try:
            start = captions.seconds(self.view.item(n - 1, 1).text()) if n else 0
            end = captions.seconds(self.view.item(n, 0).text()) if n < self.view.rowCount() else start + 2
            if end <= start:
                end = start + 2
            start, end = float(start), float(end)
            captions.validate([{"start": start, "end": end, "text": ""}])
        except (Problem, ValueError, OverflowError):
            return error(self, "Invalid time", "Check the neighboring cue times first.")
        self.view.blockSignals(True)
        self.view.insertRow(n)
        self.populate(n, dict(start=start, end=end, text=""))
        self.view.blockSignals(False)
        self.update_review()
        self.view.setCurrentCell(n, 3)
        self.view.editItem(self.view.item(n, 3))
        self.dirty = True
        self.sync()

    def remove_cues(self):
        indices = sorted(
            {item.row() for item in self.view.selectedItems() if not self.view.isRowHidden(item.row())},
            reverse=True,
        )
        if not indices:
            return
        if (
            QMessageBox.question(
                self, "Delete cues?", f"Remove {len(indices)} selected cue(s) from the editor?"
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        for n in indices:
            self.view.removeRow(n)
        self.update_review()
        self.dirty = True
        self.sync()

    @staticmethod
    def unchanged(original, start, end, text):
        return (
            abs(original["start"] - start) < 0.00051
            and abs(original["end"] - end) < 0.00051
            and text == original["text"].strip()
        )

    def collect(self):
        rows = []
        for i in range(self.view.rowCount()):
            try:
                cell = self.view.item(i, 3)
                original = json.loads(cell.data(Qt.ItemDataRole.UserRole))
                start, end = (captions.seconds(self.view.item(i, n).text()) for n in range(2))
                text = cell.text().strip()
                speaker = self.view.item(i, 2).text().strip()
                if not text or start < 0 or end <= start:
                    raise ValueError
                if rows and start < rows[-1]["start"]:
                    raise ValueError
                keep = self.unchanged(original, start, end, text)
                if keep and speaker != original.get("speaker", ""):
                    for word in original.get("words", []):
                        if word.get("speaker") == original.get("speaker"):
                            word["speaker"] = speaker
                rows.append(
                    {
                        **(
                            original
                            if keep
                            else {k: v for k, v in original.items() if k == "speech_gaps"}
                        ),
                        "start": start,
                        "end": end,
                        "speaker": speaker,
                        "text": text,
                    }
                )
            except (ValueError, TypeError, OverflowError) as exc:
                raise Problem(
                    f"Check cue {i + 1}. Supply text and positive, chronological timing.", "settings"
                ) from exc
        captions.validate(rows)
        return rows

    def save(self):
        try:
            cues = self.collect()
        except Problem as exc:
            return error(self, "Check transcript", exc)
        dest = QFileDialog.getExistingDirectory(
            self,
            "Export transcript to",
            str(self.current_file.parent) if self.current_file else self.ctrl.directory,
        )
        if dest:
            self.export_to(cues, dest, self.ext.currentData())

    def export_to(self, cues, dest, ext):
        self.stop_playback()
        stem = self.current_file.stem if self.current_file else "Transcript"
        opts = {"timestamps": self.timestamps.isChecked()} if ext in {"txt", "docx", "pdf", "md"} else {}
        self.store_track(cues)
        data = self.document if ext in {"json", "html"} else {"schema": captions.SCHEMA, "segments": cues}
        route = "lecture:html" if ext == "html" else "captions:" + ext
        if ext == "html":
            opts["title"] = stem
        self.stop_event = threading.Event()
        self.loading = True
        self.view.setEnabled(False)
        self.sync()

        def save():
            with tempfile.TemporaryDirectory(prefix="uc-edit-") as tmp:
                file = Path(tmp) / "edit.json"
                file.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
                info = client.inspect(file, self.ctrl.tools, cancel=self.stop_event)
                request = Request([info], route, str(dest), stem, opts)
                return client.convert(request, self.ctrl.tools, cancel=self.stop_event)

        def saved(result, issue):
            self.loading = False
            self.view.setEnabled(True)
            self.stop_event = None
            if issue:
                error(self, "Could not export", issue, getattr(issue, "detail", ""))
            else:
                self.last = Path(result.path)
                self.reveal.show()
                self.reveal.setToolTip(result.path)
                if ext == "json":
                    self.dirty = False
                self.ctrl.alert.emit(f"Exported {self.last.name}")
            self.sync()

        self.ctrl.tasks.submit(save, saved)

    def reveal_export(self):
        if self.last:
            open_path(self, self.last.parent)
