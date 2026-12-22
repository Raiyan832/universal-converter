"""FFmpeg adapter. Every stream map and codec decision is explicit."""

from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from ..discovery import media_input, tracker_args
from ..domain import Context, Field, Problem, Route, phase
from ..process import HIDDEN, describe_error, env_for_child, run
from ..safety import check_pixels
from . import sample_range

ENGINES = {
    "audio",
    "video",
    "extract",
    "remux",
    "frames",
    "animation",
    "still",
    "film",
    "soundtrack",
    "join-audio",
    "join-video",
    "decode-image",
}
# suffix -> label, muxer, encoders in preference order. This is a compatibility
# matrix, intersected with the installed build, not an assertion of support.
AUDIO = {
    "mp3": ("MP3", "mp3", "libmp3lame libshine"),
    "wav": (
        "WAV",
        "wav",
        "pcm_s16le pcm_s24le pcm_s32le pcm_f32le pcm_f64le pcm_alaw pcm_mulaw adpcm_ima_wav",
    ),
    "flac": ("FLAC", "flac", "flac"),
    "m4a": ("MPEG-4 audio", "ipod", "aac alac"),
    "m4b": ("Audiobook", "ipod", "aac alac"),
    "opus": ("Opus", "opus", "libopus"),
    "ogg": ("Ogg Vorbis", "ogg", "libvorbis libopus flac"),
    "aac": ("AAC", "adts", "aac"),
    "aiff": ("AIFF", "aiff", "pcm_s16be pcm_s24be pcm_s32be"),
    "mka": ("Matroska audio", "matroska", "flac libopus aac libvorbis libmp3lame pcm_s16le"),
    "wma": ("Windows Media Audio", "asf", "wmav2 wmav1"),
    "ac3": ("Dolby Digital", "ac3", "ac3"),
    "eac3": ("Dolby Digital Plus", "eac3", "eac3"),
    "mp2": ("MPEG audio layer II", "mp2", "mp2"),
    "wv": ("WavPack", "wv", "wavpack"),
    "tta": ("True Audio", "tta", "tta"),
    "caf": ("Core Audio", "caf", "pcm_s16be pcm_s24be pcm_f32be alac"),
    "au": ("Sun audio", "au", "pcm_s16be pcm_mulaw pcm_alaw"),
    "voc": ("Creative Voice", "voc", "pcm_s16le pcm_u8"),
    "spx": ("Speex", "spx", "libspeex"),
    "gsm": ("GSM 06.10", "gsm", "libgsm"),
    "amr": ("AMR wideband", "amr", "libvo_amrwbenc"),
    "pcm": ("Raw 16-bit PCM", "s16le", "pcm_s16le"),
}
VIDEO = {
    "mp4": ("MPEG-4", "mp4", "libx264 libx265 libsvtav1 libaom-av1 mpeg4", "aac alac libmp3lame"),
    "mkv": (
        "Matroska",
        "matroska",
        "libx264 libx265 libsvtav1 libvpx-vp9 ffv1",
        "aac libopus flac pcm_s16le",
    ),
    "webm": ("WebM", "webm", "libvpx-vp9 libsvtav1 libvpx", "libopus libvorbis"),
    "mov": ("QuickTime", "mov", "libx264 prores_ks libx265 qtrle", "aac pcm_s16le pcm_s24le alac"),
    "avi": ("AVI", "avi", "mpeg4 mjpeg ffv1 libxvid", "libmp3lame pcm_s16le"),
    "m4v": ("MPEG-4 video", "mp4", "libx264 libx265 mpeg4", "aac"),
    "mpg": ("MPEG program stream", "mpeg", "mpeg2video mpeg1video", "mp2"),
    "ts": ("MPEG transport stream", "mpegts", "libx264 libx265 mpeg2video", "aac ac3 mp2"),
    "flv": ("Flash video", "flv", "libx264 flv", "aac libmp3lame"),
    "wmv": ("Windows Media", "asf", "wmv2 wmv1", "wmav2 wmav1"),
    "ogv": ("Ogg video", "ogg", "libtheora", "libvorbis"),
    "3gp": ("3GPP", "3gp", "libx264 mpeg4", "aac"),
    "mxf": ("Material Exchange", "mxf", "mpeg2video", "pcm_s16le pcm_s24le"),
}
LOSSLESS = {"flac", "alac", "wavpack", "tta", "ffv1", "qtrle"}
SUBLESS = {"hdmv_pgs_subtitle", "dvb_subtitle", "dvd_subtitle", "xsub", "dvb_teletext"}
SUB_OUTPUT = {"mkv": "srt", "mp4": "mov_text", "m4v": "mov_text", "mov": "mov_text", "webm": "webvtt"}
HDR = {"arib-std-b67", "smpte2084"}
HW_MAP = {"libx264": "h264", "libx265": "hevc", "libsvtav1": "av1"}
ENCODED_CODEC = {
    **HW_MAP,
    "libaom-av1": "av1",
    "libvpx": "vp8",
    "libvpx-vp9": "vp9",
    "libtheora": "theora",
    "libxvid": "mpeg4",
    "prores_ks": "prores",
    "flv": "flv1",
    "libmp3lame": "mp3",
    "libshine": "mp3",
    "libopus": "opus",
    "libvorbis": "vorbis",
    "libspeex": "speex",
    "libgsm": "gsm",
    "libvo_amrwbenc": "amr_wb",
}


def encoded_codec(encoder):
    if encoder.endswith(("_nvenc", "_qsv", "_amf", "_videotoolbox")):
        return encoder.split("_", 1)[0]
    return ENCODED_CODEC.get(encoder, encoder)


LABEL = {
    "libx264": "H.264 / AVC",
    "libx265": "H.265 / HEVC",
    "libsvtav1": "AV1 · SVT",
    "libvpx-vp9": "VP9",
    "libaom-av1": "AV1 · AOM",
    "ffv1": "FFV1 · lossless",
    "prores_ks": "Apple ProRes",
    "libmp3lame": "MP3 · LAME",
    "libopus": "Opus",
    "pcm_s16le": "PCM · 16 bit",
    "pcm_s24le": "PCM · 24 bit",
    "pcm_s32le": "PCM · 32 bit",
    "pcm_f32le": "Float · 32 bit",
    "pcm_f64le": "Float · 64 bit",
}


