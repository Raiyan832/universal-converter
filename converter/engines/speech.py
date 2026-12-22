"""Offline speech, narration and bounded Whisper inference."""

from __future__ import annotations

import asyncio
import html
import io
import os
import re
import wave
from dataclasses import dataclass
from pathlib import Path

from ..domain import Context, Field, Problem, Route, clock_label, phase
from ..resources import verified_model
from . import captions, documents, media, phrasing, speech_gaps

ENGINES = {"transcribe", "narrate", "narrated-video"}

# ISO short codes accepted by the multilingual Whisper tokenizer.
LANG = (
    "en zh de es ru ko fr ja pt tr pl ca nl ar sv it id hi fi vi he uk el ms cs ro da hu ta no th "
    "ur hr bg lt la mi ml cy sk te fa lv bn sr az sl kn et mk br eu is hy ne mn bs kk sq sw gl mr "
    "pa si km sn yo so af oc ka be tg sd gu am yi lo uz fo ht ps tk nn mt sa lb my bo tl mg as tt "
    "haw ln ha ba jw su yue"
).split()


def routes(info, tools):
    if info.kind in ("audio", "video") and info.streams("audio"):
        need = ""
        if not tools.get("faster_whisper") or not tools.get("ffmpeg"):
            need = "Install faster-whisper and FFmpeg for local transcription."
        elif not tools["models"]["whisper"]:
            need = "Install a Whisper model from Engines first."
        for ext, name in captions.EXPORTS.items():
            yield Route(
                "transcribe",
                ext,
                name,
                "Transcribe",
                "Local speech recognition can mishear, omit or invent words. Review before sharing.",
                requires=need,
            )
    if documents.readable(info, tools) or info.kind in ("subtitle", "transcript"):
        need = (
            ""
            if tools["voices"]
            else "No Windows speech voices found. Add a speech voice in Windows Settings."
        )
        for ext in ("wav", "mp3", "m4a", "m4b", "flac", "ogg", "opus", "aiff"):
            if ext == "wav" or ext in media.audio_targets(tools):
                yield Route(
                    "narrate",
                    ext,
                    ext.upper() + " · spoken audio",
                    "Narrate",
                    "Speaks the extracted text using an installed local voice.",
                    requires=need,
                )
        if "mp4" in media.video_targets(tools):
            yield Route(
                "narrated-video",
                "mp4",
                "MP4 · narrated slides",
                "Narrate",
                "Generates simple text slides and synchronizes them with the selected voice.",
                requires=need,
            )


