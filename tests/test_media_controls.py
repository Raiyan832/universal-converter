"""Verify requested stream selection, filter graphs and decoded picture properties."""

from __future__ import annotations

import re
import subprocess

import numpy as np
import pytest

from converter.detect import detect, raw_input
from converter.domain import Problem
from converter.registry import fields, match

from . import factory

pytestmark = [pytest.mark.integration]


def frame(tools, path, width=320, height=240):
    rgb = factory.ffmpeg(
        tools,
        "-i",
        path,
        "-map",
        "0:v:0",
        "-frames:v",
        1,
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "pipe:1",
    )
    return np.frombuffer(rgb, "u1").reshape((height, width, 3))


@pytest.mark.parametrize("mode", ["contain", "stretch", "cover"])
def test_aspect_ratio_and_borders(tmp_path, multimedia, run_job, mode):
    src = tmp_path / "solid.png"
    from PIL import Image

    Image.new("RGB", (400, 100), (250, 12, 8)).save(src)
    out = run_job(src, "film:mp4", width=320, height=240, seconds=0.5, fit=mode)
    rgb = frame(multimedia, out.path)
    assert rgb[120, 160, 0] > 230
    assert (rgb[10, 160, 0] < 5) if mode == "contain" else (rgb[10, 160, 0] > 230)


def test_color_and_precision_conversion(tmp_path, multimedia, run_job):
    if not {"zscale", "tonemap"} <= set(multimedia["filters"]):
        pytest.skip("zscale and tonemap required")
    source = tmp_path / "pattern.mp4"
    # A neutral 10-bit PQ ramp exercises highlights and midtones, unlike saturated SDR test bars.
    factory.ffmpeg(
        multimedia,
        "-f",
        "lavfi",
        "-i",
        "nullsrc=duration=1:size=320x240:rate=24",
        "-vf",
        "format=yuv420p10le,geq=lum=64+659*X/W:cb=512:cr=512,"
        "setparams=range=tv:color_primaries=bt2020:colorspace=bt2020nc:color_trc=smpte2084",
        "-c:v",
        "libx265",
        "-preset",
        "fast",
        "-x265-params",
        "pools=2:log-level=error",
        source,
    )
    info = detect(source, multimedia)
    assert info.streams("video")[0]["color_transfer"] == "smpte2084"
    result = run_job(source, "video:mp4")
    stream = factory.probe(multimedia, result.path)["streams"][0]
    assert (stream["color_primaries"], stream["color_transfer"], stream["pix_fmt"]) == (
        "bt2020",
        "smpte2084",
        "yuv420p10le",
    )
    assert any("HDR" in w for w in result.warnings)
    images = []
    for curve in ["hable", "mobius"]:
        out = run_job(source, "video:mp4", color=curve)
        s = factory.probe(multimedia, out.path)["streams"][0]
        assert (s["color_transfer"], s["color_primaries"], s["color_space"]) == ("bt709",) * 3
        assert s["pix_fmt"] == "yuv420p" and any("tone-mapped" in w for w in out.warnings)
        rgb = frame(multimedia, out.path).astype("f")
        ramp = rgb.mean(axis=(0, 2))[::16]
        assert rgb.std() > 70 and ramp[0] < 15 and ramp[-1] > 240 and np.diff(ramp).min() >= -3
        images.append(rgb)
    assert abs(images[0] - images[1]).mean() > 3
    wide = run_job(out.path, "video:mp4", color="bt2020")
    assert (
        wide.verification["color_space"] == "bt2020nc" and wide.verification["pix_fmt"] == "yuv420p10le"
    )
    back = run_job(wide.path, "video:mp4", color="bt709")
    assert back.verification["color_transfer"] == "bt709"


def test_precision_and_unsupported_codec(run_job, movie, multimedia):
    for pixel in ("yuv420p10le", "yuv444p", "yuv422p10le"):
        out = run_job(movie, "video:mp4", pixel_format=pixel, video_codec="libx264")
        assert factory.probe(multimedia, out.path)["streams"][0]["pix_fmt"] == pixel
    with pytest.raises(Problem) as e:
        run_job(movie, "video:mp4", pixel_format="rgb24", video_codec="libx264")
    assert e.value.code == "codec"
    info = detect(movie, multimedia)
    assert "color" not in {f.key for f in fields(info, match(info, "video:mp4", multimedia), multimedia)}


