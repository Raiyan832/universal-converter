"""Decode actual exports, verify timing, audio spectrum, stream maps and packet hashes."""

from __future__ import annotations

import io
import json
import threading
import time
import wave
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import psutil
import pytest
from PIL import Image

from converter import client, registry
from converter.detect import detect, raw_input
from converter.domain import Cancelled, Problem, Request
from converter.engines import captions, media

from . import factory

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def soundfile(media_dir):
    return factory.tone(media_dir / "tone.wav")


def signal(tools, file, seconds=0, stream=0, input_args=()):
    args = ["-ss", seconds] if seconds else []
    data = factory.ffmpeg(
        tools,
        *input_args,
        "-i",
        file,
        *args,
        "-map",
        f"0:a:{stream}",
        "-ar",
        "44100",
        "-ac",
        "1",
        "-f",
        "s16le",
        "-",
    )
    return np.frombuffer(data, "<i2")


def peak(values, rate=44100):
    bins = np.abs(np.fft.rfft(values * np.hanning(len(values))))
    return np.argmax(bins) * rate / len(values)


@pytest.mark.parametrize("fmt", sorted(media.AUDIO))
def test_audio_containers(soundfile, multimedia, run_job, fmt):
    if fmt not in media.audio_targets(multimedia):
        pytest.skip("Encoder or muxer absent")
    result = run_job(soundfile, "audio:" + fmt)
    decoded = signal(
        multimedia,
        result.path,
        input_args=("-f", "s16le", "-ar", 44100, "-ac", 1) if fmt == "pcm" else (),
    )
    assert abs(len(decoded) / 44100 - 2.0) < 0.15
    assert abs(peak(decoded) - 440) < (35 if fmt in ("gsm", "amr", "spx") else 3)
    if fmt in {"flac", "wav", "pcm", "aiff", "au", "caf", "mka", "wv", "tta", "voc"}:
        with wave.open(str(soundfile), "rb") as f:
            assert decoded.tobytes() == f.readframes(f.getnframes())


@pytest.mark.parametrize("fmt", sorted(media.VIDEO))
def test_video_containers(movie, multimedia, run_job, fmt):
    if fmt not in media.video_targets(multimedia):
        pytest.skip("Encoder or muxer absent")
    out = run_job(movie, "video:" + fmt)
    desc = factory.probe(multimedia, out.path)
    video = [s for s in desc["streams"] if s["codec_type"] == "video"]
    assert len(video) == 1
    assert (video[0]["width"], video[0]["height"]) == (320, 240)
    assert abs(float(desc["format"]["duration"]) - 2) < 0.35
    samples = signal(multimedia, out.path)
    assert abs(peak(samples) - 440) < 3
    decoded = factory.ffmpeg(
        multimedia,
        "-i",
        out.path,
        "-an",
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "-",
    )
    frames = np.frombuffer(decoded, dtype="u1").reshape(-1, 240, 320)
    assert 48 <= len(frames) <= 52
    assert frames[0].std() > 45 and np.abs(frames[-1].astype(float) - frames[0]).mean() > 2


def test_two_audio_tracks_and_caption_stream(tracks, multimedia, run_job):
    info = detect(tracks, multimedia)
    assert len(info.streams("audio")) == 2 and len(info.streams("subtitle")) == 1
    assert info.streams("audio")[1]["tags"]["language"] == "spa"
    assert "remux:webm" not in {r.key for r in registry.routes(info, multimedia)}
    for stream, hz in zip(info.streams("audio"), [440, 880], strict=True):
        audio = run_job(info, "audio:wav", audio_stream=stream["index"], sample_rate=16000, channels=1)
        with wave.open(audio.path, "rb") as wav:
            assert wav.getframerate() == 16000 and wav.getnchannels() == 1
            data = np.frombuffer(wav.readframes(wav.getnframes()), "<i2")
        assert abs(peak(data, 16000) - hz) < 2
    for target in ("srt", "vtt", "ass"):
        extracted = run_job(info, "extract:" + target)
        cues = captions.read_cues(detect(extracted.path, multimedia))
        assert [cue["text"] for cue in cues] == ["Red apple", "Blue ocean"]
        assert cues[0]["start"] == pytest.approx(0.1, abs=0.05)


def packet_hash(tools, path, spec):
    return factory.ffmpeg(
        tools, "-i", path, "-map", spec, "-c", "copy", "-f", "hash", "-hash", "sha256", "-"
    )


