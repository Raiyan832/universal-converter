"""Coverage checks must not rewrite a sentence or treat a silent pause as missing words."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from converter.domain import Problem
from converter.engines import captions, phrasing, speech, speech_gaps

from .factory import write


def test_intervals_use_words_and_handle_overlap_and_seams():
    cues = [
        dict(start=604, end=614, words=[dict(start=604, end=605), dict(start=612, end=614)]),
        dict(start=603, end=605),
        dict(start=610, end=611),
        dict(start=615, end=616),
    ]
    intervals = list(speech_gaps.open_intervals(cues, 600, 625))
    assert intervals == [(600, 603), (605, 610), (616, 625)]
    voice = [(599, 601), (605, 606), (607, 610.5), (616, 618), (621, 624.8)]
    assert list(speech_gaps.candidates(intervals, voice)) == [(605, 610), (616, 618.4), (620.6, 625)]
    assert list(speech_gaps.open_intervals([], 20, 23)) == [(20, 23)]
    assert list(speech_gaps.open_intervals([], 20, 21)) == []


def test_keep_short_response_and_exclude_neighboring_word_tails():
    voices = [(1, 3.1), (4, 7), (8.7, 9.8), (11.7, 13)]
    assert list(speech_gaps.candidates([(3, 12)], voices)) == [pytest.approx((3.6, 10.2))]
    # A genuine long silence still separates independent review passages.
    assert len(list(speech_gaps.candidates([(0, 15)], [(1, 4), (6, 8)]))) == 2


def test_silence_is_not_a_missing_sentence():
    assert speech_gaps.detect(np.zeros(3 * 16000, dtype=np.float32), 0, []) == []


def test_preserve_text_within_cues_and_label_the_right_channel():
    cues = [
        dict(start=1, end=2, text="One", speaker="Channel 1"),
        dict(start=3, end=4, text="Two", speaker="Channel 2"),
    ]
    gaps = [dict(start=0, end=2, channel=2), dict(start=5, end=7, channel=1)]
    speech_gaps.attach(cues, gaps)
    captions.validate(cues)
    assert [c["text"] for c in cues] == ["One", "Two"]
    assert [c["speech_gaps"] for c in cues] == [[gaps[1]], [gaps[0]]]
    assert "channel 1" in captions.review_reason(cues[0])
    assert "00:00:00.000" in captions.review_reason(cues[1])


def test_retry_is_bounded_and_uses_no_context():
    samples = np.arange(6 * 16000)
    gap = dict(start=650, end=653)

    class Recognizer:
        def transcribe(self, data, **options):
            assert np.array_equal(data, samples[16000:64000])
            assert options["language"] == "en" and options["hotwords"] == "Pinehill"
            assert options["word_timestamps"] and not options["vad_filter"]
            assert not options["condition_on_previous_text"] and not options.get("initial_prompt")
            return [
                SimpleNamespace(
                    start=-0.02,
                    end=3.05,
                    text=" Pinehill",
                    no_speech_prob=0.09,
                    avg_logprob=-0.09,
                    words=[SimpleNamespace(start=-0.1, end=3.1, word=" Pinehill", probability=0.92)],
                )
            ], None

    settings = dict(beam=5, task="transcribe", vocabulary="Pinehill")
    result = speech.retry_gap(Recognizer(), samples, 649, gap, "en", settings, 2)
    assert len(result) == 1
    cue = result[0]
    assert (
        cue["start"] == 650 and cue["end"] == 653 and cue["rechecked"] and cue["speaker"] == "Channel 2"
    )
    assert cue["words"][0]["end"] == 653
    assert "second pass" in captions.review_reason(cue)
    assert not speech_gaps.usable([], gap)
    assert not speech_gaps.usable([cue, cue], gap)
    for change in [
        dict(words=[]),
        dict(avg_logprob=-1.5),
        dict(no_speech_probability=0.89),
        dict(end=651),
        dict(end=654),
    ]:
        assert not speech_gaps.usable([{**cue, **change}], gap)
    cue["words"][0]["probability"] = 0.1
    assert not speech_gaps.usable(result, gap)


def test_new_text_keeps_its_label_through_grouping():
    added = dict(
        start=2,
        end=4,
        text="Third turn.",
        rechecked=True,
        words=[dict(start=2, end=3, text=" Third"), dict(start=3, end=4, text=" turn.")],
    )
    result = phrasing.split_cues(
        [added], dict(segment_mode="subtitles", line_length=30, cue_length=1), pytest.fail
    )
    assert len(result) == 2 and all(c["rechecked"] for c in result)
    reading = phrasing.paragraphs(
        [dict(start=1, end=1.9, text="Second."), *result, dict(start=4.1, end=5, text="Fourth.")]
    )
    assert len(reading) == 3 and reading[1]["rechecked"] and reading[1]["text"] == "Third turn."
    assert "rechecked" not in reading[0] and "rechecked" not in reading[2]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        [None],
        [{}],
        [dict(start=2, end=2)],
        [dict(start=-1, end=2)],
        [dict(start=1, end=float("nan"))],
        [dict(start=1, end=2, channel=True)],
        [dict(start=1, end=2, channel=17)],
    ],
)
def test_unsafe_gap_metadata_rejected(bad):
    with pytest.raises(Problem, match="speech gap"):
        captions.validate([dict(start=0, end=1, text="Before", speech_gaps=bad)])
    with pytest.raises(Problem, match="recognition pass"):
        captions.validate([dict(start=0, end=1, text="Before", rechecked=1)])


def test_retime_gaps_without_exporting_synthetic_captions(tmp_path, run_job):
    data = dict(
        schema=captions.SCHEMA,
        segments=[
            dict(start=1, end=2, text="Before", speech_gaps=[dict(start=2.2, end=4.7, channel=2)]),
            dict(start=5, end=6, text="After", rechecked=True),
        ],
    )
    src = write(tmp_path / "review.json", json.dumps(data))
    res = run_job(src, "captions:json", scale=2, offset=-1)
    cues = json.loads(Path(res.path).read_text(encoding="utf-8"))["segments"]
    assert cues[0]["speech_gaps"] == [dict(start=3.4, end=8.4, channel=2)]
    assert cues[1]["rechecked"]
    subtitles = Path(run_job(res.path, "captions:srt").path).read_text(encoding="utf-8-sig")
    assert subtitles.count("-->") == 2 and "Before" in subtitles and "After" in subtitles
    assert "speech" not in subtitles.lower() and "rechecked" not in subtitles.lower()
