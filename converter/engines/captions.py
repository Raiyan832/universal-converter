"""Timed text is shared by subtitle conversion, speech recognition and video OCR."""

from __future__ import annotations

import csv
import json
import re

from ..domain import Field, Problem, Route, clock_label
from . import documents

ENGINES = {"captions"}
TIMED = {
    "srt": "SubRip",
    "vtt": "WebVTT",
    "ass": "Advanced SubStation Alpha",
    "ssa": "SubStation Alpha",
    "ttml": "Timed Text",
    "sbv": "YouTube captions",
    "lrc": "Timed lyrics",
    "smi": "SAMI",
    "sub": "MicroDVD",
    "mpl2": "MPL2",
    "stl": "EBU STL · broadcast subtitles",
    "scc": "Scenarist SCC · CC1",
}
EXPORTS = {
    "txt": "Plain text",
    "docx": "Word document",
    "pdf": "PDF",
    "md": "Markdown",
    "json": "Editable transcript",
    "csv": "Timed rows",
    **TIMED,
}
FORMATS = {"sub": "microdvd", "smi": "sami", "dfxp": "ttml"}
SCHEMA = "universal-transcript/1"
REVIEW_SCORE = 0.60


def uncertain_words(cue):
    """Low model scores are review hints, never a reason to change recognized text."""
    return [word for word in cue.get("words", []) if word.get("probability", 1) < REVIEW_SCORE]


def review_reason(cue):
    reasons = []
    if gaps := cue.get("speech_gaps"):
        gap = gaps[0]
        where = f" on channel {gap['channel']}" if "channel" in gap else ""
        more = f" and {len(gaps) - 1} more" if len(gaps) > 1 else ""
        reasons.append(f"Possible missed speech{where} at {clock_label(gap['start'], True)}{more}")
    if cue.get("rechecked"):
        reasons.append("Speech added on a second pass")
    if cue.get("unreadable"):
        reasons.append("OCR could not read this picture")
    if cue.get("estimated_end") or cue.get("estimated_stop"):
        reasons.append("Estimated end time")
    words = sorted(uncertain_words(cue), key=lambda w: w["probability"])
    if words:
        selected = []
        for w in words[:3]:
            text = " ".join(w.get("text", w.get("word", "")).split())
            if len(text) > 30:
                text = text[:29] + "…"
            selected.append(f"“{text}” ({w['probability']:.0%})")
        extra = f" and {len(words) - 3} more" if len(words) > 3 else ""
        reasons.append(f"Check {', '.join(selected)}{extra}")
    elif not cue.get("unreadable") and cue.get("confidence", 1) < REVIEW_SCORE:
        reasons.append(f"Low recognition score ({cue['confidence']:.0%})")
    return "  ·  ".join(reasons)


def routes(info, tools):
    if info.kind not in ("subtitle", "transcript"):
        return
    for ext, name in EXPORTS.items():
        note = (
            "Cue timings and text are retained where supported. Styling, positioning and tags may change."
            if ext in TIMED
            else "JSON retains word times and confidence when available."
        )
        if ext == "stl":
            note = "Binary EBU exchange. Rounds times to frames. Requires one supported character table and lines of up to 99 characters."
        if ext == "scc":
            note = "CC1 pop-on at 29.97 fps. Each caption needs loading time, supported characters and up to 32 characters per line."
        yield Route("captions", ext, name, "Subtitles" if ext in TIMED else "Transcript", note)


def export_fields(target, source_fps=25):
    if target == "scc":
        from .scc import fields as scc_fields

        yield from scc_fields()
    if target == "stl":
        from .ebu import fields as stl_fields

        yield from stl_fields(source_fps)
    if target in ("txt", "docx", "md", "pdf"):
        yield Field("timestamps", "Include segment timestamps", False, section="Transcript")
        yield from documents.output_fields(target)
    if target == "sub":
        yield Field("sub_fps", "Subtitle frame rate", 25.0, bounds=(1, 240), section="Transcript")


def fields(info, route, tools):
    yield from documents.input_fields(info)
    yield Field("offset", "Timing shift (seconds)", 0.0, bounds=(-86400, 86400), section="Timing")
    yield Field("scale", "Time multiplier", 1.0, bounds=(0.01, 100), section="Timing")
    if info.fmt == "sub":
        yield Field("read_fps", "Source frame rate", 25.0, bounds=(1, 240), section="Timing")
    yield from export_fields(route.target, info.details["fps"] if info.fmt == "stl" else 25)


def seconds(value):
    parts = value.replace(",", ".").split(":")
    return sum(float(x) * 60**i for i, x in enumerate(reversed(parts)))


