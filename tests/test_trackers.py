"""Read generated tracker modules and measure the rendered notes."""

from __future__ import annotations

import io
import wave

import numpy as np
import pytest

from converter import registry
from converter.detect import detect
from converter.domain import Problem
from converter.preview import cue_audio

from . import tracker_samples
from .test_media import peak, signal

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def openmpt(multimedia):
    if "libopenmpt" not in multimedia["demuxers"]:
        pytest.skip("FFmpeg tracker support unavailable")
    return multimedia


@pytest.mark.parametrize("fmt", ["mod", "it", "s3m", "xm"])
def test_tracker_rendering(fmt, tmp_path, openmpt, run_job):
    file = tmp_path / "score"
    file.write_bytes(getattr(tracker_samples, fmt)())
    info = detect(file, openmpt)
    assert info.kind == "audio" and info.fmt == fmt
    with pytest.raises(Problem, match="tracker-capable") as missing:
        detect(file, {**openmpt, "demuxers": []})
    assert missing.value.code == "dependency"
    assert info.details["container"] == "libopenmpt" and info.details["duration"] == pytest.approx(
        7.68, abs=0.02
    )
    assert any("synthesized" in w for w in info.warnings)
    assert not any(r.engine == "remux" for r in registry.routes(info, openmpt))
    result = run_job(info, "audio:wav")
    pcm = signal(openmpt, result.path)
    assert 7.6 < len(pcm) / 44100 < 7.9
    expected = [259, 327, 389, 518] if fmt == "mod" else [261, 330, 392, 523]
    for i, hz in enumerate(expected):
        offset = int((i * 1.92 + 0.25) * 44100)
        assert abs(peak(pcm[offset : offset + 44100]) - hz) < 2


def test_select_tracker_song_and_playback(tmp_path, openmpt, run_job):
    source = tmp_path / "two.mod"
    source.write_bytes(tracker_samples.multisong())
    info = detect(source, openmpt)
    assert info.fmt == "it" and any(".mod" in w for w in info.warnings)
    assert info.details["duration"] == pytest.approx(15.36, abs=0.02)
    both = run_job(info, "audio:flac")
    assert both.verification["duration"] == pytest.approx(15.46, abs=0.15)
    audio = signal(openmpt, both.path)
    assert abs(peak(audio[:44100]) - 261) < 2
    assert abs(peak(audio[8 * 44100 : 9 * 44100]) - 523) < 2
    second = run_job(info, "audio:wav", subsong=2)
    assert second.verification["duration"] == pytest.approx(7.78, abs=0.15)
    assert second.verification["subsong"] == 2
    assert abs(peak(signal(openmpt, second.path)[:44100]) - 523) < 2
    trimmed = run_job(info, "audio:wav", subsong=2, start=2.2, duration=1)
    assert abs(peak(signal(openmpt, trimmed.path)) - 659) < 2
    with wave.open(io.BytesIO(cue_audio(info, openmpt, 0, 8, 9))) as clip:
        raw = np.frombuffer(clip.readframes(clip.getnframes()), "<i2")
        assert abs(peak(raw, clip.getframerate()) - 523) < 2
    with pytest.raises(Problem) as err:
        run_job(info, "audio:wav", subsong=3)
    assert err.value.code == "settings" and "song number" in str(err.value)
    with pytest.raises(Problem, match="beyond"):
        run_job(info, "audio:wav", subsong=1, start=9)
