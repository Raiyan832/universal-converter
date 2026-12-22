"""Time-align independent evidence from a recording, without generating a summary."""

from __future__ import annotations

import base64
import io
from bisect import bisect_right
from contextlib import ExitStack
from dataclasses import replace
from html import escape

from ..domain import Context, Field, Problem, Route, clock_label, phase
from . import captions, documents, media, ocr, speech

ENGINES = {"lecture"}
EXPORTS = {
    "html": "Illustrated timeline",
    "json": "Editable multitrack transcript",
    "docx": "Word timeline",
    "pdf": "Printable timeline",
}
LABELS = {"speech": "Speech", "screen": "Screen", "captions": "Caption"}


def has_ocr(tools):
    return bool(tools.get("tesserocr") and set(tools["models"]["ocr"]) - {"osd"})


def routes(info, tools):
    if info.kind == "transcript":
        for ext in ("html", "docx", "pdf"):
            yield Route(
                "lecture",
                ext,
                EXPORTS[ext].replace("Illustrated", "Reading"),
                "Lecture",
                "Shows the transcript alongside any timed screen text and captions stored in the JSON file.",
            )
        return
    if info.kind != "video" or not info.streams("audio") or not info.streams("video"):
        return
    need = next(speech.routes(info, tools)).requires
    if not has_ocr(tools) and not media.text_subtitles(info):
        need = need or "Add an OCR language or use a video with a text subtitle track."
    for ext, title in EXPORTS.items():
        yield Route(
            "lecture",
            ext,
            title,
            "Lecture",
            "Aligns speech with sampled screen text or embedded captions. "
            "Review recognition errors and short-lived slides. No summarization.",
            requires=need,
        )


def fields(info, route, tools):
    if info.kind != "transcript":
        # Reuse the transcription and OCR fields to keep model, trimming and stream validation identical.
        speech_route = replace(
            route, engine="transcribe", target="json" if route.target == "json" else "srt"
        )
        yield from speech.fields(info, speech_route, tools)
        choices = [
            (
                s["index"],
                " · ".join(
                    str(v)
                    for v in (
                        f"#{s['index']} {s['codec']}",
                        s.get("tags", {}).get("language"),
                        s.get("tags", {}).get("title"),
                    )
                    if v
                ),
            )
            for s in media.text_subtitles(info)
        ]
        if choices:
            yield Field(
                "subtitle_stream",
                "Embedded captions",
                choices[0][0],
                choices + ([(-1, "Skip captions")] if has_ocr(tools) else []),
                section="Streams",
            )
        if has_ocr(tools):
            if choices:
                yield Field("screen_text", "Read text from the screen", True, section="Screen text")
            for f in ocr.fields(info, replace(route, engine="screen", target="json"), tools):
                if f.key in {"duration", "start"}:
                    continue
                if f.key == "language":
                    f = replace(f, key="ocr_language", label="Screen language")
                yield replace(f, section="Screen text")
            if route.target == "html":
                yield Field(
                    "illustrate",
                    "Include sample images",
                    True,
                    section="Screen text",
                    hint="Adds a cropped image at each new OCR reading, up to 120 images or 12 MiB.",
                )
        yield Field("absolute_time", "Keep times relative to the original video", True, section="Timing")
    yield from documents.output_fields(route.target)


def embedded(c):
    """Keep captions crossing the start boundary, including sparse tracks."""
    from ..detect import detect

    index = c.settings["subtitle_stream"]
    raw = c.work / "embedded.srt"
    start = c.settings["start"]
    length = media.segment(c)
    stop = start + length if length else float("inf")
    args = [*media.input_args(c), "-map", f"0:{index}", "-c:s", "srt"]
    if length:
        args.extend(["-t", str(stop)])
    media.ff(
        c, args, raw, stop if length else 0, phase(c.report, 0.70, 0.74), "Reading embedded captions"
    )
    if not raw.stat().st_size:
        return []
    result = []
    for cue in captions.read_cues(detect(raw, c.tools)):
        a, b = max(start, cue["start"]), min(stop, cue["end"])
        if b > a:
            result.append({**cue, "start": round(a - start, 3), "end": round(b - start, 3)})
    return result


def acquire(c):
    tracks = {}
    thumbnails = {}
    settings = c.settings
    read_screen = has_ocr(c.tools) and settings.get("screen_text", True)
    subtitle = settings.get("subtitle_stream", -1)
    if not read_screen and subtitle < 0:
        raise Problem(
            "Select embedded captions or enable screen text for a lecture timeline.", "settings"
        )
    if read_screen:
        length = media.segment(c)
        if not length or length / settings["interval"] > 10000:
            raise Problem(
                "Choose a known duration and up to 10,000 screen samples. Adjust length or interval.",
                "settings",
            )
        media.geometry(c)
    spoken = speech.transcribe_cues(replace(c, report=phase(c.report, 0, 0.70)))
    if subtitle >= 0:
        extracted = embedded(c)
        if extracted:
            tracks["captions"] = extracted
        else:
            c.warn("The selected caption track contains no text within this interval.")
    if read_screen:
        total_bytes = 0

        def capture(number, image):
            nonlocal total_bytes
            if len(thumbnails) < 120 and total_bytes < 12 << 20:
                reduced = image.copy()
                reduced.thumbnail((640, 400))
                with io.BytesIO() as buf:
                    reduced.save(buf, format="JPEG", quality=82)
                    total_bytes += buf.tell()
                    if total_bytes <= 12 << 20:
                        thumbnails[number] = base64.b64encode(buf.getvalue()).decode("ascii")
                        return
            c.warn("Preview image limit reached. Remaining readings retain their text and timing.")

        screen = replace(
            c,
            route=replace(c.route, engine="screen", target="json"),
            settings={**settings, "language": settings["ocr_language"]},
            report=phase(c.report, 0.74, 0.96),
        )
        with ExitStack() as stack:
            api, _ = ocr._api(screen, stack)
            readings = ocr.screen_cues(screen, api, capture if settings.get("illustrate") else None)
        if readings:
            tracks["screen"] = readings
        else:
            c.warn("No screen text was recognized. Check the selected crop and language.")
        c.metrics.update(sample_interval=settings["interval"], screen_language=settings["ocr_language"])
    c.metrics.update(
        selection_start=settings["start"],
        time_origin="source" if settings["absolute_time"] else "selection",
    )
    if settings["absolute_time"] and settings["start"]:
        for items in [spoken, *tracks.values()]:
            for cue in items:
                for part in captions.timed_items(cue):
                    for key in ("start", "end"):
                        part[key] = round(part[key] + settings["start"], 6)
    return spoken, tracks, thumbnails