def fields(info, route, tools):
    if route.engine == "transcribe":
        models = list(tools["models"]["whisper"]) or ["base"]
        yield Field(
            "model",
            "Whisper model",
            "base" if "base" in models else models[0],
            [(m, m.capitalize()) for m in models],
            section="Recognition",
        )
        yield Field(
            "language",
            "Spoken language",
            "",
            [("", "Detect automatically")] + [(code, code.upper()) for code in LANG],
            hint="ISO language code",
            section="Recognition",
        )
        yield Field(
            "task",
            "Mode",
            "transcribe",
            [("transcribe", "Original language"), ("translate", "Translate to English")],
            section="Recognition",
        )
        yield Field(
            "device",
            "Processing",
            "auto",
            [
                ("auto", "NVIDIA if available, then CPU"),
                ("cpu", "CPU · INT8"),
                ("cuda", "NVIDIA · FP16"),
                ("cuda-int8", "NVIDIA · INT8 + FP16"),
            ],
            section="Recognition",
        )
        yield Field("vad", "Detect speech and skip silence", True, section="Recognition")
        yield Field(
            "gap_mode",
            "Possible missed speech",
            "review",
            [
                ("review", "Flag for review"),
                ("retry", "Retry gaps and include new speech"),
                ("off", "Skip the extra check"),
            ],
            section="Recognition",
            hint="Checks for voice without matching text. Retry can add mistakes. Review the marked cues in JSON.",
        )
        if route.target == "json":
            yield Field("words", "Include word timing and probabilities", True, section="Recognition")
        yield Field(
            "beam",
            "Beam size",
            5,
            bounds=(1, 10),
            section="Recognition",
            hint="Larger searches take longer",
        )
        yield Field(
            "prompt",
            "Context prompt",
            "",
            hint="Optional names and context, in the spoken language",
            section="Recognition",
        )
        yield Field(
            "vocabulary",
            "Vocabulary hints",
            "",
            hint="Names or terms, separated by commas",
            section="Recognition",
        )
        yield Field(
            "segment_mode",
            "Text grouping",
            "subtitles" if route.target == "scc" else "original",
            [
                ("original", "Keep recognition segments"),
                ("paragraphs", "Group into reading paragraphs"),
                ("subtitles", "Timed subtitle lines"),
            ],
            section="Phrasing",
            hint="Changes line breaks and timing only. Speech recognition cannot guarantee verbatim accuracy.",
        )
        yield Field(
            "line_length",
            "Characters per line",
            32 if route.target == "scc" else 42,
            bounds=(8, 120),
            section="Phrasing",
            hint="Timed subtitle lines only. Keeps individual words intact.",
        )
        yield Field(
            "cue_length",
            "Cue duration (seconds)",
            6.0,
            bounds=(0.5, 30),
            section="Phrasing",
            hint="Target maximum for timed subtitle lines. Up to two lines per cue.",
        )
        yield Field("denoise", "Reduce steady background noise", False, section="Audio")
        if "diarization" in tools["models"].get("neural", {}):
            yield Field(
                "diarize",
                "Estimate speaker labels",
                False,
                hint="Assigns the most likely speaker for each cue. Maximum two hours.",
                section="Speakers",
            )
            yield Field(
                "speakers",
                "Expected speaker count",
                0,
                bounds=(0, 32),
                hint="0 for automatic clustering. Only used with speaker labels.",
                section="Speakers",
            )
            yield Field(
                "speaker_words",
                "Split cues at estimated speaker changes",
                False,
                hint="Uses word timing. Requires speaker labels.",
                section="Speakers",
            )
        yield from media.stream_field(info, "audio")
        if any(x.get("channels", 0) >= 2 for x in info.streams("audio")):
            yield Field(
                "by_channel",
                "Label separate microphone channels",
                False,
                hint="For one speaker per channel. Music and stereo mixes may duplicate speech.",
                section="Audio",
            )
        yield from media.time_fields()
        if route.target == "scc":
            yield Field(
                "scc_delay",
                "Programme offset (seconds)",
                0.0,
                bounds=(0, 86399),
                section="Broadcast",
                hint="Shift caption times to match a later programme start. SCC needs loading time before the first cue.",
            )
        yield from captions.export_fields(route.target)
    else:
        vs = tools["voices"] or [{"id": "", "name": "Unavailable", "language": ""}]
        yield Field(
            "voice",
            "Voice",
            vs[0]["id"],
            [(v["id"], f"{v['name']} · {v['language']}") for v in vs],
            section="Voice",
        )
        yield Field("rate", "Speed", 1.0, bounds=(0.5, 2.0), section="Voice")
        yield Field("pause", "Paragraph pause (ms)", 350, bounds=(0, 8000), section="Voice")
        yield Field(
            "pronounce", "Pronunciation rules", "", hint="NASA=nah suh | SQL=sequel", section="Voice"
        )
        yield from documents.input_fields(info)
        if route.engine == "narrated-video":
            yield Field(
                "slide_theme",
                "Slide appearance",
                "dark",
                [("dark", "Midnight"), ("light", "Paper")],
                section="Slides",
            )
            if "mov_text" in tools.get("encoders", []):
                yield Field(
                    "embed_captions",
                    "Include a selectable subtitle track",
                    False,
                    section="Slides",
                    hint="Captions follow the original text, before pronunciation rules.",
                )
            yield from media.video_fields(tools, "mp4")
        elif route.target != "wav":
            if route.target == "m4b":
                yield Field(
                    "chapters",
                    "Chapter markers",
                    "headings",
                    [
                        ("headings", "Chapter and section labels"),
                        ("paragraphs", "Every paragraph"),
                        ("ten", "About every 10 minutes"),
                        ("none", "None"),
                    ],
                    section="Audiobook",
                    hint="Recognizes labels such as Chapter 1 and Part II on separate lines.",
                )
                yield Field("title", "Book title", "", section="Audiobook")
                yield Field("artist", "Author", "", section="Audiobook")
            yield from media.audio_fields(tools, route.target)