def validate(cues):
    if not isinstance(cues, list) or not cues:
        raise Problem("No readable timed text was found.", "empty")

    def valid_time(value):
        return type(value) in (int, float) and 0 <= value < 1e9

    def valid_rate(value):
        return type(value) in (int, float) and 0 <= value <= 1

    for i, cue in enumerate(cues):
        if not isinstance(cue, dict) or not isinstance(cue.get("text"), str):
            raise Problem(f"Missing text at cue {i + 1}.", "invalid")
        for key in ("start", "end"):
            value = cue.get(key)
            if not valid_time(value):
                raise Problem(f"Invalid time at cue {i + 1}.", "invalid")
        if cue["end"] <= cue["start"]:
            raise Problem(f"Cue {i + 1} must end after it starts. Check timing.", "settings")
        if not isinstance(cue.get("speaker", ""), str):
            raise Problem("Expected a text label for the speaker.", "invalid")
        if type(cue.get("rechecked", False)) is not bool:
            raise Problem(f"Invalid recognition pass at cue {i + 1}.", "invalid")
        gaps = cue.get("speech_gaps", [])
        if not isinstance(gaps, list) or any(
            not isinstance(gap, dict)
            or not valid_time(gap.get("start"))
            or not valid_time(gap.get("end"))
            or gap["end"] <= gap["start"]
            or type(gap.get("channel", 1)) is not int
            or not 1 <= gap.get("channel", 1) <= 16
            for gap in gaps
        ):
            raise Problem(f"Invalid speech gap at cue {i + 1}.", "invalid")
        for key in ("confidence", "no_speech_probability"):
            if key in cue and not valid_rate(cue[key]):
                raise Problem(f"Invalid confidence at cue {i + 1}.", "invalid")
        if not isinstance(cue.get("words", []), list):
            raise Problem(f"Invalid word list at cue {i + 1}.", "invalid")
        for word in cue.get("words", []):
            if (
                not isinstance(word, dict)
                or not isinstance(word.get("text", word.get("word")), str)
                or not isinstance(word.get("speaker", ""), str)
                or not valid_time(word.get("start"))
                or not valid_time(word.get("end"))
                or word["end"] < word["start"]
                or ("probability" in word and not valid_rate(word["probability"]))
            ):
                raise Problem(f"Invalid word or word timing at cue {i + 1}.", "invalid")