def events(spoken, tracks):
    order = {"screen": 0, "captions": 1, "speech": 2}
    combined = [
        (key, i, cue)
        for key, items in {"speech": spoken, **tracks}.items()
        for i, cue in enumerate(items)
    ]
    return sorted(combined, key=lambda row: (row[2]["start"], order[row[0]]))


def interval(cue):
    return f"{clock_label(cue['start'], True)} – {clock_label(cue['end'], True)}"


def rich_html(c, title, rows, tracks, thumbnails):
    """No scripts, linked media, external resources or raw markup from the source."""
    from ..resources import ASSETS

    css = (ASSETS / "timeline.css").read_text("utf-8")
    screens = sorted((cue["start"], i, cue["end"]) for i, cue in enumerate(tracks.get("screen", [])))
    starts = [event[0] for event in screens]
    with c.output.open("w", encoding="utf-8", newline="\n") as f:
        f.write(
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; '
            "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">"
            f'<title>{escape(title)}</title><style>{css}</style></head><body><main id="top">'
            '<header><div class="kicker">Universal Converter &nbsp; / &nbsp; Lecture timeline</div>'
            f'<h1 dir="auto">{escape(title)}</h1><p>{c.metrics["segments"]} speech segments &nbsp; · &nbsp; '
            f"{c.metrics['screen_readings']} screen readings &nbsp; · &nbsp; {c.metrics['captions']} captions</p>"
            '<p class="note">Speech and screen recognition can contain errors. '
            "Captions come from the selected subtitle track. Times are shown in hours, minutes and seconds.</p></header>"
        )
        for kind, number, cue in rows:
            key = f"{kind}-{number}"
            f.write(
                f'<article id="{key}" data-track="{kind}"><aside>'
                f'<a href="#{key}">{escape(interval(cue))}</a><b>{LABELS[kind]}</b>'
            )
            if kind == "speech" and screens:
                idx = bisect_right(starts, cue["start"]) - 1
                if idx >= 0 and screens[idx][2] > cue["start"]:
                    f.write(f'<a class="jump" href="#screen-{screens[idx][1]}">View screen</a>')
            f.write("</aside><section>")
            if kind == "screen" and number in thumbnails:
                f.write(
                    f'<img loading="lazy" alt="Screen at {interval(cue)}" '
                    f'src="data:image/jpeg;base64,{thumbnails[number]}">'
                )
            if cue.get("speaker"):
                f.write(f'<strong dir="auto">{escape(cue["speaker"])}</strong>')
            f.write(f'<div dir="auto">{escape(cue["text"])}</div>')
            if "confidence" in cue:
                f.write(f"<small>Recognition confidence {cue['confidence']:.0%}</small>")
            f.write("</section></article>\n")
        f.write('<footer><a href="#top">Back to top</a></footer></main></body></html>')


def execute(c: Context):
    if c.info.kind == "transcript":
        data = captions.package(c.info)
        spoken, tracks, thumbnails = data["segments"], data.get("tracks", {}), {}
    else:
        spoken, tracks, thumbnails = acquire(c)
    c.report(0.97, "Aligning speech, screen text and captions")
    rows = events(spoken, tracks)
    c.metrics.update(
        events=len(rows),
        segments=len(spoken),
        screen_readings=len(tracks.get("screen", [])),
        captions=len(tracks.get("captions", [])),
        illustrations=len(thumbnails),
    )
    title = c.settings.get("title") or c.src.stem
    if c.target == "json":
        captions.write_cues(c, spoken, tracks=tracks)
    elif c.target == "html":
        rich_html(c, title, rows, tracks, thumbnails)
    elif c.target == "docx":
        from docx import Document

        doc = Document()
        doc.add_heading(title, 0)
        for kind, _, cue in rows:
            p = doc.add_paragraph()
            p.paragraph_format.keep_with_next = True
            p.add_run(LABELS[kind] + "   ").bold = True
            p.add_run(interval(cue)).italic = True
            doc.add_paragraph(captions.labeled(cue))
        doc.save(c.output)
    elif c.target == "pdf":
        body = []
        for kind, _, cue in rows:
            text = escape(captions.labeled(cue)).replace("\n", "<br>")
            body.append(
                f'<p style="color:#186555"><b>{LABELS[kind]}</b> &nbsp; {interval(cue)}</p><p>{text}</p>'
            )
        documents.render_pdf(c.output, "".join(body), {**c.settings, "title": title})