def speech_chunks(text, limit, rules=""):
    replacements = []
    for pair in rules.split("|"):
        if pair.strip():
            source, sep, replacement = pair.partition("=")
            if not sep or not source.strip() or not replacement.strip():
                raise Problem("Use word=pronunciation and separate rules with |.", "settings")
            replacements.append((source.strip(), replacement.strip()))
    for paragraph in re.finditer(r"[^\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+", text):
        line = paragraph[0].strip()
        if not line:
            continue
        pos = 0
        while pos < len(line):
            end = min(len(line), pos + limit)
            if end < len(line) and not line[end].isspace():
                section = line[pos:end]
                preferred = [m.end() for m in re.finditer(r"[.?!]\s+|[。！？]", section)]
                spaces = [m.end() for m in re.finditer(r"\s+", section)]
                if preferred and preferred[-1] >= limit // 3:
                    end = pos + preferred[-1]
                elif spaces:
                    end = pos + spaces[-1]
            raw = line[pos:end].strip()
            pos = end
            while pos < len(line) and line[pos].isspace():
                pos += 1
            spoken = raw
            for original, new in replacements:
                spoken = re.sub(
                    r"(?<!\w)" + re.escape(original) + r"(?!\w)", lambda _, value=new: value, spoken
                )
                if len(spoken) > limit * 4:
                    raise Problem("Pronunciation rules expand the text too much.", "limit")
            if spoken:
                yield raw, spoken, pos == len(line)


@dataclass(frozen=True, slots=True)
class Passage:
    text: str
    start: float
    end: float
    paragraph_end: bool


async def synthesize(c: Context, text: str, file: Path, video=False):
    from winrt.windows.media.speechsynthesis import SpeechSynthesizer
    from winrt.windows.storage.streams import Buffer, InputStreamOptions

    speaker = SpeechSynthesizer()
    voice = next((v for v in SpeechSynthesizer.all_voices if v.id == c.settings["voice"]), None)
    if voice is None:
        raise Problem("Selected voice is unavailable. Refresh Engines and select another.", "dependency")
    speaker.voice = voice
    speaker.options.speaking_rate = c.settings["rate"]
    samples = 0
    sequence = []
    chars = 0
    try:
        with wave.open(str(file), "wb") as out:
            chunks = speech_chunks(text, 190 if video else 2000, c.settings["pronounce"])
            for n, (raw, phrase, pause) in enumerate(chunks):
                # Plain text API, never treat input as SSML.
                stream = await speaker.synthesize_text_to_stream_async(phrase)
                try:
                    data = await stream.read_async(
                        Buffer(stream.size), stream.size, InputStreamOptions.NONE
                    )
                    with wave.open(io.BytesIO(bytes(data))) as part:
                        params = part.getnchannels(), part.getsampwidth(), part.getframerate()
                        if n == 0:
                            channels, width, rate = params
                            out.setparams((channels, width, rate, 0, "NONE", "not compressed"))
                        elif params != (channels, width, rate):
                            raise Problem("Speech engine changed audio format during synthesis.", "codec")
                        frames = part.getnframes()
                        silence = round(rate * c.settings["pause"] / 1000) if pause else 0
                        if (samples + frames + silence) * width * channels >= (1 << 32) - 64:
                            raise Problem("Narration exceeds WAV capacity. Split it by chapter.", "limit")
                        out.writeframesraw(part.readframes(frames))
                        out.writeframesraw(b"\0" * silence * width * channels)
                        samples += frames + silence
                        if video:
                            render_card(
                                raw, c.work / f"card{n:06d}.png", n + 1, c.settings["slide_theme"]
                            )
                        if video or c.target == "m4b":
                            sequence.append(
                                Passage(raw, (samples - frames - silence) / rate, samples / rate, pause)
                            )
                finally:
                    stream.close()
                chars += len(raw)
                c.report(0.1 + 0.67 * chars / len(text), f"Narrating passage {n + 1}")
    finally:
        speaker.close()
    duration = samples / rate
    c.metrics.update(voice=voice.display_name, narration_seconds=round(duration, 3))
    return duration, sequence