def supported(tools, spec, column=2):
    return [e for e in spec[column].split() if e in tools["encoders"] and spec[1] in tools["muxers"]]


def audio_targets(tools):
    return [f for f, spec in AUDIO.items() if supported(tools, spec)]


def video_targets(tools):
    return [f for f, spec in VIDEO.items() if supported(tools, spec) and supported(tools, spec, 3)]


COPY_CODECS = {
    "webm": {"video": {"vp8", "vp9", "av1"}, "audio": {"vorbis", "opus"}, "subtitle": {"webvtt"}},
    "mp4": {
        "video": {"h264", "hevc", "av1", "mpeg4", "vp9", "mpeg2video", "mjpeg"},
        "audio": {"aac", "alac", "mp3", "ac3", "eac3", "opus", "flac"},
        "subtitle": {"mov_text"},
    },
    "ts": {
        "video": {"h264", "hevc", "mpeg1video", "mpeg2video", "mpeg4", "vc1"},
        "audio": {"aac", "mp2", "mp3", "ac3", "eac3", "dts", "opus"},
        "subtitle": {"dvb_subtitle"},
    },
    "m4a": {"audio": {"aac", "alac", "ac3", "eac3", "mp3"}},
    "ogg": {"audio": {"opus", "vorbis", "flac", "speex"}},
}


def copy_allowed(info, ext):
    if ext not in COPY_CODECS:
        return True
    if ext in AUDIO:
        return any(s["codec"] in COPY_CODECS[ext]["audio"] for s in info.streams("audio"))
    return all(
        s["codec"] in COPY_CODECS[ext].get(s["type"], set())
        for s in info.details["streams"]
        if s["type"] != "cover"
    )


def audio_copy_allowed(target, stream):
    if target == "mkv":
        return True
    target = {"m4v": "mp4", "mov": "mp4"}.get(target, target)
    return stream["codec"] in COPY_CODECS.get(target, {}).get("audio", set())


def text_subtitles(info):
    return [s for s in info.streams("subtitle") if s["codec"] not in SUBLESS | {"unknown"}]


def tagged_color(stream):
    return all(
        stream.get(tag) not in {None, "", "unknown", "unspecified", "reserved"}
        for tag in ("color_primaries", "color_transfer", "color_space")
    )


def selected_video(c):
    return next((s for s in c.info.streams("video") if s["index"] == c.settings.get("video_stream")), {})


def routes(info, tools):
    if not tools.get("ffmpeg"):
        return
    if info.kind == "codec-image":
        for ext in ("png", "jpg", "tiff", "webp"):
            if {"jpg": "mjpeg", "webp": "libwebp"}.get(ext, ext) in tools["encoders"]:
                yield Route(
                    "decode-image",
                    ext,
                    ext.upper(),
                    "Image",
                    "High dynamic range and bit depth may be reduced.",
                )
    if info.kind in ("image", "camera", "codec-image"):
        for ext in ("mp4", "webm", "mov"):
            if ext in video_targets(tools):
                yield Route(
                    "film", ext, f"{ext.upper()} · still video", "Video", "Uses the first image frame."
                )
        return
    if info.kind not in ("audio", "video"):
        return
    if info.kind == "video":
        for ext in video_targets(tools):
            yield Route(
                "video",
                ext,
                VIDEO[ext][0],
                "Video",
                "One video and optional audio. Select captions separately where available. "
                "Detail, HDR metadata and attachments can be lost.",
            )
        for ext in ("mkv", "mp4", "mov", "webm", "ts", "avi"):
            if VIDEO[ext][1] in tools["muxers"] and copy_allowed(info, ext):
                yield Route(
                    "remux",
                    ext,
                    f"{ext.upper()} · stream copy",
                    "Remux",
                    "Copy all streams without encoding. Incompatible codecs cause an error. Cuts follow keyframes.",
                )
        if "gif" in tools["encoders"]:
            yield Route(
                "animation", "gif", "Animated GIF", "Image", "Palette limited to 256 colors. No audio."
            )
        if "libwebp_anim" in tools["encoders"]:
            yield Route(
                "animation",
                "webp",
                "Animated WebP",
                "Image",
                "No audio. Long clips can require a lot of memory.",
            )
        for ext in ("png", "jpg"):
            yield Route("still", ext, f"{ext.upper()} · single frame", "Image")
            yield Route(
                "frames",
                ext,
                f"{ext.upper()} · image sequence",
                "Image",
                "Frames are delivered in one ZIP.",
                "zip",
            )
        if text_subtitles(info):
            for ext, codec in (("srt", "srt"), ("vtt", "webvtt"), ("ass", "ass")):
                if codec in tools["encoders"]:
                    yield Route(
                        "extract",
                        ext,
                        ext.upper() + " · embedded track",
                        "Subtitles",
                        "Styling may change.",
                    )
    if info.streams("audio"):
        tracker = info.details.get("container") in {"libopenmpt", "libmodplug"}
        for ext in audio_targets(tools):
            spec = AUDIO[ext]
            note = "Renders the tracker score to audio." if tracker else "Exports one audio stream."
            if ext == "pcm":
                note += " Headerless, signed little-endian, 16-bit PCM."
            elif ext in ("gsm", "amr", "spx"):
                note += " Speech bandwidth and mono output."
            elif ext not in ("wav", "flac", "aiff", "wv", "tta", "caf", "au", "mka"):
                note += " Default compression is lossy."
            yield Route("audio", ext, spec[0], "Audio", note)
        if tracker:
            return
        for ext in ("mka", "m4a", "ogg"):
            if AUDIO[ext][1] in tools["muxers"] and copy_allowed(info, ext):
                yield Route(
                    "remux",
                    ext,
                    ext.upper() + " · audio copy",
                    "Remux",
                    "Extract one audio stream without recompression. Codec must fit the container.",
                )


