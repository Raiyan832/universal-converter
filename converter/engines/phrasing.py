"""Group time-aligned words for reading without rewriting the recognized text."""

from __future__ import annotations

import re


def visible(text):
    return re.sub(r"\s+", "", text)


def word_text(words):
    return "".join(word["text"] for word in words).strip()


def span(words, text, speaker):
    segment = dict(start=words[0]["start"], end=words[-1]["end"], text=text, words=words)
    if speaker:
        segment["speaker"] = speaker
    if all("probability" in w for w in words):
        segment["confidence"] = round(sum(w["probability"] for w in words) / len(words), 4)
    return segment


def split_words(cue, settings):
    """Keep words intact. Prefer fewer than two lines per subtitle and break at pauses."""
    subtitles = settings["segment_mode"] == "subtitles"
    lines = [[]]
    start = cue["words"][0]["start"]
    speaker = None
    for word in cue["words"]:
        name = word.get("speaker", cue.get("speaker"))
        if lines[-1]:
            new_segment = name != speaker
            if subtitles:
                exceeds_width = len(word_text([*lines[-1], word])) > settings["line_length"]
                new_segment |= (
                    word["end"] - start > settings["cue_length"]
                    or word["start"] - lines[-1][-1]["end"] > 1.2
                    or (exceeds_width and len(lines) == 2)
                )
                if not new_segment and exceeds_width:
                    lines.append([])
            if new_segment:
                yield span([w for line in lines for w in line], "\n".join(map(word_text, lines)), speaker)
                start = word["start"]
                lines = [[]]
        speaker = name
        lines[-1].append(word)
    yield span([w for line in lines for w in line], "\n".join(map(word_text, lines)), speaker)


def split_cues(cues, settings, warn):
    result = []
    for cue in cues:
        parts = list(split_words(cue, settings)) if cue.get("words") else []
        if (
            not parts
            or any(s["end"] <= s["start"] or not s["text"] for s in parts)
            or "".join(visible(s["text"]) for s in parts) != visible(cue["text"])
        ):
            # Some recognition engines omit punctuation or special tokens in the word array.
            warn("Word timing could not reproduce every segment. Kept the affected segments intact.")
            result.append(cue)
        else:
            if cue.get("rechecked"):
                for part in parts:
                    part["rechecked"] = True
            result.extend(parts)
    return sorted(result, key=lambda s: s["start"])


def paragraphs(cues):
    """Join nearby consecutive phrases for the same speaker, retaining timed words."""
    result = []
    for cue in cues:
        if result:
            prior = result[-1]
            if (
                prior.get("speaker") == cue.get("speaker")
                and prior.get("rechecked") == cue.get("rechecked")
                and 0 <= cue["start"] - prior["end"] <= 1.5
                and len(prior["text"]) + len(cue["text"]) <= 540
                and cue["end"] - prior["start"] <= 45
            ):
                space = "" if re.match(r"[\u3000-\u9fff]", cue["text"]) else " "
                text = prior["text"] + space + cue["text"]
                if prior.get("words") and cue.get("words"):
                    merged = span(prior["words"] + cue["words"], text, prior.get("speaker"))
                    merged.update(start=prior["start"], end=cue["end"])
                else:
                    merged = dict(start=prior["start"], end=cue["end"], text=text)
                    if prior.get("speaker"):
                        merged["speaker"] = prior["speaker"]
                if prior.get("rechecked"):
                    merged["rechecked"] = True
                result[-1] = merged
                continue
        result.append(cue)
    return result