def render_card(text, path, n, theme="dark"):
    """Shape bidirectional text and wrap it within a measured 16:9 safe area."""
    if os.name == "nt":
        os.environ["QT_QPA_PLATFORM"] = "windows"
    else:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QTextDocument, QTextOption

    app = QGuiApplication.instance() or QGuiApplication(["Universal Converter"])
    bg, fg, accent, line = (
        ("#102336", "#F6FAFE", "#62DAC6", "#355266")
        if theme == "dark"
        else ("#F8F9F6", "#172638", "#097564", "#CEDAD8")
    )
    doc = QTextDocument()
    doc.setDocumentMargin(0)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    option.setTextDirection(Qt.LayoutDirection.LayoutDirectionAuto)
    doc.setDefaultTextOption(option)
    font = QFont(app.font())
    font.setFamily("Segoe UI" if os.name == "nt" else "sans-serif")
    doc.setPlainText(text)
    doc.setTextWidth(1088)
    for size in range(54, 21, -2):
        font.setPixelSize(size)
        doc.setDefaultFont(font)
        if doc.size().height() <= 478 and doc.idealWidth() <= 1090:
            break
    else:
        raise Problem("A passage does not fit on the slide. Insert paragraph breaks and retry.", "limit")
    image = QImage(1280, 720, QImage.Format.Format_RGB32)
    image.fill(QColor(bg))
    painter = QPainter(image)
    try:
        from PySide6.QtGui import QAbstractTextDocumentLayout, QPalette

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(accent))
        painter.drawRoundedRect(QRectF(96, 78, 58, 7), 3, 3)
        painter.fillRect(QRectF(96, 628, 1003, 2), QColor(line))
        painter.setPen(QColor(accent))
        font.setPixelSize(23)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.drawText(
            QRectF(1104, 601, 80, 52),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"{n:02d}",
        )
        painter.translate(96, 350 - doc.size().height() / 2)
        context = QAbstractTextDocumentLayout.PaintContext()
        context.palette.setColor(QPalette.ColorRole.Text, QColor(fg))
        doc.documentLayout().draw(painter, context)
    finally:
        painter.end()
    if not image.save(str(path), "PNG"):
        raise Problem("Could not save the slide. Check temporary storage.", "disk")


CHAPTER = re.compile(
    r"^(?:(?:chapter|part|section|book|lesson|unit|act|capítulo|chapitre|kapitel|parte|глава|الفصل)"
    r"\b|第[^\s]{1,12}[章節节部回])",
    re.IGNORECASE,
)


def chapter_file(c, sequence):
    mode = c.settings["chapters"]
    if mode == "none" or not sequence:
        return None
    starts = []
    paragraph = True
    for item in sequence:
        heading = bool(paragraph and CHAPTER.match(item.text.lstrip("# ")))
        if (
            not starts
            or (mode == "headings" and heading)
            or (mode == "paragraphs" and paragraph)
            or (mode == "ten" and item.start - starts[-1][0] >= 600)
        ):
            name = item.text if heading or mode == "paragraphs" else f"Section {len(starts) + 1}"
            name = " ".join(name.split())[:100]
            starts.append((item.start, name))
        paragraph = item.paragraph_end
    if mode == "headings" and len(starts) == 1 and not CHAPTER.match(starts[0][1]):
        c.warn(
            "No chapter labels were detected. Select paragraph or time-based markers to divide this book."
        )
        return None
    output = c.work / "chapters.ffmeta"
    with output.open("w", encoding="utf-8", newline="\n") as f:
        f.write(";FFMETADATA1\n")
        for i, (begin, name) in enumerate(starts):
            end = starts[i + 1][0] if i + 1 < len(starts) else sequence[-1].end
            name = re.sub(r"([\\;#=])", r"\\\1", name)
            f.write(
                f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(begin * 1000)}\nEND={round(end * 1000)}\ntitle={name}\n"
            )
    c.metrics["narrated_chapters"] = len(starts)
    return output