def combine(files, tools):
    if not tools.get("ffmpeg"):
        return
    if all(f.kind == "audio" for f in files):
        for ext in ("wav", "flac", "mp3", "m4a"):
            if ext in audio_targets(tools):
                yield Route(
                    "join-audio",
                    ext,
                    "Join audio",
                    "Combine",
                    "Joins the first audio tracks in queue order at 48 kHz stereo.",
                )
    if all(f.kind == "video" for f in files):
        for ext in ("mp4", "mkv"):
            if ext in video_targets(tools):
                yield Route(
                    "join-video",
                    ext,
                    "Join videos",
                    "Combine",
                    "Fits the first video streams to 1280 × 720 at 30 fps. Missing audio is filled with silence.",
                )
    if sum(f.kind == "audio" for f in files) == 1 and all(
        f.kind in {"image", "camera", "audio", "codec-image"} for f in files
    ):
        for ext in ("mp4", "webm"):
            if ext in video_targets(tools):
                yield Route(
                    "soundtrack",
                    ext,
                    "Slideshow with audio",
                    "Combine",
                    "Images appear in queue order for equal durations. The audio sets the running time.",
                )


def choices(values):
    return [(v, LABEL.get(v, v.upper())) for v in values]


def stream_field(info, kind, optional=False, target=""):
    streams = info.streams(kind)
    if target in COPY_CODECS:
        streams = [s for s in streams if s["codec"] in COPY_CODECS[target][kind]]
    if kind == "subtitle":
        streams = text_subtitles(info)
    options = [
        (
            s["index"],
            " · ".join(
                str(v)
                for v in (
                    f"#{s['index']} {s['codec']}",
                    s.get("tags", {}).get("language"),
                    s.get("tags", {}).get("title"),
                    s.get("channel_layout"),
                )
                if v
            ),
        )
        for s in streams
    ]
    if optional and kind == "subtitle":
        options.insert(0, (-1, "No captions"))
    elif optional:
        options.append((-1, "No audio"))
    if options:
        yield Field(
            kind + "_stream", kind.capitalize() + " track", options[0][0], options, section="Streams"
        )


def time_fields(trim=True):
    yield Field("start", "Start (seconds)", 0.0, bounds=(0, 99999999), section="Timing")
    if trim:
        yield Field(
            "duration",
            "Length (seconds)",
            0.0,
            bounds=(0, 99999999),
            hint="0 uses the rest of the file",
            section="Timing",
        )


def audio_fields(tools, target, video=False, stream_copy=False):
    codecs = supported(tools, VIDEO[target] if video else AUDIO[target], 3 if video else 2)
    codec_options = choices(codecs)
    if stream_copy:
        codec_options.append(("copy", "Copy compatible audio unchanged"))
    if len(codec_options) > 1:
        yield Field("audio_codec", "Audio codec", codecs[0], codec_options, section="Audio")
    if any(
        c not in LOSSLESS and not c.startswith(("pcm_", "adpcm_", "libgsm", "libvo_")) for c in codecs
    ):
        yield Field(
            "bitrate",
            "Audio bitrate (kb/s)",
            0,
            bounds=(0, 1536),
            hint="0 for codec default. Only lossy encoders.",
            section="Audio",
        )
    if target not in ("gsm", "amr", "spx", "mxf"):
        yield Field(
            "sample_rate",
            "Sample rate",
            0,
            [(0, "Automatic")]
            + [
                (i, f"{i:,} Hz")
                for i in (8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000, 192000)
            ],
            section="Audio",
        )
        yield Field(
            "channels",
            "Channels",
            0,
            [(0, "Keep source"), (1, "Mono"), (2, "Stereo"), (6, "5.1"), (8, "7.1")],
            section="Audio",
        )
    yield Field(
        "normalize",
        "Loudness",
        "",
        [
            ("", "Unchanged"),
            ("-16", "Podcast · −16 LUFS"),
            ("-14", "Streaming · −14 LUFS"),
            ("-23", "Broadcast · −23 LUFS"),
        ],
        section="Audio",
    )
    yield Field("denoise", "Reduce steady background noise", False, section="Audio")


def video_fields(tools, target):
    codecs = supported(tools, VIDEO[target])
    yield Field("video_codec", "Video codec", codecs[0], choices(codecs), section="Video")
    hw = [
        name
        for name in tools.get("hardware", [])
        if any(name.split("_")[0] == HW_MAP.get(c) for c in codecs)
    ]
    if hw:
        yield Field(
            "hardware",
            "Encoding device",
            "cpu",
            [("cpu", "CPU · software")] + choices(hw),
            hint="Hardware selection overrides the video codec. CPU fallback on failure.",
            section="Video",
        )
    yield Field(
        "quality",
        "Quality",
        "balanced",
        [("high", "High fidelity"), ("balanced", "Balanced"), ("compact", "Smaller file")],
        section="Video",
        hint="Lossless codecs ignore quality.",
    )
    yield Field(
        "speed",
        "Encoding speed",
        "medium",
        choices(["fast", "medium", "slow"]),
        hint="x264, x265, VP9, SVT and NVENC",
        section="Video",
    )
    yield Field(
        "video_bitrate",
        "Video bitrate (kb/s)",
        0,
        bounds=(0, 500000),
        section="Video",
        hint="0 uses quality. Applies to lossy codecs with rate control.",
    )
    yield Field(
        "pixel_format",
        "Pixel format",
        "",
        [("", "Automatic")]
        + choices(
            ["yuv420p", "yuv420p10le", "yuv422p", "yuv422p10le", "yuv444p", "yuv444p10le", "rgb24"]
        ),
        hint="Must be compatible with encoder.",
        section="Video",
    )


def metadata_fields():
    yield Field("metadata", "Keep compatible metadata and chapters", True, section="Metadata")
    for tag in ("title", "artist", "album"):
        yield Field(
            tag, tag.capitalize(), "", hint="Blank leaves existing value unchanged", section="Metadata"
        )


