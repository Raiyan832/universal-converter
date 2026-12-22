"""End-to-end local synthesis, recognition, speaker labels and timeline checks."""

from __future__ import annotations

import json
import re
import wave
from pathlib import Path

import numpy as np
import pytest

from converter import client
from converter.detect import detect
from converter.domain import Problem, Request
from converter.engines import captions, speech

from . import factory

pytestmark = [pytest.mark.integration, pytest.mark.slow]

DIALOGUE = (
    "Good morning, did you see the new railway station near the park?",
    "Yes I saw the building, and I especially liked the glass windows.",
    "The first train is going to leave at eight in the morning.",
    "I will buy a ticket today and meet you there tomorrow.",
)


def word_error(reference, hypothesis):
    """Word edit distance with punctuation, case and 8/9 normalized."""

    def tokens(text):
        return re.findall(r"\w+", text.casefold().replace("8", "eight").replace("9", "nine"))

    expected, actual = tokens(reference), tokens(hypothesis)
    last = list(range(len(actual) + 1))
    for i, a in enumerate(expected, 1):
        row = [i]
        for j, b in enumerate(actual, 1):
            row.append(min(last[j] + 1, row[-1] + 1, last[j - 1] + int(a != b)))
        last = row
    return last[-1] / len(expected)


@pytest.fixture(scope="module")
def speech_tools(multimedia):
    if not multimedia["voices"] or "base" not in multimedia["models"]["whisper"]:
        pytest.skip("Requires one local voice and Whisper Base")
    return multimedia


@pytest.fixture(scope="module")
def recorded_voice(speech_tools, media_dir):
    english = [v["id"] for v in speech_tools["voices"] if v["language"].startswith("en")]
    if not english:
        pytest.skip("No English voice")
    src = factory.write(media_dir / "words.txt", factory.SPOKEN)
    result = factory.convert_fixture(
        src, "narrate:wav", speech_tools, media_dir, {"voice": english[0]}, isolated=True
    )
    return Path(result.path)


def test_chunk_boundaries_and_custom_vocabulary():
    text = "Please bring SQL. Teaching SQL is useful.\nNASA flies rockets."
    parts = list(speech.speech_chunks(text, 18, "SQL=sequel | NASA=nah suh"))
    assert [c for _, _, c in parts].count(True) == 2
    assert " ".join(x[0] for x in parts) == " ".join(text.split())
    assert (
        " ".join(x[1] for x in parts)
        == "Please bring sequel. Teaching sequel is useful. nah suh flies rockets."
    )
    with pytest.raises(Problem):
        list(speech.speech_chunks("word", 120, "malformed"))


def test_contiguous_long_audio_windows(tmp_path):
    file = tmp_path / "seam.pcm"
    original = (np.arange(16000 * 39 + 13, dtype=np.int64) % 20000 - 10000).astype("<i2")
    original[16000 * 9 : 16000 * 10] = 0
    original.tofile(file)
    joined = []
    offset = 0
    for stamp, samples, total in speech.audio_windows(file, 10):
        assert stamp == offset / 16000 and total == len(original) / 16000
        joined.append((samples * 32768).astype("<i2"))
        offset += len(samples)
    assert np.array_equal(np.concatenate(joined), original)


@pytest.mark.parametrize("device", ["cpu", "auto", "cuda-int8"])
def test_synthesis_and_transcription_quality(recorded_voice, speech_tools, tmp_path, device):
    if device == "cuda-int8":
        import ctranslate2

        if not ctranslate2.get_cuda_device_count():
            pytest.skip("No local compatible CUDA device")
    with wave.open(str(recorded_voice), "rb") as f:
        assert 4 < f.getnframes() / f.getframerate() < 25
        assert np.abs(np.frombuffer(f.readframes(f.getnframes()), "<i2")).max() > 200
    settings = {"model": "base", "device": device, "words": True}
    result = factory.convert_fixture(
        recorded_voice, "transcribe:json", speech_tools, tmp_path, settings, isolated=True
    )
    data = json.loads(Path(result.path).read_text("utf-8"))
    meta, segments = data["metadata"], data["segments"]
    assert meta["languages"][0]["code"] == "en"
    if device != "auto":
        assert meta["device"] == device
    words = [w for s in segments for w in s["words"]]
    assert words and all(0 <= w["probability"] <= 1 and 0 <= w["start"] <= w["end"] for w in words)
    assert all(0 <= s["confidence"] <= 1 and s["start"] < s["end"] for s in segments)
    hypothesis = " ".join(s["text"] for s in segments)
    assert word_error(factory.SPOKEN, hypothesis) <= 0.16, hypothesis