def subtitle_file(c, sequence):
    output = c.work / "narration.srt"

    def stamp(t):
        return clock_label(t, True).replace(".", ",")

    with output.open("w", encoding="utf-8", newline="\n") as f:
        for i, item in enumerate(sequence, 1):
            text = html.escape(item.text, quote=False)
            f.write(f"{i}\n{stamp(item.start)} --> {stamp(item.end)}\n{text}\n\n")
    c.metrics["slide_captions"] = len(sequence)
    return output


def narrate(c):
    text = documents.extract_text(c)
    video = c.route.engine == "narrated-video"
    file = c.work / "speech.wav" if c.target != "wav" else c.output
    if c.settings["voice"].startswith("kokoro-"):
        from ..neural import speak

        duration, sequence = speak(c, text, file, video)
    else:
        duration, sequence = asyncio.run(synthesize(c, text, file, video))
    if duration <= 0:
        raise Problem("The voice produced no audio. Try a different language or voice.", "empty")
    if video:
        lines = [
            f"file card{i:06d}.png\nduration {part.end - part.start:.6f}"
            for i, part in enumerate(sequence)
        ]
        lines.append(f"file card{len(sequence) - 1:06d}.png")
        # This manifest contains exclusively generated numeric frame names.
        (c.work / "slides.txt").write_text("\n".join(lines), encoding="ascii")
        args = [
            "-protocol_whitelist",
            "file",
            "-f",
            "concat",
            "-safe",
            "1",
            "-i",
            "slides.txt",
            *media.input_args(c, file),
        ]
        if c.settings.get("embed_captions"):
            args.extend(["-protocol_whitelist", "file", "-f", "srt", "-i", subtitle_file(c, sequence)])
        # The exact audio sample count bounds all streams. -shortest truncates
        # the last sparse mov_text packet when video ends between two frames.
        args.extend(["-map", "0:v", "-map", "1:a", "-vf", "fps=25", "-t", str(duration)])
        if c.settings.get("embed_captions"):
            args.extend(["-map", "2:s", "-c:s", "mov_text", "-disposition:s:0", "0"])
        media.finalize_video(c, args, duration, True, phase(c.report, 0.78, 1))
    elif c.target != "wav":
        markers = chapter_file(c, sequence) if c.target == "m4b" else None
        media.encode_audio(c, file, duration, phase(c.report, 0.78, 1), markers)


def audio_windows(path, chunk_seconds=600):
    """Read mono 16 kHz samples incrementally. Prefer a quiet seam; discard no audio."""
    import numpy as np

    total = path.stat().st_size // 2
    pos = 0
    with path.open("rb") as f:
        while pos < total:
            size = min(total - pos, chunk_seconds * 16000)
            f.seek(pos * 2)
            samples = np.fromfile(f, dtype="<i2", count=size).astype("float32") / 32768.0
            if len(samples) != size:
                raise Problem("Incomplete intermediate audio.", "corrupt")
            if pos + size < total and size >= 160000:
                energy = np.mean(samples[-80000:].reshape(-1, 800) ** 2, axis=1)
                size -= 80000 - int(energy.argmin()) * 800 - 400
            yield pos / 16000, samples[:size], total / 16000
            pos += size


def timed_cue(part, offset, limit, channel):
    """Bound cue and word times to the actual samples given to this pass."""

    def position(value):
        return round(min(limit, max(offset, offset + float(value))), 3)

    a, b = position(part.start), position(part.end)
    if not part.text.strip() or a >= b:
        return None
    cue = dict(
        start=a,
        end=b,
        text=part.text.strip(),
        avg_logprob=round(float(part.avg_logprob), 4),
        no_speech_probability=round(float(part.no_speech_prob), 4),
    )
    if channel:
        cue["speaker"] = f"Channel {channel}"
    if part.words:
        cue["words"] = [
            dict(
                start=position(w.start),
                end=position(w.end),
                text=w.word,
                probability=round(float(w.probability), 4),
            )
            for w in part.words
        ]
        cue["confidence"] = round(sum(float(w.probability) for w in part.words) / len(part.words), 4)
    return cue