def fields(info, route, tools):
    action, target = route.engine, route.target
    if action in {
        "audio",
        "video",
        "join-audio",
        "join-video",
        "frames",
        "animation",
        "still",
        "soundtrack",
    }:
        yield Field(
            "allow_damaged",
            "Attempt recovery from damaged media",
            False,
            section="Integrity",
            hint="Allows the decoder to skip errors. Missing frames or samples may change timing. Keep the original.",
        )
    if action in {"audio", "video", "extract", "remux", "frames", "still", "animation"}:
        yield from time_fields(action != "still")
    if action == "extract":
        yield from stream_field(info, "subtitle")
    if action == "audio" and info.details.get("container") == "libopenmpt":
        yield Field(
            "subsong",
            "Song number",
            0,
            bounds=(0, 2147483647),
            section="Tracker music",
            hint="0 renders all songs in order. Enter 1 for the first song, 2 for the second and so on.",
        )
    if action in {"audio", "video"} or (action == "remux" and target in AUDIO):
        yield from stream_field(info, "audio", action == "video", target if action == "remux" else "")
    if action in {"video", "frames", "still", "animation"}:
        yield from stream_field(info, "video")
    if action == "video" and text_subtitles(info) and SUB_OUTPUT.get(target) in tools["encoders"]:
        yield from stream_field(info, "subtitle", optional=True)
    if action == "video" and tools.get("accelerators"):
        yield Field(
            "decode",
            "Decoding",
            "cpu",
            [("cpu", "CPU"), ("auto", "Try hardware first")],
            section="Video",
            hint="FFmpeg chooses an available decoder. This can be slower for software filters.",
        )
    if action == "video" and "zscale" in tools.get("filters", []):
        choices_color = [("auto", "Keep source color where possible")]
        streams = [s for s in info.streams("video") if tagged_color(s)]
        if any(s["color_transfer"] not in HDR for s in streams):
            choices_color.extend(
                [("bt709", "Convert SDR to BT.709"), ("bt2020", "Convert SDR to BT.2020")]
            )
        if "tonemap" in tools["filters"] and any(s["color_transfer"] in HDR for s in streams):
            choices_color.extend([("mobius", "HDR to SDR · Möbius"), ("hable", "HDR to SDR · Hable")])
        if len(choices_color) > 1:
            yield Field(
                "color",
                "Color conversion",
                "auto",
                choices_color,
                section="Video",
                hint="Requires tagged source color. Tone mapping produces SDR BT.709 for standard displays.",
            )
    if action in {"audio", "join-audio"}:
        yield from audio_fields(tools, target)
    if action in {"video", "film", "soundtrack", "join-video"}:
        yield from video_fields(tools, target)
        if (action == "video" and info.streams("audio")) or action in {"join-video", "soundtrack"}:
            stream_copy = action == "video" and any(
                audio_copy_allowed(target, s) for s in info.streams("audio")
            )
            yield from audio_fields(tools, target, True, stream_copy)
    if action in {"audio", "video"} and info.streams("audio") and "loudnorm" in tools.get("filters", []):
        yield Field(
            "two_pass",
            "Measure loudness before normalizing",
            False,
            section="Audio",
            hint="Requires a loudness target. Uses a second pass to keep dynamics when possible.",
        )
    if action == "decode-image" and target in sample_range.INTEGER_TARGETS:
        yield from sample_range.fields(info)
    if action == "film":
        yield Field("seconds", "Video length (s)", 5.0, bounds=(0.1, 86400))
    if action in {"animation", "video", "frames", "still", "film", "decode-image"}:
        default = 640 if action == "animation" else 0
        yield Field(
            "width",
            "Width (px)",
            default,
            bounds=(0, 16384),
            hint="0 keeps aspect ratio",
            section="Geometry",
        )
        yield Field(
            "height", "Height (px)", 0, bounds=(0, 16384), hint="0 keeps aspect ratio", section="Geometry"
        )
        yield Field(
            "fit",
            "When both dimensions are set",
            "contain",
            [("contain", "Fit with padding"), ("cover", "Fill and crop"), ("stretch", "Stretch to size")],
            section="Geometry",
        )
        yield Field("rotate", "Rotate", 0, [(n, f"{n}°") for n in (0, 90, 180, 270)], section="Geometry")
        if action not in {"film", "decode-image"}:
            yield Field("crop", "Crop (W:H:X:Y)", "", hint="e.g. 640:360:0:20", section="Geometry")
            yield Field("deinterlace", "Deinterlace", False, section="Geometry")
        if action in {"animation", "video", "frames", "film"}:
            fps = {"animation": 12.0, "frames": 1.0, "film": 25.0}.get(action, 0.0)
            yield Field(
                "fps",
                "Frames per second",
                fps,
                bounds=(0 if action == "video" else 0.01, 240),
                hint="0 keeps original rate" if not fps else "",
                section="Geometry",
            )
    if action in {"video", "audio", "remux", "join-audio", "join-video", "film", "soundtrack"}:
        yield from metadata_fields()


def timing(opts):
    args = []
    if opts.get("start"):
        args += ["-ss", str(opts["start"])]
    if opts.get("duration"):
        args += ["-t", str(opts["duration"])]
    return args


def audio_window(c):
    """Render tracker state from the beginning before trimming a sustained note."""
    if c.info.details.get("container") not in {"libopenmpt", "libmodplug"}:
        return timing(c.settings), []
    start = c.settings.get("start", 0)
    length = c.settings.get("duration", 0)
    if not (start or length):
        return [], []
    trim = f"atrim=start={start}" + (f":duration={length}" if length else "")
    return [], [trim, "asetpts=PTS-STARTPTS"]


def input_args(c, file=None, extra=()):
    source = file or c.src
    info = next((item for item in c.files if item.file == source), None)
    fmt = info.details.get("raw_args", []) if info else []
    if info and info.details.get("container") == "libopenmpt":
        fmt = tracker_args("libopenmpt", c.settings.get("subsong", 0))
    return media_input(c.tools, source, [*fmt, "-threads", str(c.threads), *extra])


def segment(c):
    d = c.metrics.get("song_duration", c.info.details.get("duration", 0))
    start = c.settings.get("start", 0)
    if d and start >= d:
        raise Problem("Start time is beyond the end of this file.", "settings")
    length = c.settings.get("duration", 0)
    return min(length or d, d - start) if d else length