def test_lossless_stream_copy_and_metadata(tracks, multimedia, run_job):
    original = factory.sha(tracks)
    result = run_job(tracks, "remux:mkv", metadata=False, title="Field report", artist="Crew")
    desc = factory.probe(multimedia, result.path)
    tags = {k.lower(): v for k, v in desc["format"]["tags"].items()}
    assert tags["title"] == "Field report" and tags["artist"] == "Crew"
    assert [s["codec_name"] for s in desc["streams"]] == ["h264", "aac", "aac", "subrip"]
    for spec in ("0:v", "0:a:0", "0:a:1", "0:s"):
        assert packet_hash(multimedia, result.path, spec) == packet_hash(multimedia, tracks, spec)
    result = run_job(tracks, "remux:m4a", audio_stream=2)
    assert packet_hash(multimedia, result.path, "0:a") == packet_hash(multimedia, tracks, "0:a:1")
    assert factory.sha(tracks) == original


def test_video_filters_and_trim(movie, multimedia, run_job):
    out = run_job(
        movie,
        "video:mp4",
        start=0.2,
        duration=1.2,
        crop="240:180:12:20",
        rotate=90,
        width=90,
        fps=15,
        audio_stream=-1,
        video_bitrate=250,
        speed="fast",
        metadata=False,
    )
    desc = factory.probe(multimedia, out.path)
    (stream,) = desc["streams"]
    assert stream["width"] == 90 and stream["height"] == 120
    assert float(stream["duration"]) == pytest.approx(1.2, abs=0.1)
    assert stream["avg_frame_rate"] == "15/1"
    assert "title" not in desc["format"].get("tags", {})
    for opts in [{"crop": "800:120:0:0"}, {"crop": "10:10:1:1,noise"}, {"start": 500}, {"width": 22000}]:
        with pytest.raises(Problem) as e:
            run_job(movie, "video:mp4", **opts)
        assert e.value.code == "settings"