def test_cpu_default_and_subtitles(recorded_voice, speech_tools, tmp_path, monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "-1")
    result = factory.convert_fixture(
        recorded_voice,
        "transcribe:srt",
        speech_tools,
        tmp_path,
        {
            "language": "en",
            "device": "auto",
            "model": "base",
            "vad": False,
            "prompt": "A meeting at the library.",
            "vocabulary": "notebook, library",
        },
        isolated=True,
    )
    cues = captions.read_cues(detect(result.path, speech_tools))
    assert result.verification["device"] == "cpu"
    assert word_error(factory.SPOKEN, " ".join(s["text"] for s in cues)) < 0.25


def test_silent_audio_is_not_a_transcript(tmp_path, speech_tools):
    file = factory.tone(tmp_path / "silence.wav", seconds=2, hz=0)
    req = Request(
        [detect(file, speech_tools)],
        "transcribe:json",
        str(tmp_path),
        options={"device": "cpu", "vad": False},
    )
    with pytest.raises(Problem) as e:
        client.convert(req, speech_tools, timeout=120)
    assert e.value.code == "empty"
    assert not list(tmp_path.glob("*.json"))


def test_neural_english_audio(tmp_path, speech_tools):
    if "kokoro" not in speech_tools["models"]["neural"]:
        pytest.skip("Kokoro not included")
    src = factory.write(tmp_path / "sample.txt", factory.SPOKEN)
    out = factory.convert_fixture(
        src, "narrate:wav", speech_tools, tmp_path, {"voice": "kokoro-3"}, isolated=True
    )
    assert out.verification["voice"] == "Kokoro Heart"
    decoded = factory.convert_fixture(
        out.path,
        "transcribe:txt",
        speech_tools,
        tmp_path,
        {"model": "base", "device": "cpu", "language": "en"},
        isolated=True,
    )
    words = Path(decoded.path).read_text("utf-8")
    assert word_error(factory.SPOKEN, words) <= 0.20, words


def test_generated_narrated_video(tmp_path, speech_tools):
    src = factory.write(
        tmp_path / "sample.txt", "A first line of narration.\nA second paragraph has more words."
    )
    result = factory.convert_fixture(
        src,
        "narrated-video:mp4",
        speech_tools,
        tmp_path,
        {"rate": 1.15, "pause": 150, "speed": "fast"},
        isolated=True,
    )
    desc = factory.probe(speech_tools, result.path)
    assert {s["codec_type"] for s in desc["streams"]} == {"video", "audio"}
    assert float(desc["format"]["duration"]) == pytest.approx(
        result.verification["narration_seconds"], abs=0.1
    )
    out = factory.convert_fixture(
        result.path,
        "transcribe:vtt",
        speech_tools,
        tmp_path,
        {"device": "cpu", "language": "en", "model": "base"},
        isolated=True,
    )
    assert "narration" in Path(out.path).read_text("utf-8").lower()


