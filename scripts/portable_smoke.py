"""Runs inside a built runtime with no development packages on sys.path."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from converter import _runtime_handle, client, registry
from converter.domain import Request
from converter.engines.documents import office_environment
from converter.journal import Journal
from converter.resources import ROOT
from converter.ui.app import Window
from converter.ui.comparison import ImageComparison
from converter.ui.guide import GuideDialog
from converter.ui.style import apply_theme


def wait_until(test, seconds=60):
    limit = time.monotonic() + seconds
    while not test():
        if time.monotonic() > limit:
            raise TimeoutError("Desktop did not reach expected state")
        QApplication.processEvents()
        time.sleep(0.01)


def extended(convert):
    convert("sensor_png", "sensor", "develop:png", tone="linear")
    convert("lossless", "sensor_png", "encode-image:jxl", distance=0.0)
    convert("recovered", "lossless", "decode-image:png")
    convert("tracker", "module", "audio:wav", subsong=2)
    convert("stl", "captions", "captions:stl")
    convert("scc", "captions", "captions:scc")
    convert("hwpx_doc", "hwpx", "document:docx")
    convert("print", "xps", "xps:pdf", pages="2,1")
    convert("sylk", "table", "table:slk")
    convert("dif", "sylk", "table:dif", encoding="utf-8")
    convert("reimported", "dif", "table:json")
    convert("attached", "embedded", "attachments:zip")
    convert("pictures", "sup", "bitmap:zip")
    convert("picture_words", "idx", "bitmap:json", language="eng")


def compare_sensor(win, source):
    info = client.inspect(source, win.ctrl.tools)
    assert info.fmt == "dng"
    route = registry.match(info, "develop:png", win.ctrl.tools)
    dialog = ImageComparison(win, info, route, {"tone": "linear"}, win.ctrl)
    dialog.open()
    wait_until(lambda: dialog.complete)
    assert dialog.data, dialog.note.text()
    dimensions = dialog.data["width"], dialog.data["height"]
    assert dimensions == (144, 256)
    assert not dialog.before.surface.pixels.isNull() and not dialog.after.surface.pixels.isNull()
    dialog.view.setCurrentIndex(2)
    assert dialog.before.isHidden() and not dialog.after.isHidden()
    size = dialog.data["size"]
    dialog.back.click()
    assert not dialog.isVisible()
    return size


def main():
    work = Path.cwd()
    assert ROOT == Path(sys.executable).resolve().parents[1]
    assert sys.flags.isolated and _runtime_handle is not None
    assert all(Path(entry).resolve().is_relative_to(ROOT) for entry in sys.path), sys.path
    samples = json.loads((work / "samples.json").read_text("utf-8"))
    dest = work / "转换 & 50%"
    app = QApplication(["Universal Converter"])
    app.setStyle("Fusion")
    apply_theme("Dark")
    journal = Journal()
    journal.set("preferences", {"directory": str(dest), "workers": 2, "theme": "Dark"})
    win = Window(journal, [work / samples[k] for k in ("page", "table", "movie")])
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.show()
    ctrl = win.ctrl
    wait_until(
        lambda: (
            not ctrl.discovering
            and not ctrl.folders
            and not ctrl.scans
            and not ctrl.reading
            and len(ctrl.entries) == 3
        )
    )
    tools = ctrl.tools
    assert tools and not tools["issues"], tools.get("issues")
    for engine in ["ffmpeg", "ffprobe", "pandoc"]:
        assert Path(tools[engine]).is_relative_to(ROOT), engine
    bundled_office = (ROOT / "tools" / "LibreOffice").is_dir()
    if bundled_office:
        assert Path(tools["soffice"]).is_relative_to(ROOT)
        expected = ROOT / "runtime/Lib/site-packages/shiboken6"
        assert Path(office_environment(tools["soffice"])["PATH"].split(";")[0]) == expected
    assert set(tools["models"]["whisper"]) == {"base"}
    assert set(tools["models"]["ocr"]) >= {"eng", "spa", "deu", "fra", "osd"}
    assert all(item.state == "Ready" for item in ctrl.entries), [item.message for item in ctrl.entries]
    assert win.shortcuts[0].key().toString() == "F1"
    win.shortcuts[0].activated.emit()
    guide = win.findChild(GuideDialog)
    assert guide is not None and guide.isVisibleTo(win)
    guide.search.setText("CBR")
    assert guide.list.count() and "CBR" in guide.content.toPlainText()
    guide.close()
    win.convert.run.click()
    wait_until(lambda: not ctrl.active, 120)
    results = {}
    for item in ctrl.entries:
        assert item.state == "Complete", (item.message, item.detail)
        results[item.route.key] = item.result.path
    preview_size = compare_sensor(win, work / samples["sensor"])
    win.close()
    win.tasks.pool.shutdown(wait=True, cancel_futures=True)
    app.processEvents()

    def convert(name, key, route, **options):
        path = work / samples[key] if key in samples else Path(results[key])
        info = client.inspect(path, tools)
        req = Request([info], route, str(dest), name, options)
        try:
            result = client.convert(req, tools, timeout=180)
        except Exception as exc:
            print(name, str(exc), getattr(exc, "detail", ""), file=sys.stderr)
            raise
        results[name] = result.path
        print(name, f"{result.seconds:.2f}s", flush=True)

    extended(convert)
    assert Path(results["sensor_png"]).stat().st_size == preview_size
    convert("ocr", "page", "ocr:txt")
    convert("searchable", "page", "ocr:pdf")
    convert("doc", "markdown", "document:docx")
    convert("data", "table", "table:parquet")
    convert("audio", "movie", "audio:flac")
    convert("book", "words", "book:tcr")
    convert("book_text", "book", "document:txt")
    if (ROOT / "tools" / "libarchive").is_dir():
        assert tools.get("libarchive")
        convert("archive", "archive", "archive:zip")
    if bundled_office:
        convert("native", "word", "office:pdf")
    local_english = [
        v["id"]
        for v in tools["voices"]
        if v["language"].startswith("en") and not v["id"].startswith("kokoro-")
    ]
    if local_english:
        convert("windows", "words", "narrate:wav", voice=local_english[0])
    if "kokoro" in tools["models"]["neural"]:
        convert("neural", "words", "narrate:wav", voice="kokoro-3")
    ref = "windows" if local_english else "neural"
    if ref in results:
        convert("speech", ref, "transcribe:json", model="base", device="cpu", words=True)
        chosen = local_english[0] if local_english else "kokoro-3"
        convert("story", "words", "narrated-video:mp4", voice=chosen, speed="fast")
        convert("timeline", "story", "lecture:html", device="cpu", interval=2.0, model="base")

    state = {
        "models": tools["models"],
        "voices": len(tools["voices"]),
        "libarchive": tools.get("libarchive", ""),
        "guide_search": True,
        "camera_output_preview": True,
        "hardware": tools["hardware"],
        "ffmpeg": tools["ffversion"],
        "pandoc": tools["pandoc_version"],
        "office": bundled_office,
        "results": results,
    }
    (work / "results.json").write_text(json.dumps(state), encoding="utf-8")


if __name__ == "__main__":
    main()