def test_bit_depth_and_loudness(tmp_path, run_job, multimedia):
    source = factory.tone(tmp_path / "stereo.wav", 6, channels=2)
    out = run_job(
        source, "audio:wav", normalize="-16", audio_codec="pcm_s24le", channels=1, sample_rate=48000
    )
    desc = factory.probe(multimedia, out.path)["streams"][0]
    assert desc["bits_per_sample"] == 24 and desc["channels"] == 1
    assert int(desc["sample_rate"]) == 48000
    data = signal(multimedia, out.path).astype(float) / 32768
    db = 20 * np.log10(np.sqrt(np.mean(data**2)))
    assert -20 < db < -12
    assert max(abs(data)) < 0.98
    import re
    import subprocess

    analysis = subprocess.run(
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
    loudness = re.findall(rb"I:\s+(-?[0-9.]+) LUFS", analysis.stderr)
    assert float(loudness[-1]) == pytest.approx(-16, abs=0.5)


@pytest.mark.parametrize("fmt", ["webp", "gif"])
def test_animated_output(movie, run_job, fmt):
    result = run_job(movie, "animation:" + fmt, fps=8, width=160, duration=1.5)
    with Image.open(result.path) as animated:
        assert animated.size == (160, 120)
        assert animated.n_frames == 12
        pixels = []
        for i in (0, 7, 11):
            animated.seek(i)
            pixels.append(animated.convert("RGB").tobytes())
        assert len(set(pixels)) == 3


@pytest.mark.parametrize("fmt", ["png", "jpg"])
def test_frame_sampling(movie, run_job, fmt):
    result = run_job(movie, "frames:" + fmt, fps=3, width=128)
    with zipfile.ZipFile(result.path) as z:
        assert len(z.namelist()) == 6
        for file in z.namelist():
            with Image.open(io.BytesIO(z.read(file))) as im:
                im.load()
                assert im.size == (128, 96)
    first = run_job(movie, "still:" + fmt, start=0.5, width=64)
    with Image.open(first.path) as im:
        assert im.size == (64, 48)


def test_join_audio_and_video(tmp_path, movie, soundfile, multimedia, run_job):
    other = factory.tone(tmp_path / "other.wav", hz=880)
    result = run_job([soundfile, other], "join-audio:flac")
    data = signal(multimedia, result.path)
    assert len(data) == pytest.approx(4 * 44100, abs=4)
    assert abs(peak(data[:44100]) - 440) < 2 and abs(peak(data[-44100:]) - 880) < 2
    still = factory.picture(tmp_path / "still.png")
    silent = run_job(still, "film:mp4", seconds=1.2)
    assert [s["codec_type"] for s in factory.probe(multimedia, silent.path)["streams"]] == ["video"]
    joined = run_job([movie, silent.path], "join-video:mp4", speed="fast")
    desc = factory.probe(multimedia, joined.path)
    assert len(desc["streams"]) == 2
    assert float(desc["format"]["duration"]) == pytest.approx(3.2, abs=0.1)
    samples = signal(multimedia, joined.path)
    assert abs(peak(samples[:44100]) - 440) < 2 and np.abs(samples[-22050:]).max() <= 1


def test_slideshow_rgb_and_music(tmp_path, multimedia, soundfile, run_job):
    paths = []
    for color in ("red", "blue"):
        path = tmp_path / f"{color}.png"
        Image.new("RGB", (160, 90), color).save(path)
        paths.append(path)
    out = run_job([paths[0], soundfile, paths[1]], "soundtrack:mp4", speed="fast")
    assert abs(peak(signal(multimedia, out.path)) - 440) < 1
    data = factory.ffmpeg(
        multimedia, "-i", out.path, "-vf", "fps=2,scale=4:4", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"
    )
    frames = np.frombuffer(data, "u1").reshape(-1, 4, 4, 3)
    assert len(frames) == 4
    assert frames[:2, :, :, 0].min() > 230 and frames[2:, :, :, 2].min() > 230


def test_explicit_raw_layout(tmp_path, multimedia, run_job, soundfile):
    rawfile = tmp_path / "bytes"
    with wave.open(str(soundfile), "rb") as w:
        samples = w.readframes(w.getnframes())
    rawfile.write_bytes(samples)
    layout = {"format": "s16le", "rate": 44100, "channels": 1}
    info = raw_input(rawfile, multimedia, layout)
    assert info.kind == "audio"
    rewrapped = run_job(info, "audio:wav")
    with wave.open(rewrapped.path, "rb") as f:
        assert f.readframes(f.getnframes()) == samples
    frame = np.zeros((64, 100, 3), "u1")
    frame[:, :, 1] = 235
    rawfile.write_bytes(frame.tobytes() * 30)
    info = raw_input(rawfile, multimedia, {"format": "rgb24", "width": 100, "height": 64, "fps": 15})
    result = run_job(info, "video:mp4")
    assert result.verification["duration"] == pytest.approx(2, abs=0.05)
    rawfile.write_bytes(b"unaligned")
    with pytest.raises(Problem) as e:
        raw_input(rawfile, multimedia, layout)
    assert e.value.code == "invalid"


def test_midi_event_preservation_and_synthesis(tmp_path, multimedia, run_job):
    import mido

    midi = mido.MidiFile(type=1, ticks_per_beat=480)
    track = midi.add_track()
    track.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    track.append(mido.Message("note_on", note=69, velocity=92, time=0))
    track.append(mido.Message("note_off", note=69, velocity=0, time=960))
    file = tmp_path / "song.mid"
    midi.save(file)
    exported = run_job(file, "score:json")
    events = json.loads(Path(exported.path).read_text())["tracks"][0]
    assert events[1]["note"] == 69 and events[2]["time"] == 960
    wav = run_job(file, "synth:wav")
    samples = signal(multimedia, wav.path)
    assert abs(peak(samples) - 440) < 2
    assert 1.0 <= len(samples) / 44100 <= 1.3


def test_installed_hardware_encoding(movie, multimedia, run_job):
    if not multimedia["hardware"]:
        pytest.skip("No encoder passed a device trial")
    for codec in multimedia["hardware"]:
        result = run_job(movie, "video:mp4", hardware=codec, speed="fast")
        assert result.verification["video_encoder"] == codec
        assert result.verification["codecs"][0] == codec.split("_")[0]


def test_fallback_after_real_driver_error(tmp_path, movie, multimedia):
    # Supply a stale capability record to the adapter. FFmpeg, its failed
    # encoder open and the CPU encode are real. This does not certify AMF/QSV.
    reject = next(
        (
            k
            for k in ("h264_amf", "h264_qsv", "h264_nvenc")
            if k in multimedia["encoders"] and k not in multimedia["hardware"]
        ),
        None,
    )
    if not reject:
        pytest.skip("No rejected hardware encoder available")
    tools = {**multimedia, "hardware": [reject]}
    result = factory.convert_fixture(
        movie, "video:mp4", tools, tmp_path / "fallback", {"hardware": reject}
    )
    assert result.verification["video_encoder"] == "libx264"
    assert any(reject in w for w in result.warnings)


def test_process_tree_cancellation_and_cleanup(tmp_path, multimedia):
    source = factory.picture(tmp_path / "still.png")
    dest = tmp_path / "results"
    info = client.inspect(source, multimedia)
    req = Request(
        [info],
        "film:mp4",
        str(dest),
        options={"seconds": 3600, "width": 1920, "height": 1080, "speed": "slow"},
    )
    stop = threading.Event()
    captured = []
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(client.convert, req, multimedia, cancel=stop, timeout=45)
        end = time.monotonic() + 20
        try:
            while not future.done() and time.monotonic() < end:
                for proc in psutil.Process().children(recursive=True):
                    try:
                        if proc.name().lower().startswith("ffmpeg") and any(
                            "still.png" in arg for arg in proc.cmdline()
                        ):
                            captured.append(proc)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                if captured:
                    break
                time.sleep(0.05)
        finally:
            stop.set()
        with pytest.raises(Cancelled):
            future.result(timeout=15)
    assert captured
    _, alive = psutil.wait_procs(captured, timeout=5)
    assert not alive
    assert source.exists() and not list(dest.iterdir())