@pytest.fixture(scope="module")
def dialogue(speech_tools, media_dir):
    by_name = {v["name"]: v["id"] for v in speech_tools["voices"]}
    if not {"Microsoft David", "Microsoft Zira"} <= by_name.keys():
        pytest.skip("Alternating test requires the David and Zira Windows voices")
    samples = []
    for i, line in enumerate(DIALOGUE):
        src = factory.write(media_dir / f"line{i}.txt", line)
        voice = by_name["Microsoft David" if i % 2 == 0 else "Microsoft Zira"]
        out = factory.convert_fixture(
            src, "narrate:wav", speech_tools, media_dir, {"voice": voice, "pause": 1100}, isolated=True
        )
        pcm = factory.ffmpeg(speech_tools, "-i", out.path, "-ar", 16000, "-ac", 1, "-f", "s16le", "-")
        samples.append(np.frombuffer(pcm, dtype="<i2"))
    paths = []
    for channels in [1, 2]:
        file = media_dir / f"interview-{channels}.wav"
        with wave.open(str(file), "wb") as f:
            f.setparams((channels, 2, 16000, 0, "NONE", ""))
            for i, part in enumerate(samples):
                if channels == 1:
                    f.writeframes(part.tobytes())
                else:
                    frame = np.zeros((len(part), 2), dtype="<i2")
                    frame[:, i % 2] = part
                    f.writeframes(frame.tobytes())
        paths.append(file)
    return paths


@pytest.mark.parametrize("channels", [1, 2])
def test_speaker_labels(tmp_path, dialogue, speech_tools, channels):
    if channels == 1 and "diarization" not in speech_tools["models"]["neural"]:
        pytest.skip("Diarization pack unavailable")
    file = dialogue[channels - 1]
    settings = {"device": "cpu", "language": "en", "model": "base", "words": True}
    if channels == 1:
        settings["diarize"] = True
    else:
        settings["by_channel"] = True
    out = factory.convert_fixture(
        file, "transcribe:json", speech_tools, tmp_path, settings, isolated=True
    )
    doc = json.loads(Path(out.path).read_text("utf-8"))
    if channels == 1:
        assert doc["metadata"]["speakers"] == 2
    segments = doc["segments"]
    labels = [s["speaker"] for s in segments]
    assert len(set(labels)) == 2 and "Unassigned" not in labels, labels
    # Compare the ordering and text of each speaker, independent of cue splitting.
    assert labels[0] != labels[-1]
    for i, label in enumerate((labels[0], labels[-1])):
        recognized = " ".join(s["text"] for s in segments if s["speaker"] == label)
        assert word_error(" ".join(DIALOGUE[i::2]), recognized) < 0.20, recognized


def test_chinese_neural_speech_and_english_translation(tmp_path, speech_tools):
    if "kokoro" not in speech_tools["models"]["neural"]:
        pytest.skip("Kokoro not included")
    phrase = "大家好，欢迎来到图书馆。今天天气很好，我们一起学习中文。"
    source = factory.write(tmp_path / "cn.txt", phrase)
    wav = factory.convert_fixture(
        source, "narrate:wav", speech_tools, tmp_path, {"voice": "kokoro-47"}, isolated=True
    )
    assert wav.verification["narration_seconds"] > 3
    for mode in ("transcribe", "translate"):
        result = factory.convert_fixture(
            wav.path,
            "transcribe:json",
            speech_tools,
            tmp_path,
            {"device": "cpu", "model": "base", "language": "zh", "task": mode, "words": False},
            isolated=True,
        )
        data = json.loads(Path(result.path).read_text("utf-8"))
        text = " ".join(row["text"] for row in data["segments"])
        if mode == "transcribe":
            assert len(re.findall(r"[\u4e00-\u9fff]", text)) >= 10, text
            assert "大家" in text or "今天" in text, text
        else:
            assert len(re.findall(r"[a-zA-Z]", text)) >= 20, text
            assert any(
                w in text.lower() for w in ["library", "learn", "weather", "chinese", "welcome"]
            ), text