@pytest.mark.parametrize("ext", ["mp4", "mkv", "webm"])
def test_reencode_keep_text_track(tracks, multimedia, run_job, ext):
    info = detect(tracks, multimedia)
    out = run_job(
        tracks,
        "video:" + ext,
        subtitle_stream=info.streams("subtitle")[0]["index"],
        audio_stream=info.streams("audio")[1]["index"],
        speed="fast",
    )
    desc = factory.probe(multimedia, out.path)
    assert [s["codec_type"] for s in desc["streams"]] == ["video", "audio", "subtitle"]
    result = factory.ffmpeg(multimedia, "-i", out.path, "-map", "0:s", "-c:s", "srt", "-f", "srt", "-")
    assert b"Red apple" in result and b"Blue ocean" in result


def test_auto_decode_video(movie, multimedia, run_job):
    if not multimedia["accelerators"]:
        pytest.skip("No decoder acceleration APIs advertised")
    out = run_job(movie, "video:mp4", decode="auto", video_codec="libx264", height=120)
    assert out.verification["height"] == 120 and out.verification["video_encoder"] == "libx264"


def test_filters_inside_join_graph(tmp_path, multimedia, run_job, movie):
    mono = factory.tone(tmp_path / "a.wav", seconds=4)
    stereo = factory.tone(tmp_path / "b.wav", seconds=4, hz=770, channels=2)
    mixed = run_job([mono, stereo], "join-audio:flac", channels=1, normalize="-16", denoise=True)
    stream = factory.probe(multimedia, mixed.path)["streams"][0]
    assert stream["channels"] == 1 and int(stream["sample_rate"]) == 48000
    p = subprocess.run(
        [
            multimedia["ffmpeg"],
            "-nostdin",
            "-hide_banner",
            "-i",
            mixed.path,
            "-af",
            "ebur128=peak=true:framelog=verbose",
            "-f",
            "null",
            "-",
        ],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        capture_output=True,
        check=True,
        timeout=30,
    )
    loudness = re.findall(rb"I:\s+(-?[0-9.]+) LUFS", p.stderr)
    assert float(loudness[-1]) == pytest.approx(-16, abs=1.1)
    joined = run_job([movie, movie], "join-video:mp4", normalize="-16", channels=1, speed="fast")
    assert (
        next(s for s in factory.probe(multimedia, joined.path)["streams"] if s["codec_type"] == "audio")[
            "channels"
        ]
        == 1
    )


def test_join_raw_sources_with_different_layouts(tmp_path, multimedia, run_job):
    tracks = []
    for index, rate in enumerate([16000, 44100]):
        src = tmp_path / f"track-{index}.raw"
        factory.ffmpeg(
            multimedia,
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate={rate}:duration=1",
            "-f",
            "s16le",
            "-ac",
            1,
            src,
        )
        tracks.append(raw_input(src, multimedia, {"format": "s16le", "rate": rate, "channels": 1}))
    converted = run_job(tracks, "join-audio:flac")
    assert converted.verification["duration"] == pytest.approx(2, abs=0.005)


def test_two_pass_audio_and_video(tmp_path, multimedia, run_job, movie):
    source = factory.tone(tmp_path / "measure.wav", seconds=5, channels=2)
    out = run_job(source, "audio:flac", normalize="-23", two_pass=True, channels=1)
    assert out.verification["loudness_passes"] == 2 and out.verification["input_lufs"] > -21
    p = subprocess.run(
        [
            multimedia["ffmpeg"],
            "-nostdin",
            "-hide_banner",
            "-i",
            out.path,
            "-af",
            "ebur128=peak=true:framelog=verbose",
            "-f",
            "null",
            "-",
        ],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        capture_output=True,
        check=True,
        timeout=30,
    )
    loudness = re.findall(rb"I:\s+(-?[0-9.]+) LUFS", p.stderr)
    assert float(loudness[-1]) == pytest.approx(-23, abs=0.5)
    video = run_job(movie, "video:mp4", normalize="-16", two_pass=True, speed="fast")
    assert video.verification["loudness_passes"] == 2
    with pytest.raises(Problem, match="loudness target"):
        run_job(source, "audio:wav", two_pass=True)
    silent = factory.tone(tmp_path / "silent.wav", seconds=2, hz=0)
    with pytest.raises(Problem, match="too quiet"):
        run_job(silent, "audio:wav", normalize="-16", two_pass=True)