def retry_gap(model, samples, offset, gap, language, settings, channel):
    """Decode just this interval without adjacent text or another silence filter."""
    left = max(0, round((gap["start"] - offset) * speech_gaps.RATE))
    right = min(len(samples), round((gap["end"] - offset) * speech_gaps.RATE))
    parts, _ = model.transcribe(
        samples[left:right],
        language=language,
        task=settings["task"],
        beam_size=settings["beam"],
        hotwords=settings["vocabulary"] or None,
        word_timestamps=True,
        vad_filter=False,
        condition_on_previous_text=False,
    )
    extra = [cue for part in parts if (cue := timed_cue(part, gap["start"], gap["end"], channel))]
    if not speech_gaps.usable(extra, gap):
        return []
    for cue in extra:
        cue["rechecked"] = True
    return extra


def recognize(c, files, model_path, device):
    import numpy as np
    from faster_whisper import WhisperModel

    gpu = device.startswith("cuda")
    precision = {"cpu": "int8", "cuda": "float16", "cuda-int8": "int8_float16"}[device]
    c.report(0.15, f"Loading Whisper on {'NVIDIA' if gpu else 'CPU'}")
    model = WhisperModel(
        str(model_path),
        device="cuda" if gpu else "cpu",
        compute_type=precision,
        cpu_threads=c.threads,
        num_workers=1,
        local_files_only=True,
    )
    s = c.settings
    cues, languages, gaps = [], [], []
    recovered = 0
    mode = s.get("gap_mode", "review")
    c.metrics.update(device=device, precision=precision, model=s["model"], task=s["task"])
    for track, file in enumerate(files):
        channel = track + 1 if len(files) > 1 else None
        for offset, samples, duration in audio_windows(file):
            # Very short silence clips can cause Whisper to hallucinate arbitrary text.
            if not np.any(samples):
                continue
            word_times = (
                s.get("words", False) or s["segment_mode"] == "subtitles" or s.get("speaker_words", False)
            )
            parts, meta = model.transcribe(
                samples,
                language=s["language"] or None,
                task=s["task"],
                beam_size=s["beam"],
                initial_prompt=s["prompt"] or None,
                hotwords=s["vocabulary"] or None,
                word_timestamps=word_times,
                vad_filter=s["vad"],
                condition_on_previous_text=True,
            )
            languages.append(
                {"code": meta.language, "probability": round(float(meta.language_probability), 4)}
            )
            limit = offset + len(samples) / speech_gaps.RATE
            window = []
            for part in parts:
                cue = timed_cue(part, offset, limit, channel)
                if not cue:
                    continue
                window.append(cue)
                b = cue["end"]
                c.report(
                    0.16 + (0.65 if s.get("diarize") else 0.79) * ((track + b / duration) / len(files)),
                    f"Recognizing speech  ·  {b:.1f} / {duration:.1f} s",
                )
            cues.extend(window)
            if mode == "off":
                continue
            try:
                possible = speech_gaps.detect(samples, offset, window)
            except (ImportError, RuntimeError, OSError, ValueError):
                c.warn(
                    "The additional speech gap check was unavailable. Review the recording for omissions."
                )
                continue
            for gap in possible:
                if channel:
                    gap["channel"] = channel
                # An internal hole between words can be reviewed but inserting
                # another cue over the first pass would duplicate its time range.
                if mode == "retry" and not any(
                    k["end"] > gap["start"] and k["start"] < gap["end"] for k in window
                ):
                    try:
                        extra = retry_gap(model, samples, offset, gap, meta.language, s, channel)
                    except (RuntimeError, OSError, ValueError):
                        c.warn("A second recognition pass failed. Kept the original reading for review.")
                    else:
                        if extra:
                            cues.extend(extra)
                            recovered += 1
                            continue
                gaps.append(gap)
    c.metrics["languages"] = languages
    if not cues:
        raise Problem(
            "No speech was recognized. Check the selected track, language or silence filter.", "empty"
        )
    c.metrics.update(gap_mode=mode, rechecked_passages=recovered, possible_gaps=len(gaps))
    if recovered:
        c.warn(f"Second pass added speech in {recovered} gap(s). Check those passages against the audio.")
    if gaps:
        gaps.sort(key=lambda g: g["start"])
        origin = s["start"] if s.get("absolute_time") else s.get("scc_delay", 0)
        examples = ", ".join(clock_label(g["start"] + origin, True) for g in gaps[:3])
        c.warn(f"Possible missed speech in {len(gaps)} gap(s). Check the recording near {examples}.")
    return sorted(cues, key=lambda x: x["start"]), gaps


