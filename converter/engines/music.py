"""Standard MIDI file inspection and local preview synthesis.

A MIDI score has no audio. Keep note events separate from synthesized sound and
label the built-in oscillator as such. FluidSynth can use a user's own bank.
"""

from __future__ import annotations

import csv
import json
import math
import wave
from collections import defaultdict

from ..domain import Field, Problem, Route, phase
from ..process import run
from ..safety import check_size, local_file
from . import media
from .captions import safe_csv

ENGINES = {"score", "synth"}


def routes(info, tools):
    if info.kind != "midi":
        return
    yield Route("score", "json", "MIDI events", "Data", "Track events, ticks and metadata.")
    yield Route("score", "csv", "MIDI event list", "Data")
    for ext in ("wav", "mp3", "flac", "ogg", "opus"):
        if ext == "wav" or ext in media.audio_targets(tools):
            yield Route(
                "synth",
                ext,
                ext.upper() + " · synthesize",
                "Render MIDI",
                "Generates sound from notes. The built-in oscillator ignores instrument programs and does not emulate a General MIDI bank.",
            )


def fields(info, route, tools):
    if route.engine == "synth":
        opts = [("soft", "Soft harmonics"), ("sine", "Sine"), ("bright", "Bright harmonics")]
        if tools.get("fluidsynth"):
            opts.append(("bank", "FluidSynth · SoundFont"))
        yield Field("synth", "Sound", "soft", opts)
        if tools.get("fluidsynth"):
            yield Field("bank", "SoundFont path", "", hint="Required for FluidSynth (.sf2 or .sf3)")
        if route.target != "wav":
            yield from media.audio_fields(tools, route.target)


def render(c, score, dst):
    import numpy as np

    rate = 44100
    active = defaultdict(list)
    pedal = set()
    waiting = set()
    release = []
    last, elapsed = 0, 0.0
    timbre = c.settings["synth"]
    length = score.length
    if length <= 0 or length > 4 * 3600:
        raise Problem("Synthesizer requires a positive score length up to four hours.", "limit")
    with wave.open(str(dst), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", "not compressed"))

        def write_until(end):
            nonlocal last
            while last < end:
                stop = min(last + 16384, end)
                t = np.arange(last, stop, dtype=np.float64) / rate
                signal = np.zeros(len(t))
                if len(active) + len(release) > 512:
                    raise Problem("MIDI polyphony exceeds the synthesis budget.", "limit")
                for note, voices in active.items():
                    for start, gain in voices:
                        signal += voice(t, start, note[1], gain)
                for start, key, gain, off in release:
                    signal += voice(t, start, key, gain) * np.maximum(0, 1 - (t - off) / 0.115)
                release[:] = [v for v in release if v[3] + 0.115 > t[-1]]
                out.writeframesraw((np.tanh(signal) * 31500).astype("<i2").tobytes())
                last = stop

        def voice(t, start, key, gain):
            age = t - start
            arg = age * (2 * math.pi * 440 * 2 ** ((key - 69) / 12))
            wave_data = np.sin(arg)
            if timbre != "sine" and key < 111:
                wave_data += np.sin(arg * 2) * 0.24
                if timbre == "bright":
                    wave_data += np.sin(arg * 3) * 0.4 + np.sin(arg * 4) * 0.14
            return wave_data * gain * np.minimum(1, age * 120) * (0.58 + 0.42 * np.exp(-age * 5))

        def release_note(note):
            for start, gain in active.pop(note, []):
                release.append((start, note[1], gain, last / rate))
            waiting.discard(note)

        for i, msg in enumerate(score):
            elapsed += msg.time
            write_until(round(elapsed * rate))
            if i % 100 == 0:
                c.report(0.8 * elapsed / length, "Synthesizing MIDI")
            if msg.type in ("note_on", "note_off"):
                note = msg.channel, msg.note
                if msg.type == "note_on" and msg.velocity:
                    release_note(note)
                    active[note].append((last / rate, msg.velocity / 320))
                elif msg.channel in pedal:
                    waiting.add(note)
                else:
                    release_note(note)
            elif msg.type == "control_change" and msg.control == 64:
                if msg.value > 63:
                    pedal.add(msg.channel)
                else:
                    pedal.discard(msg.channel)
                    for note in list(waiting):
                        if note[0] == msg.channel:
                            release_note(note)
        for note in list(active):
            release_note(note)
        write_until(last + int(0.12 * rate))


def execute(c):
    import mido

    check_size(c.src, 32 << 20)
    with c.src.open("rb") as f:
        score = mido.MidiFile(file=f)
    if c.route.engine == "score":
        tracks = [[msg.dict() for msg in track] for track in score.tracks]
        if c.target == "json":
            c.output.write_text(
                json.dumps(
                    dict(type=score.type, ticks_per_beat=score.ticks_per_beat, tracks=tracks),
                    indent=2,
                    default=list,
                ),
                encoding="utf-8",
            )
        else:
            with c.output.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["track", "tick", "event", "properties"])
                for i, track in enumerate(tracks):
                    tick = 0
                    for event in track:
                        tick += event.pop("time")
                        writer.writerow(
                            [i + 1, tick, safe_csv(event.pop("type")), json.dumps(event, default=list)]
                        )
        return
    if score.type == 2:
        raise Problem("Asynchronous MIDI type 2 requires individual track rendering.", "feature")
    file = c.output if c.target == "wav" else c.work / "mixer.wav"
    if c.settings["synth"] == "bank":
        bank = local_file(c.settings["bank"])
        if bank.suffix.lower() not in (".sf2", ".sf3"):
            raise Problem("Choose a local SF2 or SF3 SoundFont.", "settings")
        run(
            [c.tool("fluidsynth"), "-ni", "-F", file, "-r", "44100", bank, c.src],
            cwd=c.work,
            timeout=3600,
        )
    else:
        render(c, score, file)
    if c.target != "wav":
        media.encode_audio(c, file, score.length, phase(c.report, 0.8, 1))
