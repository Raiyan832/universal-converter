from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from converter.detect import detect
from converter.domain import Problem
from converter.engines import captions

from .factory import SUB, write


@pytest.mark.parametrize("fmt", sorted(captions.TIMED))
def test_subtitle_roundtrip(tmp_path, run_job, fmt):
    expected = [(0.1, 0.7, "Red apple"), (0.85, 1.7, "Blue ocean")]
    content = SUB
    if fmt == "scc":
        expected = [(2, 4, "Red apple"), (6, 8, "Blue ocean")]
        content = "1\n00:00:02,000 --> 00:00:04,000\nRed apple\n\n2\n00:00:06,000 --> 00:00:08,000\nBlue ocean\n"
    src = write(tmp_path / "source.srt", content)
    converted = run_job(src, "captions:" + fmt)
    info = detect(converted.path, {})
    assert info.kind == "subtitle" and info.fmt == fmt
    restored = run_job(converted.path, "captions:json")
    cues = json.loads(Path(restored.path).read_text("utf-8"))["segments"]
    assert len(cues) == 2
    for i, (begin, end, line) in enumerate(expected):
        assert line == cues[i]["text"]
        tolerance = (
            0.1
            if fmt in ("mpl2", "sub")
            else 0.0201
            if fmt == "stl"
            else 0.017
            if fmt == "scc"
            else 0.011
        )
        assert abs(cues[i]["start"] - begin) <= tolerance
        if fmt != "lrc":
            assert abs(cues[i]["end"] - end) <= tolerance


def test_editable_speaker_times_and_transcript_csv(tmp_path, run_job):
    data = {
        "schema": captions.SCHEMA,
        "segments": [
            {
                "start": 1,
                "end": 4,
                "speaker": "Anna",
                "text": "Yes",
                "confidence": 0.91,
                "words": [{"word": "Yes", "start": 1.1, "end": 1.5, "probability": 0.92}],
            },
            {"start": 5, "end": 6, "speaker": "Bo", "text": "=test"},
        ],
    }
    src = write(tmp_path / "editable.json", json.dumps(data))
    out = run_job(src, "captions:json", scale=2, offset=-1)
    cue = json.loads(Path(out.path).read_text())["segments"][0]
    assert (cue["start"], cue["end"]) == (1, 7)
    assert cue["words"][0]["start"] == 1.2 and cue["speaker"] == "Anna"
    result = run_job(src, "captions:csv")
    with open(result.path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
        assert rows[0]["speaker"] == "Anna" and rows[1]["text"] == "'=test"
    text = run_job(src, "captions:txt", timestamps=True)
    assert "[00:00:01.000] Anna: Yes" in Path(text.path).read_text()
    with pytest.raises(Problem):
        run_job(src, "captions:srt", offset=-2)


@pytest.mark.parametrize(
    "cue",
    [
        {"start": -1, "end": 1, "text": "a"},
        {"start": 2, "end": 1, "text": "a"},
        {"start": 0, "end": 0, "text": "empty"},
        {"start": 0, "end": float("inf"), "text": "a"},
        {"start": 1, "end": 3, "text": 12},
        {"start": 1, "end": 3, "text": "a", "speaker": 42},
    ],
)
def test_reject_invalid_timing_and_shape(cue):
    with pytest.raises(Problem):
        captions.validate([cue])
