"""Find sustained voice without aligned text. Never replace a first-pass word."""

from __future__ import annotations

from bisect import bisect_right

RATE = 16000
MIN_GAP = 2.0
MIN_VOICED = 1.5
PAD = 0.4


def open_intervals(cues, start, end):
    """Use word boundaries where available, otherwise the full utterance."""
    units = (word for cue in cues for word in (cue.get("words") or [cue]))
    cursor = start
    for a, b in sorted((unit["start"], unit["end"]) for unit in units):
        if min(end, a) - cursor >= MIN_GAP:
            yield cursor, min(end, a)
        cursor = max(cursor, b)
    if end - cursor >= MIN_GAP:
        yield cursor, end


def candidates(intervals, voices):
    """Intersect sorted, disjoint ranges. Leave out long silences around each passage."""
    i = 0
    for left, right in intervals:
        while i < len(voices) and voices[i][1] <= left:
            i += 1
        first = last = None
        active = 0
        j = i
        while j < len(voices) and voices[j][0] < right:
            begin, stop = voices[j]
            j += 1
            a, b = max(begin, left), min(stop, right)
            # Do not seed a new phrase with the tail of a neighboring word.
            if (begin < left or stop > right) and b - a < PAD:
                continue
            # Only a silence long enough to be a gap in its own right
            # separates phrases. Include short adjacent responses.
            if last is not None and a - last >= MIN_GAP:
                if active >= MIN_VOICED:
                    yield max(left, first - PAD), min(right, last + PAD)
                first = None
                active = 0
            if first is None:
                first = a
            last = b
            active += b - a
        if active >= MIN_VOICED:
            yield max(left, first - PAD), min(right, last + PAD)


def detect(samples, offset, cues):
    """A separate, unpadded Silero pass leaves the recognition filter unchanged."""
    intervals = list(open_intervals(cues, offset, offset + len(samples) / RATE))
    if not intervals:
        return []
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    options = VadOptions(min_silence_duration_ms=250, speech_pad_ms=0)
    spans = get_speech_timestamps(samples, options)
    voices = [(offset + s["start"] / RATE, offset + s["end"] / RATE) for s in spans]
    return [dict(start=round(a, 3), end=round(b, 3)) for a, b in candidates(intervals, voices)]


def usable(cues, gap):
    """Reject weak, overlapping, incomplete or displaced second-pass readings."""
    if not cues:
        return False
    cursor = gap["start"]
    words = []
    for cue in cues:
        if (
            not cursor <= cue["start"] < cue["end"] <= gap["end"]
            or not cue.get("words")
            or cue["avg_logprob"] < -1
            or cue["no_speech_probability"] > 0.60
        ):
            return False
        words.extend(cue["words"])
        cursor = cue["end"]
    # A single recognized fragment at one edge does not resolve a long gap.
    return (
        sum(w["probability"] for w in words) / len(words) >= 0.60
        and cues[0]["start"] - gap["start"] <= 1.5
        and gap["end"] - cues[-1]["end"] <= 1.5
        and not any(open_intervals(cues, gap["start"], gap["end"]))
    )


def attach(cues, gaps):
    """Attach hints after grouping, near their original channel and position."""
    if not gaps:
        return
    timelines = {None: [(cue["start"], i) for i, cue in enumerate(cues)]}
    for i, cue in enumerate(cues):
        if name := cue.get("speaker"):
            timelines.setdefault(name, []).append((cue["start"], i))
    for gap in gaps:
        timeline = timelines.get(f"Channel {gap.get('channel')}", timelines[None])
        index = max(0, bisect_right(timeline, (gap["start"], len(cues))) - 1)
        cues[timeline[index][1]].setdefault("speech_gaps", []).append(gap)