def test_video_keeps_original_audio_packets(tracks, multimedia, run_job):
    from .test_media import packet_hash

    idx = detect(tracks, multimedia).streams("audio")[1]["index"]
    out = run_job(tracks, "video:mp4", audio_stream=idx, audio_codec="copy", width=160)
    assert packet_hash(multimedia, tracks, "0:a:1") == packet_hash(multimedia, out.path, "0:a:0")
    assert out.verification["width"] == 160 and out.verification["copied_audio"] == "aac"
    with pytest.raises(Problem, match="Audio copy"):
        run_job(tracks, "video:mp4", audio_codec="copy", channels=1)


def damage_packet(tools, path):
    """Keep the header, timestamps and most frames, but break one FLAC residual."""
    import json

    records = json.loads(
        factory.command(
            tools["ffprobe"], "-v", "error", "-show_entries", "packet=pos,size", "-of", "json", path
        )
    )["packets"]
    packet = records[len(records) // 2]
    size = int(packet["size"])
    assert size > 30
    with path.open("r+b") as data:
        data.seek(int(packet["pos"]) + 8)
        data.write(bytes(size - 10))


def test_decoder_errors_never_silently_drop_audio(multimedia, tmp_path):
    import wave

    src = tmp_path / "broken.flac"
    factory.ffmpeg(multimedia, "-f", "lavfi", "-i", "sine=frequency=440:duration=7", "-c:a", "flac", src)
    damage_packet(multimedia, src)
    original = factory.sha(src)
    dest = tmp_path / "out"
    with pytest.raises(Problem) as failure:
        factory.convert_fixture(src, "audio:wav", multimedia, dest, isolated=True)
    assert failure.value.code == "corrupt"
    assert not list(dest.iterdir())
    res = factory.convert_fixture(
        src, "audio:wav", multimedia, dest, {"allow_damaged": True, "full_decode": True}, isolated=True
    )
    assert res.verification["decoded"] == "full"
    assert any("reported errors" in msg for msg in res.warnings)
    with wave.open(str(res.path)) as f:
        assert 6 < f.getnframes() / f.getframerate() < 7
    assert original == factory.sha(src)


def test_full_verification_can_find_damage_after_the_sample(multimedia, tmp_path):
    from pathlib import Path

    from converter.domain import Context
    from converter.verify import verify

    src = tmp_path / "long.wav"
    factory.ffmpeg(
        multimedia, "-f", "lavfi", "-i", "sine=frequency=220:duration=128", "-ar", "16000", src
    )
    events = []
    result = factory.convert_fixture(
        src,
        "audio:flac",
        multimedia,
        tmp_path / "out",
        {"full_decode": True},
        report=lambda v, msg: events.append((v, msg)),
    )
    assert result.verification["decoded"] == "full" and any(
        0.93 <= v <= 0.99 and "Checking all media" in msg for v, msg in events
    )
    info = detect(src, multimedia)
    output = Path(result.path)
    context = Context(
        [info], match(info, "audio:flac", multimedia), {}, multimedia, output.parent, output
    )
    damage_packet(multimedia, output)
    assert verify(context)["decoded"] == "sample"
    # Recovery applies to the input only. An output error must still fail.
    context.settings.update(full_decode=True, allow_damaged=True)
    with pytest.raises(Problem) as failure:
        verify(context)
    assert failure.value.code == "verification"


def test_valid_stream_in_wrong_container_is_not_success(multimedia, tmp_path):
    from converter.domain import Context
    from converter.verify import verify

    src = factory.tone(tmp_path / "input.wav")
    info = detect(src, multimedia)
    wrong = tmp_path / "result.flac"
    wrong.write_bytes(src.read_bytes())
    context = Context([info], match(info, "audio:flac", multimedia), {}, multimedia, tmp_path, wrong)
    with pytest.raises(Problem, match="Expected FLAC"):
        verify(context)


def test_container_alone_does_not_prove_the_audio_codec(multimedia, tmp_path):
    from converter.domain import Context
    from converter.verify import verify

    src = factory.tone(tmp_path / "input.wav")
    info = detect(src, multimedia)
    wrong = tmp_path / "result.opus"
    factory.ffmpeg(multimedia, "-i", src, "-c:a", "libvorbis", "-f", "ogg", wrong)
    context = Context([info], match(info, "audio:opus", multimedia), {}, multimedia, tmp_path, wrong)
    context.metrics["audio_encoder"] = "libopus"
    with pytest.raises(Problem, match="opus audio"):
        verify(context)