def test_narrated_book_chapters_and_tags(speech_tools, tmp_path):
    text = (
        "Chapter 1 = Blue #station; day one\nThe morning train is coming.\n"
        "Chapter 2: Home\nPlease bring the book to the library."
    )
    src = factory.write(tmp_path / "chapters.txt", text)
    result = factory.convert_fixture(
        src,
        "narrate:m4b",
        speech_tools,
        tmp_path / "books",
        {"chapters": "headings", "title": "Reading samples", "artist": "Author", "pause": 100},
        isolated=True,
    )
    info = json.loads(
        factory.command(
            speech_tools["ffprobe"],
            "-v",
            "error",
            "-show_chapters",
            "-show_format",
            "-of",
            "json",
            result.path,
        )
    )
    a, b = info["chapters"]
    assert a["tags"]["title"] == "Chapter 1 = Blue #station; day one"
    assert b["tags"]["title"] == "Chapter 2: Home"
    assert float(a["start_time"]) == 0 and float(a["end_time"]) > 2
    assert float(b["start_time"]) == pytest.approx(float(a["end_time"]), abs=0.002)
    assert float(b["end_time"]) == pytest.approx(result.verification["narration_seconds"], abs=0.15)
    assert (
        info["format"]["tags"]["title"] == "Reading samples"
        and info["format"]["tags"]["artist"] == "Author"
    )


def test_narrated_video_selectable_captions(speech_tools, tmp_path):
    if "mov_text" not in speech_tools["encoders"]:
        pytest.skip("MP4 captions unavailable")
    src = factory.write(tmp_path / "lesson.txt", "The first sentence.\nThe next page describes SQL.")
    result = factory.convert_fixture(
        src,
        "narrated-video:mp4",
        speech_tools,
        tmp_path / "video",
        {"embed_captions": True, "slide_theme": "light", "speed": "fast", "pronounce": "SQL=sequel"},
        isolated=True,
    )
    streams = factory.probe(speech_tools, result.path)["streams"]
    (track,) = [s for s in streams if s["codec_type"] == "subtitle"]
    assert track["codec_name"] == "mov_text"
    out = tmp_path / "reopened.srt"
    factory.ffmpeg(speech_tools, "-i", result.path, "-map", "0:s:0", "-c:s", "srt", out)
    cues = captions.read_cues(detect(out, speech_tools))
    assert [s["text"] for s in cues] == src.read_text().splitlines()
    assert cues[0]["start"] == 0 and cues[0]["end"] == pytest.approx(cues[1]["start"], abs=0.002)
    assert cues[1]["end"] == pytest.approx(result.verification["narration_seconds"], abs=0.1)


def test_long_text_without_paragraphs_keeps_all_words():
    words = "This is a sentence with words and numbers 456. " * 6000
    pieces = list(speech.speech_chunks(words, 250))
    assert all(len(item[0]) <= 250 for item in pieces)
    assert sum(item[2] for item in pieces) == 1
    assert " ".join(x[0] for x in pieces) == words.strip()


@pytest.mark.parametrize(
    ("sample", "theme"),
    [
        ("今天我們在圖書館學習中文。" * 14, "light"),
        ("في المكتبة اليوم، سنتحدث عن السفر. " * 5, "dark"),
        ("M" * 190, "dark"),
    ],
)
def test_rtl_and_long_slides_fit(tmp_path, qapp, sample, theme):
    from PIL import Image

    path = tmp_path / "slide.png"
    speech.render_card(sample, path, 1, theme)
    with Image.open(path) as image:
        assert image.size == (1280, 720)
        pixels = np.asarray(image.convert("RGB")).astype(int)
    ink = np.where(np.abs(pixels[95:595] - pixels[0, 0]).max(2) > 55)
    assert len(ink[0]) > 500 and ink[0].min() > 1 and ink[0].max() < 499
    assert ink[1].min() > 82 and ink[1].max() < 1197