def ff(
    c: Context,
    args,
    dst,
    duration=0,
    report=None,
    label="Encoding",
    *,
    diagnostics=False,
    verifying=False,
):
    """Read machine progress on stdout and retain a bounded tail of diagnostics."""
    report = report or c.report
    recover = not verifying and c.settings.get("allow_damaged", False)
    if recover:
        c.warn("Recovery enabled. Damaged frames or samples may be missing. Check content and timing.")
    cmd = [
        c.tool("ffmpeg"),
        "-nostdin",
        "-hide_banner",
        "-nostats",
        *([] if recover else ["-xerror"]),
        "-loglevel",
        "info" if diagnostics else "error",
        "-progress",
        "pipe:1",
        "-y",
        "-filter_threads",
        str(c.threads),
        "-filter_complex_threads",
        str(c.threads),
        *args,
        "-threads",
        str(c.threads),
        dst,
    ]
    with (
        tempfile.TemporaryFile() as log,
        subprocess.Popen(
            [str(x) for x in cmd],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=log,
            cwd=c.work,
            creationflags=HIDDEN,
            env=env_for_child(),
        ) as proc,
    ):
        try:
            for line in proc.stdout:
                if line.startswith(b"out_time_us="):
                    value = line[12:].strip()
                    if value.isdigit():
                        elapsed = int(value) / 1e6
                        report(
                            min(0.99, elapsed / duration) if duration else 0.1,
                            f"{label}  ·  {elapsed:.1f} s",
                        )
            if proc.wait():
                log.seek(max(0, log.tell() - 8192))
                raise describe_error(log.read().decode("utf-8", "replace"))
            if recover and not diagnostics and log.tell():
                c.warn(
                    "The media engine reported errors during recovery. Inspect the result for missing content."
                )
            if diagnostics:
                log.seek(max(0, log.tell() - 16384))
                return log.read().decode("utf-8", "replace")
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            raise
        finally:
            proc.stdout.close()
    report(1, label)


def rgb_frames(c, args, limit):
    """Decode a bounded stream of FFmpeg-generated P6 frames with pipe backpressure."""
    from PIL import Image

    command = [
        c.tool("ffmpeg"),
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "error",
        "-xerror",
        "-filter_threads",
        str(c.threads),
        *args,
        "-an",
        "-sn",
        "-dn",
        "-frames:v",
        str(limit),
        "-threads",
        str(c.threads),
        "-pix_fmt",
        "rgb24",
        "-c:v",
        "ppm",
        "-f",
        "image2pipe",
        "pipe:1",
    ]
    with (
        tempfile.TemporaryFile() as log,
        subprocess.Popen(
            list(map(str, command)),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=log,
            cwd=c.work,
            creationflags=HIDDEN,
            env=env_for_child(),
        ) as proc,
    ):
        try:
            while magic := proc.stdout.readline(4):
                dimensions = proc.stdout.readline(48).strip()
                if (
                    magic != b"P6\n"
                    or not re.fullmatch(rb"\d{1,7} \d{1,7}", dimensions)
                    or proc.stdout.readline(5) != b"255\n"
                ):
                    raise Problem("FFmpeg returned an invalid sample frame.", "corrupt")
                width, height = map(int, dimensions.split())
                check_pixels(width, height)
                pixels = proc.stdout.read(3 * width * height)
                if len(pixels) != 3 * width * height:
                    raise Problem("The final video sample was incomplete.", "corrupt")
                frame = Image.frombytes("RGB", (width, height), pixels)
                del pixels
                yield frame
            if proc.wait():
                log.seek(max(0, log.tell() - 8192))
                raise describe_error(log.read().decode("utf-8", "replace"))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()


def audio_filters(settings, channels=0):
    filters = []
    if settings.get("denoise"):
        filters.append("afftdn=nf=-25")
    if settings.get("normalize"):
        # Measuring the original channel mix then downmixing can move a
        # -16 LUFS target down to -22 LUFS. Normalize the final layout.
        if channels:
            layout = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}[channels]
            filters.append(f"aformat=channel_layouts={layout}")
        filters.append(f"loudnorm=I={settings['normalize']}:TP=-1.5:LRA=11")
        if settings.get("_measured"):
            filters[-1] += settings["_measured"]
    return filters


