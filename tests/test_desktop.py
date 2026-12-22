"""Drive the real Qt application with native widgets and real isolated conversions."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QInputDialog

from converter import registry
from converter.detect import detect
from converter.journal import Journal
from converter.resources import ROOT
from converter.ui.app import Window
from converter.ui.dialogs import FormatDialog, OptionsDialog, RawDialog, value_of
from converter.ui.jobs import Entry, expand_paths
from converter.ui.style import apply_theme

from . import factory

pytestmark = pytest.mark.integration
LEFT = Qt.MouseButton.LeftButton


def capture(widget, name):
    if os.environ.get("UCONVERT_CAPTURE") == "1":
        out = ROOT / "build/ui"
        out.mkdir(exist_ok=True, parents=True)
        QApplication.processEvents()
        assert widget.grab().save(str(out / f"{name}.png"))


def show(qtbot, widget):
    # pytest-qt closes registered widgets before the window fixture's finally
    # block. At teardown only, discard the test's synthetic in-memory edits.
    before_close = (lambda w: setattr(w.editor, "dirty", False)) if isinstance(widget, Window) else None
    qtbot.addWidget(widget, before_close_func=before_close)
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.show()
    QApplication.processEvents()
    return widget


@pytest.fixture
def window(tmp_path, qtbot, qapp):
    qapp.setStyle("Fusion")
    apply_theme("Light")
    journal = Journal(tmp_path / "state")
    journal.set("preferences", {"directory": str(tmp_path / "exports"), "theme": "Light", "workers": 2})
    win = Window(journal)
    win.resize(1180, 748)
    show(qtbot, win)
    qtbot.waitUntil(lambda: not win.ctrl.discovering, timeout=30000)
    assert win.ctrl.tools, win.status.text()
    try:
        yield win
    finally:
        win.editor.dirty = False
        win.ctrl.cancel(win.ctrl.active)
        for e in win.ctrl.entries:
            e.event.set()
        qtbot.waitUntil(
            lambda: not win.ctrl.running and not win.ctrl.reading and not win.editor.loading,
            timeout=25000,
        )
        win.close()
        win.tasks.pool.shutdown(wait=True, cancel_futures=True)
        QApplication.processEvents()
        apply_theme("Light")


def drop(win, paths):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    args = (Qt.DropAction.CopyAction, mime, LEFT, Qt.KeyboardModifier.NoModifier)
    drag = QDragEnterEvent(QPointF(440, 200), *args)
    QApplication.sendEvent(win, drag)
    assert drag.isAccepted()
    event = QDropEvent(QPointF(440, 200), *args)
    QApplication.sendEvent(win, event)
    assert event.isAccepted()


def scanned(qtbot, ctrl, count):
    qtbot.waitUntil(
        lambda: not ctrl.folders and not ctrl.reading and len(ctrl.entries) == count and not ctrl.scans,
        timeout=45000,
    )


def test_drop_mixed_convert_retry_and_restore(window, qtbot, movie, tmp_path, clean_page, ruled_pdf):
    w = window
    c, pane = w.ctrl, w.convert
    assert pane.stack.currentIndex() == 0 and pane.raw_import.isVisibleTo(w)
    capture(w, "home")
    folder = tmp_path / "nested"
    folder.mkdir()
    factory.write(folder / "table.csv", factory.CSV)
    (folder / "docs").mkdir()
    factory.write(folder / "docs/lesson.md", factory.MARKUP)
    assert len(expand_paths([folder], False)[0]) == 1
    wav = factory.tone(tmp_path / "copy.wav")
    bad = tmp_path / "empty.bin"
    bad.touch()
    drop(w, [movie, wav, clean_page, ruled_pdf, folder, bad])
    scanned(qtbot, c, 7)
    qtbot.waitUntil(lambda: bool(c.entries[0].thumbnail), timeout=15000)
    assert [e.state for e in c.entries] == ["Ready"] * 6 + ["Failed"]
    assert c.entries[-1].category == "invalid" and pane.run.isEnabled()
    assert [e.route.key for e in c.entries[:6]] == [
        "video:mp4",
        "audio:mp3",
        "image:webp",
        "document:txt",
        "table:xlsx",
        "document:pdf",
    ]
    assert pane.table.current() is c.entries[0]
    pane.panel.renamer.setFocus()
    qtbot.keyClicks(pane.panel.renamer, "output clip")
    assert pane.table.current().stem == "output clip"
    capture(w, "queue")
    # A changed source must fail only its own job.
    factory.tone(wav, seconds=1)
    qtbot.mouseClick(pane.run, LEFT)
    assert len(c.running) == 2 and len(c.active) == 6
    capture(w, "working")
    qtbot.waitUntil(lambda: not c.active, timeout=60000)
    assert c.entries[1].category == "changed"
    for e in (c.entries[0], *c.entries[2:-1]):
        assert e.state == "Complete", (e.name, e.message, e.detail)
        assert Path(e.result.path).is_file()
    assert Path(c.entries[0].result.path).name == "output clip.mp4"
    pane.table.focus(c.entries[1])
    qtbot.mouseClick(pane.panel.action, LEFT)
    scanned(qtbot, c, 7)
    assert c.entries[1].state == "Ready"
    qtbot.mouseClick(pane.run, LEFT)
    qtbot.waitUntil(lambda: not c.active, timeout=30000)
    assert c.entries[1].state == "Complete"
    c.remove([c.entries[-1]])
    pane.table.focus(c.entries[0])
    capture(w, "completed")
    qtbot.mouseClick(w.buttons.button(2), LEFT)
    assert w.stack.currentWidget() == w.history and len(w.history.records) == 7
    w.history.search.setText(movie.name)
    assert len(w.history.records) == 1
    w.history.view.selectRow(0)
    qtbot.mouseClick(w.history.again, LEFT)
    scanned(qtbot, c, 7)
    assert c.entries[-1].stem == "output clip" and c.entries[-1].state == "Ready"
    assert w.stack.currentIndex() == 0


def test_dialogs_and_presets(window, qtbot, clean_page, monkeypatch):
    w = window
    c = w.ctrl
    info = detect(clean_page, c.tools)
    picker = show(qtbot, FormatDialog(w, registry.routes(info, c.tools)))
    qtbot.keyClicks(picker.search, "unknown format")
    assert not picker.select.isEnabled() and not picker.results.count()
    picker.search.setText("OCR searchable")
    assert picker.chosen.key == "ocr:pdf" and picker.note.text()
    capture(picker, "choose-format")
    qtbot.mouseClick(picker.select, LEFT)
    assert picker.result() == 1
    selected = registry.match(info, "image:webp", c.tools)
    opts = show(qtbot, OptionsDialog(w, info, selected, c.tools, {"quality": 87}, c.journal))
    opts.load_preset(opts.presets.findText("Square · 1080 px"))
    assert value_of(opts.widgets["width"]) == 1080 and value_of(opts.widgets["fit"]) == "fill"
    opts.load_preset(0)
    assert value_of(opts.widgets["quality"]) == 87 and value_of(opts.widgets["width"]) == 0
    opts.widgets["quality"].setValue(73)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args: ("My profile", True))
    opts.save_preset()
    assert c.journal.get("preset-image:webp")["My profile"]["quality"] == 73
    opts.load_preset(1)
    opts.load_preset(opts.presets.findText("My profile"))
    assert value_of(opts.widgets["quality"]) == 73
    opts.remove_preset()
    assert c.journal.get("preset-image:webp") == {}
    capture(opts, "settings")
    opts.accept()
    raw = show(qtbot, RawDialog(w))
    assert raw.values() == {"format": "s16le", "channels": 2, "rate": 48000}
    raw.tabs.setCurrentIndex(1)
    assert raw.values()["format"] == "yuv420p" and raw.values()["fps"] == 30
    raw.close()


def test_queue_combining_pause_cancel_and_priority(window, qtbot, tmp_path):
    w = window
    c = w.ctrl
    inputs = []
    for i, color in enumerate(["red", "blue", "green"]):
        src = tmp_path / f"panel-{i}.png"
        Image.new("RGB", (320, 160), color).save(src)
        inputs.append(src)
    c.import_paths(inputs)
    scanned(qtbot, c, 3)
    c.move(c.entries[-1], -2)
    assert c.entries[0].paths[0] == inputs[-1]
    w.convert.table.selectAll()
    chosen = w.convert.selected_or_all()
    target = next(
        r for r in registry.combined_routes([e.info for e in chosen], c.tools) if r.key == "assemble:tiff"
    )
    c.combine(chosen, target)
    assert len(c.entries) == 1
    c.split(c.entries[0])
    assert len(c.entries) == 3
    c.paused = True
    c.enqueue(c.entries)
    assert len(c.active) == 3 and not c.running
    qtbot.mouseClick(w.convert.stop, LEFT)
    assert all(e.state == "Cancelled" for e in c.entries)
    assert all(j["state"] == "Cancelled" for j in c.journal.list())
    qtbot.mouseClick(w.convert.pause, LEFT)
    for e in c.entries:
        c.edit(e)
    c.combine(c.entries.copy(), target)
    c.enqueue(c.entries)
    qtbot.waitUntil(lambda: not c.active, timeout=30000)
    assert c.entries[0].state == "Complete", c.entries[0].message
    with Image.open(c.entries[0].result.path) as pages:
        assert pages.n_frames == 3
        assert pages.getpixel((2, 2)) == (0, 128, 0)


def test_editor_review_and_export(window, qtbot, tmp_path):
    win = window
    qtbot.mouseClick(win.buttons.button(1), LEFT)
    editor = win.editor
    assert win.stack.currentWidget() == editor
    cues = [
        {
            "start": 0,
            "end": 2.25,
            "speaker": "Speaker 1",
            "text": "We arrived early.",
            "confidence": 0.9,
            "words": [{"start": 0, "end": 0.34, "text": "We", "probability": 0.91}],
        },
        {"start": 3.125, "end": 4.125, "speaker": "Speaker 2", "text": "Thank you.", "confidence": 0.82},
    ]
    file = factory.write(
        tmp_path / "session.json", json.dumps({"schema": "universal-transcript/1", "segments": cues})
    )
    checksum = factory.sha(file)
    editor.load(file)
    qtbot.waitUntil(lambda: not editor.loading, timeout=20000)
    assert editor.view.rowCount() == 2
    editor.find.setText("speaker 2")
    assert editor.view.isRowHidden(0) and not editor.view.isRowHidden(1)
    editor.find.clear()
    editor.view.item(0, 2).setText("Lynn")
    editor.view.item(1, 3).setText("Everyone is here.")
    assert editor.dirty
    edited = editor.collect()
    assert edited[0]["speaker"] == "Lynn" and edited[0]["words"] == cues[0]["words"]
    assert "confidence" not in edited[1]
    capture(win, "editor")
    editor.export_to(edited, str(tmp_path), "json")
    qtbot.waitUntil(lambda: not editor.loading, timeout=20000)
    assert editor.last != file and factory.sha(file) == checksum
    assert not editor.dirty and json.loads(editor.last.read_text())["segments"] == edited
    editor.export_to(edited, str(tmp_path), "vtt")
    qtbot.waitUntil(lambda: not editor.loading, timeout=20000)
    text = editor.last.read_text("utf-8-sig")
    assert "Lynn: We arrived" in text and "Everyone is here." in text


def test_models_filtering_dark_mode_and_settings(window, qtbot):
    win = window
    qtbot.mouseClick(win.buttons.button(3), LEFT)
    assert win.engines.engines.rowCount() >= 10
    win.engines.tabs.setCurrentIndex(1)
    win.engines.family.setCurrentText("Tesseract")
    win.engines.filter.setText("English")
    assert win.engines.listing.rowCount() == 1
    win.engines.listing.selectRow(0)
    if win.engines.current()[-1] != "Installed":
        assert win.engines.remove.isHidden() and not win.engines.remove.isEnabled()
    win.engines.filter.clear()
    capture(win, "models")
    qtbot.mouseClick(win.buttons.button(4), LEFT)
    win.prefs.controls["workers"].setValue(3)
    win.prefs.theme.setCurrentText("Dark")
    assert win.ctrl.prefs["workers"] == 3
    assert win.journal.get("preferences")["theme"] == "Dark"
    capture(win, "preferences")
    qtbot.mouseClick(win.buttons.button(0), LEFT)
    capture(win, "dark")
    win.resize(900, 550)
    QApplication.processEvents()
    capture(win, "compact")
    assert win.width() == 900 and win.height() == 550
    assert win.convert.browse.mapTo(win, win.convert.browse.rect().bottomLeft()).y() < win.height()
    assert win.side.width() < 90 and win.buttons.button(3).accessibleName() == "Engines & models"
    win.resize(1180, 748)
    QApplication.processEvents()
    assert win.side.width() == 207 and win.buttons.button(0).text().strip() == "Convert"


def test_batch_journal_and_cancel_performance(window, qtbot, tmp_path):
    c = window.ctrl
    info = detect(factory.picture(tmp_path / "batch.png"), c.tools)
    route = registry.match(info, "image:jpg", c.tools)
    c.paused = True
    c.prefs["previews"] = False
    # Synthetic repeated entries exercise the Qt model, state transitions and
    # SQLite writes. Actual engine throughput is measured separately.
    entries = [Entry([info.file], sources=[info], route=route, state="Ready") for _ in range(1000)]
    c.entries.extend(entries)
    c.rows_changed.emit()
    start = time.perf_counter()
    c.enqueue(entries)
    queued = time.perf_counter()
    assert len(c.active) == 1000
    c.cancel(c.active)
    ended = time.perf_counter()
    assert len(c.active) == 0
    assert len(c.journal.list()) == 1000
    assert all(j["state"] == "Cancelled" for j in c.journal.list())
    print("Qt batch 1000 queue / cancel, seconds", queued - start, ended - queued)
    assert queued - start < 3 and ended - queued < 3


def test_multitrack_editor_and_recording_link(window, qtbot, tmp_path):
    win = window
    editor = win.editor
    src = factory.write(
        tmp_path / "lecture.json",
        json.dumps(
            {
                "schema": "universal-transcript/1",
                "metadata": {"time_origin": "selection", "selection_start": 0.25, "model": "base"},
                "segments": [
                    {"start": 0, "end": 0.4, "speaker": "Speaker 1", "text": "Hello", "confidence": 0.95},
                    {
                        "start": 0.5,
                        "end": 1.0,
                        "speaker": "Speaker 1",
                        "text": "Class",
                        "confidence": 0.85,
                    },
                ],
                "tracks": {
                    "screen": [{"start": 0, "end": 2, "text": "Slide A", "confidence": 0.7}],
                    "captions": [{"start": 0.1, "end": 1, "text": "A greeting"}],
                },
            }
        ),
    )
    original = factory.sha(src)
    win.open_editor(src)
    qtbot.waitUntil(lambda: not editor.loading, timeout=20000)
    assert editor.track.isVisibleTo(win) and editor.track.count() == 3
    assert editor.view.item(0, 4).text() == "95%"
    assert not editor.view.item(0, 4).flags() & Qt.ItemFlag.ItemIsEditable
    editor.replace_speaker("Speaker 1", "Asha")
    assert [cue["speaker"] for cue in editor.collect()] == ["Asha", "Asha"]
    assert editor.view.item(1, 4).text() == "85%"
    sound = factory.tone(tmp_path / "class.wav")
    editor.attach_recording(sound)
    qtbot.waitUntil(lambda: not editor.loading, timeout=15000)
    assert editor.recording[0].file == sound and editor.recording[2] == 0.25
    assert editor.listen.isEnabled()
    editor.track.setCurrentIndex(editor.track.findData("screen"))
    assert editor.view.rowCount() == 1 and editor.view.item(0, 3).text() == "Slide A"
    editor.view.item(0, 3).setText("Slide B")
    assert editor.view.item(0, 4).text() == "—"
    editor.export_to(editor.collect(), str(tmp_path), "json")
    qtbot.waitUntil(lambda: not editor.loading, timeout=30000)
    data = json.loads(editor.last.read_text("utf-8"))
    assert data["metadata"]["model"] == "base" and data["metadata"]["selection_start"] == 0.25
    assert data["segments"][0]["speaker"] == "Asha" and data["segments"][1]["confidence"] == 0.85
    assert data["tracks"]["screen"][0]["text"] == "Slide B"
    assert data["tracks"]["captions"][0]["text"] == "A greeting"
    assert str(sound) not in editor.last.read_text("utf-8")
    assert factory.sha(src) == original
    editor.export_to(editor.collect(), str(tmp_path), "html")
    qtbot.waitUntil(lambda: not editor.loading, timeout=30000)
    doc = editor.last.read_text("utf-8")
    assert "A greeting" in doc and "Slide B" in doc and "Asha" in doc
    editor.track.setCurrentIndex(editor.track.findData("segments"))
    editor.disconnect_recording()
    assert editor.recording is None
    win.resize(900, 550)
    capture(win, "lecture-compact")
    assert win.width() <= 900 and win.height() <= 550


def test_transcript_playback_decoding(tmp_path, multimedia):
    """Check the data sent to the playback API without activating a speaker."""
    import io
    import wave

    import numpy as np

    from converter.domain import Problem
    from converter.preview import cue_audio

    src = factory.tone(tmp_path / "lesson.wav", seconds=3, hz=550)
    info = detect(src, multimedia)
    wav = cue_audio(info, multimedia, 0, 0.4, 1.65)
    with wave.open(io.BytesIO(wav)) as f:
        assert f.getnchannels() == 1 and f.getframerate() == 24000 and f.getsampwidth() == 2
        assert f.getnframes() == 30000
        samples = np.frombuffer(f.readframes(f.getnframes()), "<i2")
        assert (
            abs(np.fft.rfftfreq(len(samples), 1 / 24000)[np.abs(np.fft.rfft(samples)).argmax()] - 550) < 1
        )
    for index, start, end in [(0, 2, 1), (0, -1, 1), (3, 0, 1), (0, 1, 100)]:
        with pytest.raises(Problem, match="track|playback"):
            cue_audio(info, multimedia, index, start, end)


def test_offline_guide_keyboard_and_search(window, qtbot):
    from converter.ui.guide import GuideDialog

    w = window
    assert w.shortcuts[0].key().toString() == "F1"
    # The hidden test window does not have foreground keyboard focus.
    w.shortcuts[0].activated.emit()
    guide = w.findChild(GuideDialog)
    assert guide is not None and guide.isVisibleTo(w)
    assert guide.list.count() >= 13 and "First conversion" == guide.heading.text()
    assert "Launch" in guide.content.toPlainText()
    capture(guide, "guide")
    qtbot.keyClicks(guide.search, "speaker")
    assert 1 <= guide.list.count() < 10
    assert guide.content.extraSelections()
    guide.search.setText("nonexistent query")
    assert not guide.list.count() and "No matching" in guide.heading.text()
    guide.search.clear()
    guide.resize(694, 428)
    guide.list.setCurrentRow(guide.list.count() - 1)
    assert "Ctrl+F" in guide.content.toPlainText()
    assert not guide.content.openExternalLinks() and not guide.content.openLinks()
    assert not guide.content.horizontalScrollBar().maximum()
    qtbot.keyClick(guide, Qt.Key.Key_Escape)
    assert not guide.isVisible()


def test_context_sensitive_settings(window, qtbot, tracks):
    from converter.ui.dialogs import set_control

    ctrl = window.ctrl
    info = detect(tracks, ctrl.tools)

    def options(key):
        route = registry.match(info, key, ctrl.tools)
        return show(qtbot, OptionsDialog(window, info, route, ctrl.tools, {}, ctrl.journal))

    form = options("video:mp4")
    w = form.widgets
    assert not w["fit"].isEnabled() and not w["two_pass"].isEnabled()
    set_control(w["width"], 720)
    set_control(w["height"], 410)
    assert w["fit"].isEnabled()
    set_control(w["normalize"], "-16")
    assert w["two_pass"].isEnabled()
    w["two_pass"].setChecked(True)
    set_control(w["audio_codec"], "copy")
    assert not w["normalize"].isEnabled() and not form.current_values()["two_pass"]
    assert form.current_values()["normalize"] == ""
    set_control(w["audio_stream"], -1)
    assert not w["audio_codec"].isEnabled()
    set_control(w["audio_stream"], info.streams("audio")[0]["index"])
    assert w["audio_codec"].isEnabled() and w["normalize"].isEnabled()
    set_control(w["video_bitrate"], 2000)
    assert not w["quality"].isEnabled()
    form.accept()
    assert form.values["normalize"] == "-16" and form.values["two_pass"]

    lecture = options("lecture:html")
    w = lecture.widgets
    assert not w["cue_length"].isEnabled()
    set_control(w["segment_mode"], "subtitles")
    assert w["cue_length"].isEnabled()
    if "speakers" in w:
        assert not w["speaker_words"].isEnabled()
        w["diarize"].setChecked(True)
        assert w["speakers"].isEnabled() and w["speaker_words"].isEnabled()
    w["screen_text"].setChecked(False)
    assert not w["interval"].isEnabled() and not w["illustrate"].isEnabled()
    set_control(w["subtitle_stream"], -1)
    assert not w["screen_text"].isEnabled()
    assert w["screen_text"].isChecked() and w["interval"].isEnabled()
    lecture.accept()
    assert lecture.values["screen_text"]


def test_queue_shares_model_slot(window, tracks, movie, monkeypatch):
    from dataclasses import replace

    ctrl = window.ctrl

    def job(path, key):
        info = detect(path, ctrl.tools)
        route = registry.match(info, key, ctrl.tools)
        return Entry([path], sources=[info], route=route, state="Queued")

    video = job(tracks, "lecture:json")
    transcript = job(movie, "transcribe:txt")
    audio = job(movie, "audio:wav")
    # Scheduling only. Actual recognition and conversion run in the integration suites.
    dispatched = []
    ctrl.prefs["previews"] = False
    monkeypatch.setattr(ctrl.tasks, "submit", lambda task, done: dispatched.append(task))
    ctrl.entries.extend([video, transcript, audio])
    ctrl.rows_changed.emit()
    try:
        ctrl.pump()
        assert [e.state for e in ctrl.entries] == ["Converting", "Queued", "Converting"]
        assert len(dispatched) == 2
        video.state = "Complete"
        ctrl.pump()
        assert transcript.state == "Converting" and len(dispatched) == 3
        video.sources = [replace(video.info, kind="transcript")]
        assert not video.recognizes_speech
    finally:
        ctrl.entries.clear()
        ctrl.rows_changed.emit()


def test_preview_and_compare_real_output(window, qtbot, tmp_path):
    c = window.ctrl
    original = factory.picture(tmp_path / "transparency.png", size=(540, 360), alpha=True)
    drop(window, [original])
    scanned(qtbot, c, 1)
    item = c.entries[0]
    route = registry.match(item.info, "image:jpg", c.tools)
    opts = show(qtbot, OptionsDialog(window, item.info, route, c.tools, {}, c.journal, controller=c))
    opts.widgets["width"].setValue(198)
    opts.widgets["grayscale"].setChecked(True)
    capture(opts, "preview-settings")
    qtbot.mouseClick(opts.preview_button, LEFT)
    dialog = opts.comparison
    qtbot.waitUntil(lambda: dialog.complete, timeout=30000)
    assert dialog.data, dialog.note.text()
    assert dialog.data["width"] == 198 and dialog.data["height"] == 132
    assert dialog.data["size"] > 0 and "original" in dialog.delta.text()
    assert not dialog.before.surface.pixels.isNull() and not dialog.after.surface.pixels.isNull()
    p = dialog.after.surface.pixels.toImage().pixelColor(20, 20)
    assert p.red() == p.green() == p.blue()
    capture(dialog, "preview-output")
    dialog.view.setCurrentIndex(2)
    assert dialog.before.isHidden() and not dialog.after.isHidden()
    dialog.view.setCurrentIndex(1)
    assert not dialog.before.isHidden() and dialog.after.isHidden()
    qtbot.mouseClick(dialog.back, LEFT)
    assert opts.comparison is None
    assert item.state == "Ready" and not item.result and not item.opts
    assert not list(tmp_path.rglob("*.jpg"))
    # Close the dialog before another real worker can post back.
    qtbot.mouseClick(opts.preview_button, LEFT)
    active = opts.comparison
    qtbot.mouseClick(active.back, LEFT)
    assert active.stop.is_set() and opts.comparison is None
    qtbot.waitUntil(active.task.done, timeout=10000)
    original.write_bytes(b"changed")
    qtbot.mouseClick(opts.preview_button, LEFT)
    problem = opts.comparison
    qtbot.waitUntil(lambda: problem.complete, timeout=10000)
    assert not problem.data and "changed" in problem.note.text().lower()
    qtbot.mouseClick(problem.back, LEFT)
    opts.accept()
    assert opts.values["width"] == 198 and opts.values["grayscale"]
    assert item.state == "Ready" and not list(tmp_path.rglob("*.jpg"))


def test_subtitle_picture_preview_ocr_and_editor(window, qtbot, tmp_path, multimedia):
    from .subpicture_samples import vobsub

    ctrl = window.ctrl
    idx, sub = vobsub(tmp_path, multimedia)
    assert expand_paths([idx, sub], False)[0] == [idx]
    assert expand_paths([sub], False)[0] == [sub]
    drop(window, [sub, idx])
    scanned(qtbot, ctrl, 1)
    item = ctrl.entries[0]
    assert item.info.fmt == "vobsub" and item.route.key == "bitmap:srt"
    qtbot.waitUntil(lambda: bool(item.thumbnail), timeout=18000)
    assert not window.convert.panel.editor.isVisibleTo(window)
    capture(window, "vobsub")
    qtbot.mouseClick(window.convert.run, LEFT)
    qtbot.waitUntil(lambda: not ctrl.active, timeout=30000)
    assert item.state == "Complete", (item.message, item.detail)
    qtbot.waitUntil(lambda: window.convert.panel.editor.isVisibleTo(window))
    qtbot.mouseClick(window.convert.panel.editor, LEFT)
    qtbot.waitUntil(lambda: not window.editor.loading, timeout=15000)
    assert [c["text"] for c in window.editor.collect()] == ["Morning train", "Library opens"]
    assert window.editor.view.rowCount() == 2


@pytest.mark.parametrize("fmt", ["scc", "stl"])
def test_broadcast_result_reopened_from_output(window, qtbot, tmp_path, fmt):
    src = factory.write(tmp_path / "input.srt", "1\n00:00:03,000 --> 00:00:05,000\nBetween trains.\n")
    drop(window, [src])
    ctrl = window.ctrl
    scanned(qtbot, ctrl, 1)
    item = ctrl.entries[0]
    route = registry.match(item.info, "captions:" + fmt, ctrl.tools)
    ctrl.edit(item, route=route, opts={"offset": 2.0})
    qtbot.mouseClick(window.convert.run, LEFT)
    qtbot.waitUntil(lambda: not ctrl.active, timeout=30000)
    assert item.state == "Complete", (item.message, item.detail)
    qtbot.mouseClick(window.convert.panel.editor, LEFT)
    qtbot.waitUntil(lambda: not window.editor.loading, timeout=15000)
    (cue,) = window.editor.collect()
    assert cue["start"] == pytest.approx(5, abs=0.04)
    assert cue["text"] == "Between trains."


def test_find_and_review_weak_words(window, qtbot, tmp_path):
    track = [
        dict(start=1, end=3, text="Last week we took the train.", speaker="Anna", confidence=0.96),
        dict(
            start=4,
            end=7,
            text="The trip to Marlow was quick.",
            speaker="Ben",
            confidence=0.87,
            words=[dict(text=" Marlow", start=5.25, end=5.68, probability=0.31)],
        ),
        dict(start=8, end=11, text="We went back the next day.", speaker="Anna", confidence=0.50),
        dict(
            start=12,
            end=14,
            text="The last train was early.",
            speaker="Ben",
            confidence=0.91,
            words=[dict(text=" early.", start=13, end=14, probability=0.59)],
        ),
    ]
    document = dict(
        schema="universal-transcript/1",
        segments=track,
        tracks={
            "screen": [dict(start=2, end=3, text="Station")],
            "captions": [dict(start=2, end=5, text="Arrival", estimated_stop=True)],
        },
    )
    path = factory.write(tmp_path / "journey.json", json.dumps(document))
    editor = window.editor
    window.open_editor(path)
    qtbot.waitUntil(lambda: not editor.loading, timeout=15000)
    assert editor.review_rows == [1, 2, 3]
    assert editor.next_mark.isVisibleTo(window) and editor.next_key.isEnabled()
    assert "Review (3)" in editor.next_mark.text()
    qtbot.mouseClick(editor.next_mark, LEFT)
    assert editor.view.currentRow() == 1
    assert "Marlow" in editor.notes.text() and "31%" in editor.notes.text()
    assert editor.view.item(1, 4).text() == "87%" and not editor.view.item(1, 4).icon().isNull()
    assert "Marlow" in editor.view.item(1, 4).toolTip()
    capture(window, "transcript-review")
    editor.next_key.activated.emit()
    assert editor.view.currentRow() == 2 and "50%" in editor.notes.text()
    editor.prev_key.activated.emit()
    assert editor.view.currentRow() == 1
    editor.prev_key.activated.emit()
    assert editor.view.currentRow() == 3
    editor.find.setText("Anna")
    assert editor.review_rows == [2] and editor.view.currentRow() == 0
    editor.next_key.activated.emit()
    assert editor.view.currentRow() == 2
    editor.find.setText("unmatched")
    assert not editor.next_mark.isVisibleTo(window) and not editor.next_key.isEnabled()
    assert not editor.listen.isEnabled() and not editor.remove.isEnabled()
    assert len(editor.collect()) == 4
    editor.find.clear()
    editor.view.item(1, 3).setText("The trip to Marlowe was quick.")
    assert editor.review_rows == [2, 3] and "words" not in editor.collect()[1]
    editor.view.item(1, 3).setText(track[1]["text"])
    assert editor.review_rows == [1, 2, 3] and "words" in editor.collect()[1]
    editor.view.item(1, 2).setText("Benjamin")
    assert editor.review_rows == [1, 2, 3]
    editor.track.setCurrentIndex(editor.track.findData("captions"))
    assert editor.review_rows == [0] and "Estimated end" in editor.notes.text()
    editor.track.setCurrentIndex(editor.track.findData("screen"))
    assert not editor.review_rows and not editor.next_mark.isVisibleTo(window)
    editor.track.setCurrentIndex(editor.track.findData("segments"))
    window.resize(900, 550)
    editor.next_flagged()
    assert editor.view.currentRow() == 1 and "Marlow" in editor.notes.text()
    capture(window, "review-compact")
    assert editor.review.geometry().right() < editor.width()
    assert editor.next_mark.width() >= editor.next_mark.minimumSizeHint().width()


def test_play_and_review_possible_gaps(window, qtbot, tmp_path, monkeypatch):
    import io
    import wave

    import numpy as np

    from converter import client
    from converter.preview import cue_audio

    src = factory.write(
        tmp_path / "gap.json",
        json.dumps(
            dict(
                schema="universal-transcript/1",
                metadata=dict(time_origin="selection", selection_start=0.5),
                segments=[
                    dict(
                        start=0,
                        end=0.25,
                        text="Nearby cue",
                        confidence=0.88,
                        speech_gaps=[dict(start=0.5, end=2.5, channel=2)],
                    ),
                    dict(start=3, end=3.5, text="Another cue", rechecked=True),
                ],
            )
        ),
    )
    sound = factory.tone(tmp_path / "stereo.wav", seconds=4, hz=440, channels=2)
    editor = window.editor
    window.open_editor(src)
    qtbot.waitUntil(lambda: not editor.loading, timeout=15000)
    editor.attach_recording(sound)
    qtbot.waitUntil(lambda: not editor.loading, timeout=15000)
    assert editor.review_rows == [0, 1]
    assert editor.gap_button.isVisibleTo(window) and "channel 2" in editor.notes.text()
    window.resize(900, 550)
    capture(window, "gap-review")
    assert editor.timestamps.geometry().right() < editor.width()
    requests = []

    # Suppress device output and decode the exact requested samples below.
    def capture_playback(op, data, **kwargs):
        assert op == "listen"
        requests.append(data)
        return True

    with monkeypatch.context() as audio_sink:
        audio_sink.setattr(client, "call", capture_playback)
        qtbot.mouseClick(editor.gap_button, LEFT)
        qtbot.waitUntil(lambda: bool(requests) and editor.playing is None, timeout=10000)
    args = requests[0]
    assert (args["start"], args["end"], args["channel"]) == (1.0, 3.0, 2)
    info = editor.recording[0]
    audio = cue_audio(info, args["tools"], args["stream"], args["start"], args["end"], args["channel"])
    with wave.open(io.BytesIO(audio)) as f:
        assert f.getnframes() == 48000
        samples = np.frombuffer(f.readframes(f.getnframes()), "<i2")
        peak = np.fft.rfftfreq(len(samples), 1 / f.getframerate())[np.abs(np.fft.rfft(samples)).argmax()]
        assert abs(peak - 770) < 1
    from converter.domain import Problem

    for bad in (True, 0, 3, "1", 1.5):
        with pytest.raises(Problem, match="channel"):
            cue_audio(info, args["tools"], args["stream"], 0, 1, bad)
    editor.view.item(0, 3).setText("Another word.")
    assert editor.collect()[0]["speech_gaps"][0]["channel"] == 2
    editor.dismiss_gaps()
    assert editor.dirty and editor.review_rows == [1] and "speech_gaps" not in editor.collect()[0]
    editor.next_flagged()
    assert "second pass" in editor.notes.text() and not editor.gap_button.isVisibleTo(window)
    assert editor.collect()[1]["rechecked"]
    editor.export_to(editor.collect(), str(tmp_path), "json")
    qtbot.waitUntil(lambda: not editor.loading, timeout=30000)
    assert editor.last != src and not editor.dirty
    assert "speech_gaps" in json.loads(src.read_text(encoding="utf-8"))["segments"][0]
    window.open_editor(editor.last)
    qtbot.waitUntil(lambda: not editor.loading, timeout=15000)
    assert editor.review_rows == [1] and editor.collect()[0]["text"] == "Another word."
    assert editor.collect()[1]["rechecked"] and "speech_gaps" not in editor.collect()[0]
