"""Format discovery, schema-driven controls and explicit raw import."""

from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QWidget,
)

from ..detect import PIXEL_FORMATS, SAMPLE_FORMATS
from ..domain import Field, Problem
from ..engines import media
from ..preview import IMAGE_OUTPUTS
from ..registry import fields
from .style import C, box, button, divider, error, icon, label, row, scroll


class FormatDialog(QDialog):
    def __init__(self, parent, routes, current="", title="Choose output"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(570, 440)
        self.resize(700, 555)
        self.routes = routes
        self.current = current
        self.chosen = None
        outer = box(self, margins=20, gap=13)
        outer.addWidget(label(title, "headline"))
        self.search = QLineEdit()
        self.search.setAccessibleName("Search formats")
        self.search.setPlaceholderText("Search formats and tasks, e.g. MP3, Word or transcribe")
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        outer.addWidget(self.search)
        area = row(gap=12)
        outer.addLayout(area, 1)
        self.groups = QListWidget()
        self.groups.setAccessibleName("Conversion categories")
        self.groups.setFixedWidth(161)
        self.groups.addItem("All formats")
        self.groups.addItems(list(dict.fromkeys(r.group for r in routes)))
        self.groups.setCurrentRow(0)
        area.addWidget(self.groups)
        area.addWidget(divider(True))
        self.results = QListWidget()
        self.results.setAccessibleName("Output formats")
        self.results.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        area.addWidget(self.results, 1)
        self.note = label("", "hint", True)
        self.note.setMinimumHeight(54)
        outer.addWidget(self.note)
        actions = row()
        self.count = label("", "small")
        actions.addWidget(self.count, 1)
        actions.addWidget(button("Cancel", fn=self.reject))
        self.select = button("Select format", role="primary", fn=self.accept)
        self.select.setDefault(True)
        actions.addWidget(self.select)
        outer.addLayout(actions)
        self.results.currentItemChanged.connect(self.highlight)
        self.results.itemDoubleClicked.connect(lambda _: self.accept())
        self.groups.currentRowChanged.connect(self.refresh)
        self.search.textChanged.connect(self.search_change)
        self.refresh()
        self.search.setFocus()

    def search_change(self, text):
        if text and self.groups.currentRow():
            self.groups.setCurrentRow(0)
        else:
            self.refresh()

    def refresh(self, *_):
        terms = self.search.text().casefold().split()
        group = self.groups.currentItem().text() if self.groups.currentRow() > 0 else ""
        self.results.clear()
        pick = 0
        candidates = []
        for i, r in enumerate(self.routes):
            aliases = {
                "jpg": "jpeg",
                "txt": "text",
                "heic": "heif",
                "tiff": "tif",
                "docx": "microsoft word",
                "mp4": "mpeg4 h264 h265",
                "xlsx": "excel",
            }.get(r.target, "")
            text = f"{r.key} {r.group} {r.label} {r.suffix} {aliases}".casefold()
            if (not group or group == r.group) and all(t.lstrip(".") in text for t in terms):
                candidates.append((bool(r.requires), bool(terms and terms[0] != r.target), i, r))
        for _, _, index, route in sorted(candidates):
            code = route.suffix.upper()
            title = route.label
            if not title.upper().startswith(code):
                title = f"{code}    {title}"
            if not group:
                title += "   ·   " + route.group
            if route.requires:
                title += "   ·   Setup needed"
            item = QListWidgetItem(title)
            item.setToolTip(route.requires or route.note or route.label)
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setSizeHint(QSize(0, 38))
            if route.requires:
                item.setForeground(QColor(C["hint"]))
            if route.key == self.current and not terms:
                pick = self.results.count()
                item.setIcon(icon("check", "accent", 16))
            self.results.addItem(item)
        total = self.results.count()
        self.count.setText("No matches" if not total else "1 match" if total == 1 else f"{total} matches")
        if self.results.count():
            self.results.setCurrentRow(pick)
            self.results.scrollToItem(self.results.currentItem())
        else:
            self.highlight(None)

    def highlight(self, item, *_):
        self.chosen = self.routes[item.data(Qt.ItemDataRole.UserRole)] if item else None
        self.note.setText(
            (self.chosen.requires or self.chosen.note or self.chosen.label)
            if self.chosen
            else "No compatible formats match your search. Try another format or task."
        )
        self.select.setEnabled(bool(self.chosen and not self.chosen.requires))

    def accept(self):
        if self.chosen and not self.chosen.requires:
            super().accept()


def control(spec: Field, value):
    if spec.choices is not None:
        w = QComboBox()
        w.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        w.setMinimumContentsLength(8)
        for raw, text in spec.choices:
            w.addItem(text, raw)
        w.setCurrentIndex(max(0, next((i for i, pair in enumerate(spec.choices) if pair[0] == value), 0)))
    elif type(spec.default) is bool:
        w = QCheckBox(spec.label)
        w.setChecked(value)
    elif isinstance(spec.default, (int, float)):
        if type(spec.default) is int:
            w = QSpinBox()
        else:
            w = QDoubleSpinBox()
            w.setDecimals(4 if spec.key in ("scale", "fps", "sub_fps", "read_fps") else 3)
            w.setSingleStep(0.1)
        w.setRange(*spec.bounds)
        w.setValue(value)
    else:
        w = QLineEdit(str(value))
        w.setMaxLength(8192)
        w.setClearButtonEnabled(True)
        w.setPlaceholderText(spec.hint)
    w.setObjectName(spec.key)
    w.setAccessibleName(spec.label)
    w.setToolTip(spec.hint or spec.label)
    w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return w


def value_of(widget):
    if isinstance(widget, QComboBox):
        return widget.currentData()
    if isinstance(widget, QCheckBox):
        return widget.isChecked()
    if isinstance(widget, QLineEdit):
        return widget.text()
    return widget.value()


def set_control(widget, value):
    if isinstance(widget, QComboBox):
        for i in range(widget.count()):
            if widget.itemData(i) == value:
                widget.setCurrentIndex(i)
                return
    elif isinstance(widget, QCheckBox):
        widget.setChecked(bool(value))
    elif isinstance(widget, QLineEdit):
        widget.setText(str(value))
    else:
        widget.setValue(value)


def form(specs, values, widgets):
    panel = QWidget()
    layout = box(panel, margins=(8, 4, 12, 12), gap=14)
    for spec in specs:
        w = control(spec, values.get(spec.key, spec.default))
        widgets[spec.key] = w
        line = box(gap=5)
        if not isinstance(w, QCheckBox):
            title = label(spec.label, "strong")
            title.setBuddy(w)
            line.addWidget(title)
        line.addWidget(w)
        if spec.hint and (not isinstance(w, QLineEdit) or len(spec.hint) > 38):
            line.addWidget(label(spec.hint, "micro", True))
        layout.addLayout(line)
    layout.addStretch()
    return panel


def presets_for(specs):
    presets = {"Defaults": {}}
    available = {s.key: s for s in specs}

    def add(title, **opts):
        if any(key not in available for key in opts):
            return
        try:
            presets[title] = {key: available[key].validate(value) for key, value in opts.items()}
        except Problem:
            return

    if "video_codec" in available:
        add("High quality", quality="high", speed="slow")
        add("Smaller file", quality="compact", speed="medium")
        add("720p · 30 fps", height=720, fps=30.0, width=0)
        for enc, _ in available["hardware"].choices if "hardware" in available else []:
            if enc.startswith("h264"):
                add("Fast hardware H.264", hardware=enc, speed="fast")
                break
    elif "width" in available:
        add("Web · 1600 px", width=1600, height=0)
        fit = available.get("fit")
        crop = "cover" if fit and any(v == "cover" for v, _ in fit.choices or ()) else "fill"
        add("Square · 1080 px", width=1080, height=1080, fit=crop)
        add("Smaller file", quality=75)
    if "white_balance" in available:
        add("RAW · linear", tone="linear", white_balance="camera")
        add("RAW · automatic", tone="display", white_balance="auto")
    if "curve" in available:
        add("Linear to display", curve="srgb")
        add("Recover one stop", exposure=-1.0)
    if "normalize" in available:
        add("Speech · mono", normalize="-16", channels=1, sample_rate=44100)
        add("Music · stereo", channels=2, sample_rate=48000)
    if "model" in available:
        add("Quick draft", model="tiny", beam=1)
        add("Lecture", model="small", beam=5, vad=True)
        add("Reading paragraphs", segment_mode="paragraphs", vad=True)
        add("Two-line subtitles", segment_mode="subtitles", line_length=42, cue_length=6.0)
        add("Speaker turns", diarize=True, speaker_words=True)
        add("Translate to English", task="translate")
        add("Slide notes", screen_text=True, interval=3.0, segment_mode="paragraphs")
    if "layout" in available:
        add("Single text block", layout=6, contrast=True)
        add("Sparse labels", layout=11, contrast=True)
        add("Straighten scans", orient=True, deskew=True)
        add("Noisy scan", cleanup="noise", deskew=True)
        add("Uneven lighting", cleanup="shade", contrast=True)
    if "voice" in available:
        add("Slower narration", rate=0.85, pause=600)
        add("Faster narration", rate=1.2, pause=180)
        add("Captioned presentation", embed_captions=True, pause=650, rate=0.95)
    return presets


class OptionsDialog(QDialog):
    def __init__(self, parent, info, route, tools, values, journal, *, controller=None):
        super().__init__(parent)
        self.route, self.journal = route, journal
        self.info = info
        self.controller = controller
        self.comparison = None
        self.specs = fields(info, route, tools)
        self.initial = dict(values)
        self.values = {}
        self.widgets = {}
        self.setWindowTitle("Conversion settings")
        self.setMinimumSize(600, 450)
        self.resize(690, 593)
        outer = box(self, margins=20, gap=14)
        outer.addWidget(label(f"{route.label} settings", "headline"))
        top = row()
        top.addWidget(label("Preset", "muted"))
        self.presets = QComboBox()
        self.presets.setAccessibleName("Preset")
        self.presets.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.custom_key = "preset-" + route.key
        self.builtin = presets_for(self.specs)
        self.saved = {
            k: v
            for k, v in journal.get(self.custom_key, {}).items()
            if k.strip() and isinstance(v, dict) and k not in self.builtin and k != "Current settings"
        }
        self.remove_btn = button("Delete", role="quiet", fn=self.remove_preset)
        self.refresh_presets()
        self.presets.activated.connect(self.load_preset)
        top.addWidget(self.presets, 1)
        top.addWidget(button("Save preset", "save", fn=self.save_preset))
        top.addWidget(self.remove_btn)
        outer.addLayout(top)
        outer.addWidget(divider())
        sections = OrderedDict()
        for spec in self.specs:
            sections.setdefault(spec.section, []).append(spec)
        area = row()
        nav = QListWidget()
        nav.setAccessibleName("Settings categories")
        nav.setFixedWidth(157)
        nav.addItems(list(sections))
        stack = QStackedWidget()
        for items in sections.values():
            stack.addWidget(scroll(form(items, values, self.widgets)))
        nav.currentRowChanged.connect(stack.setCurrentIndex)
        nav.setCurrentRow(0)
        if len(sections) > 1:
            area.addWidget(nav)
            area.addWidget(divider(True))
        else:
            nav.deleteLater()
        area.addWidget(stack, 1)
        outer.addLayout(area, 1)
        outer.addWidget(divider())
        buttons = row()
        buttons.addWidget(button("Reset", role="quiet", fn=lambda: self.load_preset(1)))
        if controller and route.engine in IMAGE_OUTPUTS:
            self.preview_button = button("Preview output", "image", fn=self.compare)
            buttons.addWidget(self.preview_button)
        buttons.addStretch()
        buttons.addWidget(button("Cancel", fn=self.reject))
        buttons.addWidget(button("Apply settings", role="primary", fn=self.accept))
        outer.addLayout(buttons)
        for w in self.widgets.values():
            if isinstance(w, QCheckBox):
                w.toggled.connect(self.relevant)
            elif isinstance(w, QComboBox):
                w.currentIndexChanged.connect(self.relevant)
            elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
                w.valueChanged.connect(self.relevant)
        self.relevant()

    def compare(self):
        from .comparison import ImageComparison

        if self.comparison is not None:
            return
        comparison = ImageComparison(self, self.info, self.route, self.current_values(), self.controller)
        self.comparison = comparison

        def release():
            self.comparison = None
            comparison.deleteLater()

        comparison.finished.connect(release)
        comparison.open()

    def done(self, result):
        if self.comparison is not None:
            self.comparison.reject()
        super().done(result)

    def relevant(self, *_):
        """Keep temporarily inactive choices for editing, exclude them on submit."""
        w = self.widgets

        def get(key, default=None):
            return value_of(w[key]) if key in w else default

        off = set()
        if self.route.engine in {"pdf-layout", "pdf-pages", "office-pages"} and get("format") not in (
            "jpg",
            "webp",
        ):
            off.add("quality")
        if not (get("width") and get("height")):
            off.add("fit")
        if get("segment_mode") != "subtitles":
            off.update(("line_length", "cue_length"))
        if not get("diarize"):
            off.update(("speaker_words", "speakers"))
        stream = get("audio_stream")
        if stream == -1:
            off.add("audio_codec")
        if self.info.kind in ("video", "audio"):
            selected = next((s for s in self.info.streams("audio") if s["index"] == stream), None)
            if "by_channel" in w and (not selected or selected.get("channels", 1) < 2 or get("diarize")):
                off.add("by_channel")
            if "by_channel" not in off and get("by_channel"):
                off.add("diarize")
            if self.route.engine == "video" and "audio_codec" in w:
                codecs = w["audio_codec"]
                copy = codecs.findData("copy")
                if copy >= 0:
                    allowed = bool(selected and media.audio_copy_allowed(self.route.target, selected))
                    codecs.model().item(copy).setEnabled(allowed)
                    if not allowed and get("audio_codec") == "copy":
                        codecs.setCurrentIndex(0)
        if stream == -1 or get("audio_codec") == "copy":
            off.update(("bitrate", "channels", "sample_rate", "denoise", "normalize", "two_pass"))
        if not get("normalize"):
            off.add("two_pass")
        if get("audio_codec") in media.LOSSLESS or get("audio_codec", "").startswith(("pcm_", "adpcm_")):
            off.add("bitrate")
        if "video_codec" in w:
            v = get("hardware", "cpu")
            if v == "cpu":
                v = get("video_codec")
            if v in media.LOSSLESS or v == "prores_ks":
                off.add("video_bitrate")
            if v in media.LOSSLESS or ("video_bitrate" not in off and get("video_bitrate")):
                off.add("quality")
            if not (
                v in ("libx264", "libx265", "libsvtav1") or v.startswith("libvpx") or v.endswith("_nvenc")
            ):
                off.add("speed")
        if "screen_text" in w:
            if get("subtitle_stream") == -1:
                w["screen_text"].setChecked(True)
                off.add("screen_text")
            if not get("screen_text"):
                off.update(
                    s.key for s in self.specs if s.section == "Screen text" and s.key != "screen_text"
                )
        self.inactive = off
        for key, item in w.items():
            item.setEnabled(key not in off)

    def current_values(self):
        return {
            s.key: s.default if s.key in self.inactive else value_of(self.widgets[s.key])
            for s in self.specs
        }

    def refresh_presets(self, selected="Current settings"):
        self.presets.clear()
        self.presets.addItems(["Current settings", *self.builtin, *self.saved])
        self.presets.setCurrentText(selected)
        self.remove_btn.setEnabled(selected in self.saved)

    def load_preset(self, index):
        name = self.presets.itemText(index)
        data = self.initial if index == 0 else self.builtin.get(name, self.saved.get(name))
        if data is None:
            return
        self.presets.setCurrentIndex(index)
        self.remove_btn.setEnabled(name in self.saved)
        for spec in self.specs:
            try:
                value = spec.validate(data.get(spec.key, spec.default))
            except Problem:
                value = spec.default
            set_control(self.widgets[spec.key], value)

    def save_preset(self):
        name, ok = QInputDialog.getText(self, "Save preset", "New preset name")
        name = name.strip()[:55]
        if not name or not ok:
            return
        if name in self.builtin or name in self.saved or name == "Current settings":
            return error(self, "Name in use", "Choose a new name for this preset.")
        self.saved[name] = {
            key: val
            for key, val in self.current_values().items()
            if key
            not in (
                "audio_stream",
                "video_stream",
                "subtitle_stream",
                "subsong",
                "pages",
                "page",
                "frame",
                "prompt",
                "pronounce",
                "vocabulary",
                "input_encoding",
            )
        }
        self.journal.set(self.custom_key, self.saved)
        self.refresh_presets(name)

    def remove_preset(self):
        self.saved.pop(self.presets.currentText(), None)
        self.journal.set(self.custom_key, self.saved)
        self.refresh_presets()

    def accept(self):
        self.values = self.current_values()
        super().accept()


class RawDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Import raw media")
        self.resize(465, 485)
        outer = box(self, margins=22, gap=12)
        outer.addWidget(label("Headerless media", "headline"))
        outer.addWidget(
            label(
                "Specify how to interpret the bytes. An incorrect layout can cause loud noise or distorted frames.",
                "warn",
                True,
            )
        )
        self.tabs = QComboBox()
        self.tabs.addItems(["Raw audio", "Raw video"])
        outer.addWidget(self.tabs)
        stack = QStackedWidget()
        self.controls = [{}, {}]
        for i, group in enumerate(
            [
                [
                    Field("format", "Sample format", "s16le", [(k, k) for k in SAMPLE_FORMATS]),
                    Field("rate", "Sample rate (Hz)", 48000, bounds=(8000, 768000)),
                    Field("channels", "Channels", 2, bounds=(1, 16)),
                ],
                [
                    Field("format", "Pixel format", "yuv420p", [(k, k) for k in PIXEL_FORMATS]),
                    Field("width", "Width", 1920, bounds=(1, 32000)),
                    Field("height", "Height", 1080, bounds=(1, 32000)),
                    Field("fps", "Frame rate", 30.0, bounds=(0.01, 600)),
                ],
            ]
        ):
            stack.addWidget(scroll(form(group, {}, self.controls[i])))
        self.tabs.currentIndexChanged.connect(stack.setCurrentIndex)
        outer.addWidget(stack, 1)
        actions = row()
        actions.addStretch()
        actions.addWidget(button("Cancel", fn=self.reject))
        actions.addWidget(button("Choose file…", role="primary", fn=self.accept))
        outer.addLayout(actions)

    def values(self):
        return {k: value_of(w) for k, w in self.controls[self.tabs.currentIndex()].items()}


class Details(QDialog):
    def __init__(self, parent, title, body):
        super().__init__(parent)
        self.resize(610, 460)
        self.setWindowTitle(title)
        layout = box(self, margins=18, gap=14)
        layout.addWidget(label(title, "headline"))
        self.content = QPlainTextEdit()
        self.content.setPlainText(body)
        self.content.setReadOnly(True)
        layout.addWidget(self.content)
        layout.addWidget(button("Close", fn=self.accept), 0, Qt.AlignmentFlag.AlignRight)