def transcribe_cues(c):
    import ctranslate2

    s = c.settings
    c.report(0.01, "Checking local model")
    model_path = verified_model("whisper", s["model"])
    duration = media.segment(c)
    selected = next(x for x in c.info.streams("audio") if x["index"] == s["audio_stream"])
    c.metrics.update(audio_stream=selected["index"], selection_start=s["start"], time_origin="selection")
    count = selected.get("channels", 1) if s.get("by_channel") else 1
    if s.get("diarize") and count > 1:
        raise Problem("Choose either channel labels or speaker clustering.", "settings")
    if s.get("speaker_words") and not s.get("diarize"):
        raise Problem("Enable speaker labels to split cues at estimated speaker changes.", "settings")
    if s.get("diarize") and duration > 7200:
        raise Problem(
            "Speaker clustering supports two hours at a time. Trim the selection or turn off speaker labels.",
            "limit",
        )
    if count > 16:
        raise Problem("Select a stream with up to 16 channels, or disable channel labels.", "limit")
    files = []
    for i in range(count):
        file = c.work / f"speech-{i}.pcm"
        window, trim = media.audio_window(c)
        args = [*media.input_args(c, extra=window), "-map", f"0:{s['audio_stream']}"]
        filters = trim + ([f"pan=mono|c0=c{i}"] if count > 1 else []) + media.audio_filters(s)
        if filters:
            args += ["-af", ",".join(filters)]
        media.ff(
            c,
            [*args, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "s16le"],
            file,
            duration,
            phase(c.report, 0.02 + i * 0.12 / count, 0.02 + (i + 1) * 0.12 / count),
            "Preparing speech",
        )
        files.append(file)
    device = s["device"]
    marker = c.work / "cuda.pending"
    if device == "auto":
        marker.touch()
        try:
            device = "cuda" if ctranslate2.get_cuda_device_count() else "cpu"
        except RuntimeError:
            device = "cpu"
        if device == "cpu":
            marker.unlink(missing_ok=True)
    try:
        cues, gaps = recognize(c, files, model_path, device)
    except (RuntimeError, OSError, ValueError) as exc:
        if device == "cpu" or s["device"] != "auto":
            raise Problem(
                "Whisper could not start. Verify the model, language and device. Try CPU.",
                "dependency",
                str(exc),
            ) from exc
        marker.unlink(missing_ok=True)
        c.warn("GPU inference was unavailable. Completed on CPU with INT8 precision.")
        cues, gaps = recognize(c, files, model_path, "cpu")
    finally:
        marker.unlink(missing_ok=True)
    if s.get("diarize"):
        from ..neural import diarize

        c.report(0.82, "Estimating speakers")
        diarize(c, files[0], cues)
    if s["segment_mode"] == "subtitles" or s.get("speaker_words"):
        cues = phrasing.split_cues(cues, s, c.warn)
    if s["segment_mode"] == "paragraphs":
        cues = phrasing.paragraphs(cues)
    speech_gaps.attach(cues, gaps)
    c.metrics["segment_mode"] = s["segment_mode"]
    uncertain = sum(cue.get("confidence", 1) < captions.REVIEW_SCORE for cue in cues)
    low_words = sum(len(captions.uncertain_words(cue)) for cue in cues)
    if low_words:
        c.metrics["low_scoring_words"] = low_words
        c.warn(f"Review {low_words} word(s) with estimated scores below {captions.REVIEW_SCORE:.0%}.")
    elif uncertain:
        c.warn(f"Review {uncertain} segment(s) with low recognition scores.")
    if not s.get("words"):
        for cue in cues:
            cue.pop("words", None)
    return cues


def execute(c):
    if c.route.engine == "transcribe":
        cues = transcribe_cues(c)
        if c.target == "scc" and (delay := c.settings["scc_delay"]):
            for cue in cues:
                for item in captions.timed_items(cue):
                    item["start"] += delay
                    item["end"] += delay
            c.warn(f"All SCC times include the selected programme offset of {delay:g} seconds.")
        c.report(0.96, "Exporting transcription")
        return captions.write_cues(c, cues)
    return narrate(c)