def test_grouping_words_and_speaker_changes():
    from types import SimpleNamespace

    from converter.engines import phrasing
    from converter.neural import label_speakers

    words = ["Where", " is", " the", " station?", " It", " is", " next", " door."]
    cue = {
        "text": "".join(words),
        "start": 0,
        "end": 4,
        "words": [
            {"text": w, "start": i / 2, "end": (i + 1) / 2, "probability": 0.9}
            for i, w in enumerate(words)
        ],
    }
    spans = [SimpleNamespace(start=0, end=2, speaker=49), SimpleNamespace(start=2, end=4, speaker=12)]
    assert label_speakers([cue], spans, True) == 2
    warnings = []
    opts = {"segment_mode": "subtitles", "cue_length": 3, "line_length": 12}
    parts = phrasing.split_cues([cue], opts, warnings.append)
    assert not warnings
    assert [p["speaker"] for p in parts] == ["Speaker 1", "Speaker 2"]
    assert all(len(line) <= 12 for p in parts for line in p["text"].splitlines())
    assert "".join(phrasing.visible(p["text"]) for p in parts) == phrasing.visible(cue["text"])
    assert [w for p in parts for w in p["words"]] == cue["words"]
    assert len(phrasing.paragraphs(parts)) == 2
    broken = {**cue, "text": "An unrelated sentence."}
    assert phrasing.split_cues([broken], opts, warnings.append) == [broken] and warnings


def test_no_silent_rewriting_in_readable_mode():
    from converter.engines.phrasing import paragraphs

    sample = [
        {"text": "Yes. I, uh...", "start": 0, "end": 1.2},
        {"text": "I can.", "start": 1.2, "end": 3.5},
        {"text": "A gap.", "start": 6.0, "end": 7.2},
    ]
    assert paragraphs(sample) == [{"text": "Yes. I, uh... I can.", "start": 0, "end": 3.5}, sample[-1]]


def test_subtitle_line_breaks_real_recognition(recorded_voice, speech_tools, tmp_path):
    out = factory.convert_fixture(
        recorded_voice,
        "transcribe:srt",
        speech_tools,
        tmp_path,
        {
            "segment_mode": "subtitles",
            "line_length": 17,
            "cue_length": 3.0,
            "device": "cpu",
            "language": "en",
            "model": "base",
        },
        isolated=True,
    )
    cues = captions.read_cues(detect(out.path, speech_tools))
    assert len(cues) > 3
    assert all(s["end"] > s["start"] and len(s["text"].splitlines()) <= 2 for s in cues)
    assert all(len(line) <= 17 for s in cues for line in s["text"].splitlines())
    assert word_error(factory.SPOKEN, " ".join(s["text"] for s in cues)) < 0.18


def test_worker_fallback_injected_gpu_failure_real_cpu(
    recorded_voice, speech_tools, tmp_path, monkeypatch
):
    """A controlled GPU-worker exception followed by a real CPU conversion."""
    original = client._call
    calls = []

    def once(op, payload, work, report, cancel, timeout, memory_mb):
        calls.append((work, timeout))
        if len(calls) == 1:
            (work / "incomplete.pcm").write_bytes(b"partial")
            raise Problem("Injected worker failure", "gpu-worker")
        assert not calls[0][0].exists() and not (work / "incomplete.pcm").exists()
        assert payload["request"]["options"]["device"] == "cpu"
        return original(op, payload, work, report, cancel, timeout, memory_mb)

    monkeypatch.setattr(client, "_call", once)
    req = Request(
        [detect(recorded_voice, speech_tools)],
        "transcribe:json",
        str(tmp_path),
        options={"device": "auto", "model": "base", "language": "en"},
    )
    result = client.convert(req, speech_tools, timeout=120)
    assert req.options["device"] == "auto"
    assert len(calls) == 2 and 0 < calls[1][1] < calls[0][1]
    assert result.verification["device"] == "cpu" and any("GPU worker" in w for w in result.warnings)
    assert "library" in Path(result.path).read_text("utf-8").lower()


def test_spoken_scc_at_programme_origin(recorded_voice, speech_tools, tmp_path):
    result = factory.convert_fixture(
        recorded_voice,
        "transcribe:scc",
        speech_tools,
        tmp_path,
        {"language": "en", "device": "cpu", "model": "base", "scc_delay": 3600.0},
        isolated=True,
    )
    cues = captions.read_cues(detect(result.path, speech_tools))
    assert 3599.98 <= cues[0]["start"] < 3602.0
    assert all(len(line) <= 32 for cue in cues for line in cue["text"].splitlines())
    assert any("3600" in warning for warning in result.warnings)
    assert word_error(factory.SPOKEN, " ".join(cue["text"] for cue in cues)) < 0.25