def validate_package(doc):
    if (
        not isinstance(doc, dict)
        or doc.get("schema") != SCHEMA
        or not isinstance(doc.get("metadata", {}), dict)
    ):
        raise Problem("Invalid transcript JSON.", "invalid")
    validate(doc.get("segments"))
    tracks = doc.get("tracks", {})
    if not isinstance(tracks, dict) or set(tracks) - {"screen", "captions"}:
        raise Problem("Unrecognized supporting transcript track.", "feature")
    for track in tracks.values():
        validate(track)
    try:
        json.dumps(doc, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise Problem("Invalid transcript metadata or Unicode.", "invalid") from exc


def package(info, options=None):
    if info.kind != "transcript":
        return {"schema": SCHEMA, "metadata": {}, "segments": read_cues(info, options)}
    doc = json.loads(documents.read_string(info, options or {}))
    validate_package(doc)
    return doc


def read_cues(info, options=None):
    import pysubs2

    options = options or {}
    if info.kind == "transcript":
        return package(info, options)["segments"]
    if info.fmt == "stl":
        from .ebu import read

        cues = read(info.file, relative=options.get("programme_time", True))
        validate(cues)
        return cues
    text = documents.read_string(info, options)
    cues = []
    if info.fmt == "scc":
        from .scc import read

        cues = read(text, options)
    elif info.fmt == "lrc":
        for line in text.splitlines():
            for time in re.findall(r"\[(\d+:\d\d(?:\.\d+)?)\]", line):
                cues.append(dict(start=seconds(time), text=line.rsplit("]", 1)[-1].strip()))
        cues.sort(key=lambda x: x["start"])
        for i, cue in enumerate(cues):
            cue["end"] = cues[i + 1]["start"] if i + 1 < len(cues) else cue["start"] + 3
    elif info.fmt == "sbv":
        for block in re.split(r"\n\s*\n", text.strip()):
            stamp, _, body = block.partition("\n")
            a, b = stamp.split(",")
            cues.append(dict(start=seconds(a), end=seconds(b), text=body.strip()))
    else:
        if info.fmt in {"ttml", "dfxp"}:
            from defusedxml import ElementTree

            ElementTree.fromstring(text, forbid_dtd=True)
        fps = options.get("read_fps", 25)
        if info.fmt == "sub" and re.match(r"^\s*\{1\}\{1\}\d+(?:\.\d+)?\s", text):
            fps = None
        subs = pysubs2.SSAFile.from_string(text, format_=FORMATS.get(info.fmt, info.fmt), fps=fps)
        cues = [
            dict(start=s.start / 1000, end=s.end / 1000, text=s.plaintext, speaker=s.name or "")
            for s in subs
            if not s.is_comment and s.plaintext.strip()
        ]
    validate(cues)
    return cues


def labeled(cue):
    return (f"{cue['speaker']}: " if cue.get("speaker") else "") + cue["text"].strip()


def safe_csv(value):
    """Prevent spreadsheet apps from interpreting untrusted text as formulae."""
    if isinstance(value, str) and (
        value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\r", "\t", "\n"))
    ):
        return "'" + value
    return value


def write_cues(c, cues, *, metadata=None, tracks=None):
    import pysubs2

    validate(cues)
    ext = c.target
    c.metrics["segments"] = len(cues)
    if tracks and ext != "json":
        c.warn(
            "This format contains the main transcript only. Use JSON or the lecture export for supporting tracks."
        )
    if any(cue.get("estimated_end") for cue in cues):
        c.warn(
            "The final caption was left on screen. Its end was estimated three seconds after the last transmission."
        )
    if ext == "scc":
        from .scc import write

        write(c, cues, labeled)
    elif ext == "stl":
        from .ebu import write

        write(c, cues, labeled)
    elif ext == "json":
        doc = {"schema": SCHEMA, "metadata": {**(metadata or {}), **c.metrics}, "segments": cues}
        if tracks:
            doc["tracks"] = tracks
        validate_package(doc)
        c.output.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
        )
    elif ext == "csv":
        with c.output.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["start_s", "end_s", "speaker", "text", "confidence"])
            for cue in cues:
                writer.writerow(
                    [safe_csv(cue.get(k, "")) for k in ("start", "end", "speaker", "text", "confidence")]
                )
    elif ext in {"txt", "md", "pdf", "docx"}:
        lines = [
            (f"[{clock_label(s['start'], True)}] " if c.settings.get("timestamps") else "") + labeled(s)
            for s in cues
        ]
        documents.write_text(c, "\n".join(lines))
    elif ext == "sbv":
        c.output.write_text(
            "\n\n".join(
                f"{clock_label(s['start'], True)},{clock_label(s['end'], True)}\n{labeled(s)}"
                for s in cues
            ),
            encoding="utf-8",
        )
    elif ext == "smi":
        import html

        lines = ["<SAMI>", "<HEAD><TITLE>Captions</TITLE></HEAD>", "<BODY>"]
        for cue in cues:
            body = html.escape(labeled(cue)).replace("\n", "<br>")
            lines.append(f"<SYNC Start={round(cue['start'] * 1000)}><P Class=CC>{body}")
            lines.append(f"<SYNC Start={round(cue['end'] * 1000)}><P Class=CC>&nbsp;")
        c.output.write_text("\n".join([*lines, "</BODY>", "</SAMI>"]), encoding="utf-8")
    elif ext == "lrc":

        def lyric(cue):
            mins, rest = divmod(round(cue["start"] * 100), 6000)
            return f"[{mins:02}:{rest / 100:05.2f}]{labeled(cue)}"

        c.output.write_text("\n".join(map(lyric, cues)), encoding="utf-8")
        c.warn("LRC stores start times only.")
    else:
        output = pysubs2.SSAFile()
        for seg in cues:
            e = pysubs2.SSAEvent(start=round(seg["start"] * 1000), end=round(seg["end"] * 1000))
            e.plaintext = labeled(seg)
            output.append(e)
        output.save(
            str(c.output),
            encoding="utf-8",
            format_=FORMATS.get(ext, ext),
            fps=c.settings.get("sub_fps", 25),
        )


def timed_items(cue):
    yield cue
    yield from cue.get("words", [])
    yield from cue.get("speech_gaps", [])


def execute(c):
    from itertools import chain

    doc = package(c.info, c.settings)
    cues = doc["segments"]
    tracks = doc.get("tracks", {})
    for cue in chain(cues, *(tracks.values() if c.target == "json" else [])):
        for item in timed_items(cue):
            for key in ("start", "end"):
                item[key] = round(item[key] * c.settings["scale"] + c.settings["offset"], 4)
                if item[key] < 0:
                    raise Problem(
                        "Timing shift moves a cue before zero. Reduce the negative shift.", "settings"
                    )
    write_cues(c, cues, metadata=doc.get("metadata"), tracks=tracks)