def measure_loudness(c, duration):
    from dataclasses import replace

    s = c.settings
    if not s.get("two_pass"):
        return c
    if not s.get("normalize") or s.get("audio_stream", -1) == -1 or s.get("audio_codec") == "copy":
        raise Problem(
            "Choose an audio stream, encoder and loudness target for two-pass processing.", "settings"
        )
    channels = 1 if c.target in {"gsm", "amr", "spx"} else s.get("channels", 0)
    window, filters = audio_window(c)
    af = ",".join(filters + audio_filters(s, channels)) + ":print_format=json"
    args = [*input_args(c, extra=window), "-map", f"0:{s['audio_stream']}", "-af", af, "-f", "null"]
    log = ff(c, args, "-", duration, phase(c.report, 0, 0.35), "Measuring loudness", diagnostics=True)
    try:
        stats = json.loads(log[log.rindex("{") : log.rindex("}") + 1])
        values = {
            key: float(stats[key])
            for key in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise Problem("The first loudness pass returned no usable measurement.", "feature") from exc
    if not all(math.isfinite(v) for v in values.values()):
        raise Problem(
            "The audio is too quiet or too short to measure. Disable two-pass normalization.", "empty"
        )
    options = (
        ":measured_I={input_i}:measured_TP={input_tp}:measured_LRA={input_lra}"
        ":measured_thresh={input_thresh}:offset={target_offset}:linear=true"
    ).format(**values)
    c.metrics.update(loudness_passes=2, input_lufs=values["input_i"], input_peak_dbtp=values["input_tp"])
    return replace(c, settings={**s, "_measured": options}, report=phase(c.report, 0.35, 1))


def audio_options(c, target, video=False):
    opt = c.settings
    spec = VIDEO[target] if video else AUDIO[target]
    codec = opt.get("audio_codec") or supported(c.tools, spec, 3 if video else 2)[0]
    args = ["-c:a", codec]
    rate, channels = opt.get("sample_rate", 0), opt.get("channels", 0)
    if codec == "copy":
        stream = next(s for s in c.info.streams("audio") if s["index"] == opt["audio_stream"])
        if not audio_copy_allowed(target, stream):
            raise Problem(
                "The selected audio cannot be copied to this format. Choose an audio encoder.", "codec"
            )
        if rate or channels or opt.get("normalize") or opt.get("denoise") or opt.get("bitrate"):
            raise Problem(
                "Audio copy cannot change bitrate, channels, sample rate or sound. Reset the audio settings.",
                "settings",
            )
        c.metrics["copied_audio"] = stream["codec"]
        return args
    c.metrics["audio_encoder"] = codec
    if target in {"gsm", "amr", "spx"}:
        rate, channels = (8000 if target == "gsm" else 16000), 1
    if target == "mxf":
        rate = 48000
    if target == "amr":
        args += ["-b:a", "23850"]
    elif codec not in LOSSLESS and not codec.startswith(("pcm_", "adpcm_")) and target != "gsm":
        if opt.get("bitrate"):
            args += ["-b:a", f"{opt['bitrate']}k"]
        elif codec == "libmp3lame":
            args += ["-q:a", "2"]
        elif codec == "aac":
            args += ["-b:a", "192k"]
        elif codec == "libopus":
            args += ["-b:a", "128k"]
        elif codec == "libvorbis":
            args += ["-q:a", "5"]
    if target == "voc" and codec == "pcm_u8":
        c.warn(
            "8-bit VOC can round the sample rate and change pitch. Select 16-bit PCM for accurate timing."
        )
    af = (audio_window(c)[1] if c.route.engine == "audio" else []) + audio_filters(opt, channels)
    if af:
        if c.route.engine not in {"join-audio", "join-video"}:
            args.extend(["-af", ",".join(af)])
        if opt.get("normalize") and not rate:
            rate = 48000
    if rate:
        args.extend(["-ar", str(rate)])
    if channels:
        args.extend(["-ac", str(channels)])
    return args


def pixel_format(c, encoder):
    """Check explicit choices before encoding. Verify the decoded result separately."""
    requested = c.settings.get("pixel_format")
    source = selected_video(c)
    source_format = source.get("pix_fmt", "")
    hdr = source.get("color_transfer") in HDR and c.settings.get("color", "auto") == "auto"
    default = {"prores_ks": "yuv422p10le", "qtrle": "rgb24", "mjpeg": "yuvj420p"}.get(encoder, "yuv420p")
    preserve = encoder == "ffv1" and source_format and c.settings.get("color", "auto") == "auto"
    if not requested and not hdr and not preserve and c.settings.get("color") != "bt2020":
        return default
    text = run([c.tool("ffmpeg"), "-hide_banner", "-h", "encoder=" + encoder], timeout=15).decode(
        "utf-8", "replace"
    )
    match = re.search(r"Supported pixel formats:\s*([^\r\n]+)", text)
    supported_formats = set(match.group(1).split()) if match else set()
    if requested:
        pixel = requested
    elif preserve and source_format in supported_formats:
        pixel = source_format
    elif default == "yuv422p10le":
        pixel = default
    elif {"yuv420p10le", "p010le"} & supported_formats:
        pixel = "yuv420p10le"
    else:
        pixel = default
    if pixel == "yuv420p10le" and "p010le" in supported_formats and pixel not in supported_formats:
        pixel = "p010le"
    if requested and supported_formats and pixel not in supported_formats:
        raise Problem(
            f"{encoder} cannot encode {requested}. Choose Automatic pixel format or another encoder.",
            "codec",
        )
    if hdr:
        c.warn(
            "HDR mastering and dynamic metadata may change on re-encode. Use stream copy to retain the bitstream."
        )
        if not any(part in pixel for part in ("10", "12", "16")):
            c.warn(
                "The output pixel format has limited precision for HDR. Consider a 10-bit encoder or tone mapping."
            )
    if preserve and pixel != source_format:
        c.warn(
            "FFV1 compression is lossless after pixel conversion. The selected pixel layout differs from the source."
        )
    return pixel


def video_options(c, target, hw="cpu"):
    s = c.settings
    v = s.get("video_codec") or supported(c.tools, VIDEO[target])[0]
    if hw != "cpu":
        v = hw
    args = ["-c:v", v]
    quality = s.get("quality", "balanced")
    speed = s.get("speed", "medium")
    q = {"high": 17, "balanced": 22, "compact": 28}[quality]
    b = s.get("video_bitrate")
    pixel = pixel_format(c, v)
    if v in ("libx264", "libx265"):
        args.extend(["-preset", speed])
        if v == "libx265":
            args.extend(["-x265-params", f"pools={c.threads}:log-level=error"])
    elif v.endswith("_nvenc"):
        args.extend(["-preset", {"fast": "p2", "medium": "p4", "slow": "p6"}[speed]])
    elif v == "libsvtav1":
        args.extend(
            [
                "-preset",
                {"fast": "11", "medium": "8", "slow": "5"}[speed],
                "-svtav1-params",
                f"lp={c.threads}",
            ]
        )
    elif v.startswith("libvpx"):
        args.extend(["-cpu-used", {"fast": "5", "medium": "3", "slow": "1"}[speed]])
    if v == "prores_ks":
        args += ["-profile:v", {"high": "3", "balanced": "2", "compact": "1"}[quality]]
    elif v not in LOSSLESS:
        if b:
            args += ["-b:v", f"{b}k"]
        elif v in ("libx264", "libx265", "libsvtav1", "libaom-av1", "libvpx", "libvpx-vp9"):
            args += ["-crf", str(q if v in ("libx264", "libx265") else q + 7)]
            if v.startswith(("libvpx", "libaom")):
                args += ["-b:v", "0"]
        elif v.endswith("_nvenc"):
            args += ["-rc", "vbr", "-cq", str(q), "-b:v", "0"]
        elif hw != "cpu":
            args += ["-b:v", "6M"]
        elif target == "mxf":
            args += ["-b:v", "50M"]
        else:
            args += ["-q:v", str({"high": 2, "balanced": 4, "compact": 8}[quality])]
    if v == "libx265" and target in ("mov", "mp4", "m4v"):
        args += ["-tag:v", "hvc1"]
    return [*args, "-pix_fmt", pixel]


def color_filters(c):
    choice = c.settings.get("color", "auto")
    if choice == "auto":
        return []
    stream = selected_video(c)
    if not tagged_color(stream):
        raise Problem(
            "The selected track has incomplete color tags. Choose automatic color handling.", "settings"
        )
    hdr = stream["color_transfer"] in HDR
    if choice in {"mobius", "hable"}:
        if not hdr:
            raise Problem("Tone mapping requires a video track marked PQ or HLG.", "settings")
        c.warn("HDR highlights were tone-mapped to SDR BT.709. Check brightness and saturation.")
        return [
            "zscale=transfer=linear:npl=100",
            "format=gbrpf32le",
            f"tonemap={choice}:desat=2",
            "zscale=p=bt709:t=bt709:m=bt709:r=tv:dither=error_diffusion",
        ]
    if hdr:
        raise Problem("Choose an HDR tone mapping method for this track.", "settings")
    if choice == "bt2020":
        return ["zscale=p=bt2020:t=bt2020-10:m=bt2020nc:r=tv:dither=error_diffusion"]
    return ["zscale=p=bt709:t=bt709:m=bt709:r=tv:dither=error_diffusion"]


def geometry(c, size=None):
    s = c.settings
    ops = []
    iw, ih = size or (c.info.details.get("width"), c.info.details.get("height"))
    if s.get("deinterlace"):
        ops.append("yadif")
    if crop := s.get("crop"):
        if not re.fullmatch(r"\d{1,5}:\d{1,5}:\d{1,5}:\d{1,5}", crop):
            raise Problem("Crop must use width:height:x:y, in pixels.", "settings")
        w, h, x, y = map(int, crop.split(":"))
        if not w or not h or w + x > c.info.details["width"] or h + y > c.info.details["height"]:
            raise Problem("Crop extends beyond the frame.", "settings")
        ops.append("crop=" + crop)
        iw, ih = w, h
    if s.get("rotate"):
        ops.append({90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}[s["rotate"]])
        if s["rotate"] in (90, 270):
            iw, ih = ih, iw
    w, h = s.get("width"), s.get("height")
    fit = s.get("fit", "stretch")
    if iw and ih and (w or h):
        # Bound the intermediate resize too. Cover may be much larger than its final crop.
        if not w or not h or fit == "cover":
            scale = max((w or 0) / iw, (h or 0) / ih)
            check_pixels(math.ceil(iw * scale), math.ceil(ih * scale))
    if c.route.engine in {"encode-image", "decode-image", "develop"} and iw and ih:
        if bool(w) != bool(h):
            w, h = w or max(1, round(h * iw / ih)), h or max(1, round(w * ih / iw))
            fit = "stretch"
        c.metrics.update(width=w or iw, height=h or ih)
    if w and h:
        check_pixels(w, h)
    if w or h:
        if w and h and fit in {"cover", "contain"}:
            mode = "decrease" if fit == "contain" else "increase"
            ops.append(f"scale={w}:{h}:flags=lanczos:force_original_aspect_ratio={mode}:reset_sar=1")
            ops.append(f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2" if fit == "contain" else f"crop={w}:{h}")
        else:
            ops.append(f"scale={w or -2}:{h or -2}:flags=lanczos")
        ops.append("setsar=1")
    if s.get("fps"):
        ops.append(f"fps={s['fps']}")
    if c.route.engine in ("video", "film"):
        ops.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
    if c.route.engine == "video":
        ops.extend(color_filters(c))
    return ops


def metadata(s):
    args = []
    if not s.get("metadata", True):
        args += ["-map_metadata", "-1", "-map_chapters", "-1"]
    for key in ("artist", "title", "album"):
        if val := s.get(key):
            args.extend(["-metadata", f"{key}={val}"])
    return args


def finalize_video(c, args, duration, has_audio=True, report=None):
    target = c.target
    requested = c.settings.get("hardware", "cpu")
    for hw in [requested, "cpu"] if requested != "cpu" else ["cpu"]:
        try:
            opts = video_options(c, target, hw)
            if has_audio:
                opts.extend(audio_options(c, target, video=True))
            if target in ("mp4", "m4v", "mov"):
                opts.extend(["-movflags", "+faststart"])
            ff(
                c,
                [*args, *opts, *metadata(c.settings), "-f", VIDEO[target][1]],
                c.output,
                duration,
                report,
            )
            c.metrics["video_encoder"] = opts[1]
            return
        except Problem as exc:
            if hw == "cpu" or exc.code in ("disk", "access", "protected"):
                raise
            c.warn(f"{hw} failed. Used the selected CPU encoder instead.")


def encode_audio(c, source, duration, report=None, chapters=None):
    opts = audio_options(c, c.target)
    args = input_args(c, source)
    if chapters:
        args += ["-protocol_whitelist", "file", "-f", "ffmetadata", "-i", chapters, "-map_chapters", "1"]
    ff(
        c,
        [*args, "-map", "0:a:0", *opts, *metadata(c.settings), "-f", AUDIO[c.target][1]],
        c.output,
        duration,
        report,
    )


def pack_frames(c: Context, pattern: str, dst: Path, start=0.85):
    frames = sorted(c.work.glob(pattern))
    if not frames:
        raise Problem("No frames were produced. Check the selected range.", "empty")
    with zipfile.ZipFile(dst, "w", allowZip64=True) as z:
        for i, item in enumerate(frames):
            z.write(item, item.name)
            item.unlink()
            c.report(start + (1 - start) * (i + 1) / len(frames), "Packaging frames")
    c.metrics["frames"] = len(frames)


def combine_media(c):
    if len(c.files) > 100:
        raise Problem("Join up to 100 media inputs at a time to limit concurrent decoders.", "limit")
    if c.route.engine == "soundtrack":
        from .images import first_image, rgb_flat

        audio = next(f for f in c.files if f.kind == "audio")
        duration = audio.details["duration"]
        if not duration:
            raise Problem("A known audio duration is needed to time the slides.", "invalid")
        from PIL import ImageOps

        images = [f for f in c.files if f.kind != "audio"]
        # Only generated names are permitted in this temporary sequence.
        for i, im in enumerate(images):
            frame = ImageOps.pad(rgb_flat(first_image(im, c.tools)), (1280, 720), color="black")
            frame.save(c.work / f"slide{i:05d}.png")
            c.report(0.15 * (i + 1) / len(images), "Preparing slides")
        millis = max(1, math.ceil(duration * 1000))
        args = [
            "-protocol_whitelist",
            "file",
            "-f",
            "image2",
            "-framerate",
            f"{len(images) * 1000}/{millis}",
            "-i",
            "slide%05d.png",
            *input_args(c, audio.file),
            "-map",
            "0:v",
            "-map",
            "1:a:0",
            "-t",
            str(duration),
            "-vf",
            "fps=25",
            "-shortest",
        ]
        return finalize_video(c, args, duration, True, phase(c.report, 0.15, 1))
    video = c.route.engine == "join-video"
    args, filters, pads = [], [], []
    total = 0
    for i, f in enumerate(c.files):
        args += input_args(c, f.file)
        d = f.details.get("duration", 0)
        total += d
        if video:
            v = f.streams("video")[0]["index"]
            filters.append(
                f"[{i}:{v}]scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:"
                f"(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,setpts=PTS-STARTPTS[v{i}]"
            )
            pads.append(f"[v{i}]")
        if f.streams("audio"):
            filters.append(
                f"[{i}:a:0]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a{i}]"
            )
        elif d:
            filters.append(f"anullsrc=r=48000:cl=stereo:d={d}[a{i}]")
        else:
            raise Problem("All silent clips must have a known duration.", "invalid")
        pads.append(f"[a{i}]")
    af = audio_filters(c.settings, c.settings.get("channels", 0))
    filters.append(
        "".join(pads)
        + f"concat=n={len(c.files)}:v={int(video)}:a=1"
        + ("[vo]" if video else "")
        + ("[mix]" if af else "[ao]")
    )
    if af:
        filters.append("[mix]" + ",".join(af) + "[ao]")
    args += ["-filter_complex", ";".join(filters), "-map", "[ao]"]
    if video:
        return finalize_video(c, [*args, "-map", "[vo]"], total)
    ff(
        c,
        [*args, *audio_options(c, c.target), *metadata(c.settings), "-f", AUDIO[c.target][1]],
        c.output,
        total,
    )


def execute(c: Context):
    action, target, s = c.route.engine, c.target, c.settings
    if action in {"soundtrack", "join-video", "join-audio"}:
        return combine_media(c)
    if action == "film":
        from .images import first_image, rgb_flat

        source = c.work / "still.png"
        rgb_flat(first_image(c.info, c.tools)).save(source)
        args = [
            "-protocol_whitelist",
            "file",
            "-loop",
            "1",
            "-framerate",
            str(s["fps"]),
            "-i",
            source,
            "-t",
            str(s["seconds"]),
            "-vf",
            ",".join(geometry(c)),
        ]
        return finalize_video(c, args, s["seconds"], False)
    if "subsong" in s:
        c.metrics["subsong"] = s["subsong"]
        if s["subsong"]:
            from ..detect import probe

            selected = probe(c.src, c.tools, tracker_args("libopenmpt", s["subsong"]))
            c.metrics["song_duration"] = selected["duration"]
    duration = segment(c)
    c = measure_loudness(c, duration)
    decode = ["-hwaccel", "auto"] if s.get("decode") == "auto" else []
    if action == "decode-image" and sample_range.float_format(c.info):
        depth = 16 if target in {"png", "tiff"} else 8
        args = sample_range.render_args(c.info, c.tools, c.work, s, c.threads, depth, c.warn)
    else:
        window = audio_window(c)[0] if action == "audio" else timing(s)
        args = input_args(c, extra=[*decode, *window])
    if action == "audio":
        opts = audio_options(c, target)
        return ff(
            c,
            [*args, "-map", f"0:{s['audio_stream']}", *opts, *metadata(s), "-f", AUDIO[target][1]],
            c.output,
            duration,
        )
    if action == "extract":
        return ff(
            c,
            [*args, "-map", f"0:{s['subtitle_stream']}", "-c:s", {"vtt": "webvtt"}.get(target, target)],
            c.output,
            duration,
            label="Extracting subtitles",
        )
    if action == "remux":
        stream = f"0:{s['audio_stream']}" if target in AUDIO else "0"
        mux = (AUDIO if target in AUDIO else VIDEO)[target][1]
        return ff(
            c,
            [*args, "-map", stream, "-c", "copy", *metadata(s), "-f", mux],
            c.output,
            duration,
            label="Copying streams",
        )
    args += ["-map", f"0:{s.get('video_stream', 'v:0')}"]
    filters = geometry(c)
    if action == "animation" and target == "gif":
        filters.append("split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a")
    if filters:
        args += ["-vf", ",".join(filters)]
    if action == "video":
        if s["audio_stream"] != -1:
            args += ["-map", f"0:{s['audio_stream']}"]
        if s.get("subtitle_stream", -1) != -1:
            args += ["-map", f"0:{s['subtitle_stream']}", "-c:s", SUB_OUTPUT[target]]
            c.warn("The selected subtitle track was converted. Fonts, layout and styling can change.")
        return finalize_video(c, args, duration, s["audio_stream"] != -1)
    if action == "animation":
        if target == "webp":
            args += ["-c:v", "libwebp_anim", "-quality", "84"]
        return ff(c, [*args, "-loop", "0"], c.output, duration)
    if action == "frames":
        if duration and duration * s["fps"] > 50000:
            raise Problem(
                "This selection exceeds 50,000 frames. Reduce the frame rate or trim the clip.", "limit"
            )
        if target == "jpg":
            args += ["-q:v", "2"]
        ff(
            c,
            [*args, "-frames:v", "50001"],
            c.work / f"frame-%07d.{target}",
            duration,
            phase(c.report, 0, 0.85),
        )
        if (c.work / f"frame-0050001.{target}").exists():
            raise Problem("More than 50,000 frames. Trim the source before retrying.", "limit")
        return pack_frames(c, f"frame-*.{target}", c.output)
    if target == "jpg":
        args += ["-q:v", "2"]
    return ff(c, [*args, "-frames:v", "1", "-update", "1"], c.output, duration)
