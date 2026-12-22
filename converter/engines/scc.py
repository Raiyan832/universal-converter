"""Scenarist SCC captions. Keep transport frames separate from visible cue times."""

from __future__ import annotations

import re
import textwrap
import unicodedata
from dataclasses import dataclass, field

from ..domain import Field, Problem

HEADER = "Scenarist_SCC V1.0"
RATE = 30000 / 1001
LINE = re.compile(r"(\d{2}):(\d\d):(\d\d)([:;])(\d\d)\s+(.+)")
WORD = re.compile(r"[0-9a-fA-F]{4}")
ROWS = (11, None, 1, 2, 3, 4, 12, 13, 14, 15, 5, 6, 7, 8, 9, 10)
BASIC = {i: chr(i) for i in range(0x20, 0x80)}
BASIC.update(
    dict(zip((0x2A, 0x5C, 0x5E, 0x5F, 0x60, 0x7B, 0x7C, 0x7D, 0x7E, 0x7F), "áéíóúç÷Ññ█", strict=True))
)
SIMPLE = {c: i for i, c in BASIC.items()}
EXTRA = {}
for _a, _b, _characters in (
    (0x11, 0x30, "®°½¿™¢£♪à\u00a0èâêîôû"),
    (0x12, 0x20, "ÁÉÓÚÜü‘¡*’—©℠•“”ÀÂÇÈÊËëÎÏïÔÙùÛ«»"),
    (0x13, 0x20, "ÃãÍÌìÒòÕõ{}\\^_|~ÄäÖöß¥¤│ÅåØø┌┐└┘"),
):
    EXTRA.update({(_a, n): c for n, c in enumerate(_characters, _b)})
SPECIAL = {v: k for k, v in EXTRA.items()}


def fields():
    yield Field(
        "drop_frame",
        "SCC timecode",
        True,
        [(True, "29.97 drop-frame"), (False, "29.97 non-drop")],
        section="Broadcast",
        hint="CC1 pop-on. Allow time before each cue to load hidden text.",
    )
    yield Field(
        "scc_wrap",
        "Wrap long lines at word boundaries",
        True,
        section="Broadcast",
        hint="Each display row holds up to 32 characters. Overlaps are unsupported.",
    )


def parse_clock(match):
    h, m, s, f = map(int, match.group(1, 2, 3, 5))
    drop = match[4] == ";"
    if h >= 24 or m >= 60 or s >= 60 or f >= 30 or (drop and m % 10 and s == 0 and f < 2):
        raise Problem("Invalid or skipped SCC timecode label.", "corrupt")
    minutes = h * 60 + m
    index = (minutes * 60 + s) * 30 + f
    return index - 2 * (minutes - minutes // 10) if drop else index


def stamp(index, drop):
    if index < 0:
        raise Problem(
            "The caption needs more loading time before it appears. Delay it or use WebVTT.", "settings"
        )
    if drop:
        tens, remainder = divmod(index, 17982)
        index += 18 * tens + 2 * max(0, (remainder - 2) // 1798)
    seconds, frames = divmod(index, 30)
    minutes, s = divmod(seconds, 60)
    h, m = divmod(minutes, 60)
    if h >= 24:
        raise Problem("An SCC clock exceeds one day. Trim the source or use WebVTT.", "feature")
    return f"{h:02d}:{m:02d}:{s:02d}{';' if drop else ':'}{frames:02d}"


def _words(text, strict):
    lines = iter(text.lstrip("\ufeff \t\r\n").splitlines())
    if next(lines, "").strip() != HEADER:
        raise Problem("Missing Scenarist SCC header.", "corrupt")
    next_frame = 0
    drop = None
    for line_number, line in enumerate(lines, 2):
        if not line.strip():
            continue
        match = LINE.fullmatch(line.strip())
        if not match:
            raise Problem(f"Invalid caption time or data on SCC line {line_number}.", "corrupt")
        at = parse_clock(match)
        if at < next_frame:
            raise Problem("SCC transmission records overlap or are out of order.", "corrupt")
        if drop is not None and drop != match[4]:
            raise Problem("SCC uses inconsistent drop-frame clocks.", "corrupt")
        drop = match[4]
        for index, piece in enumerate(re.finditer(r"\S+", match[6])):
            token = piece[0]
            if not WORD.fullmatch(token):
                raise Problem(f"Invalid data word on SCC line {line_number}.", "corrupt")
            a, b = bytes.fromhex(token)
            if strict and not (a.bit_count() % 2 and b.bit_count() % 2):
                raise Problem(
                    f"Parity error on SCC line {line_number}. Check the original or disable parity checking.",
                    "corrupt",
                )
            next_frame = at + index + 1
            if next_frame > (2589408 if drop == ";" else 2592000):
                raise Problem("SCC data exceeds one timecode day.", "feature")
            yield at + index, a & 127, b & 127


@dataclass
class _Screen:
    rows: dict = field(default_factory=dict)
    row: int = 15
    col: int = 0

    def put(self, letter):
        if self.col >= 32:
            self.col = 31
        line = self.rows.setdefault(self.row, [" "] * 32)
        line[self.col] = letter
        self.col += 1

    def backspace(self):
        if self.col:
            self.col -= 1
            if self.row in self.rows:
                self.rows[self.row][self.col] = " "

    def content(self):
        lines = ["".join(self.rows[r]).strip() for r in sorted(self.rows)]
        return "\n".join(line for line in lines if line)


def read(text, options):
    """Flatten the selected service. Emit a roll-up line once, when it advances."""
    service = options.get("scc_channel", 1)
    current = 1
    visible = _Screen()
    hidden = _Screen()
    mode = "pop"
    start = None
    cues = []
    previous = None
    last = 0

    def flush(frame):
        nonlocal start
        line = visible.content()
        if start is not None and line:
            if frame <= start:
                raise Problem("Overlapping SCC records produce invalid display timing.", "corrupt")
            cues.append(dict(start=start / RATE, end=frame / RATE, text=line))
        start = None

    for frame, a, b in _words(text, options.get("scc_parity", True)):
        last = max(last, frame)
        if 0x10 <= a < 0x20:
            current = 2 if a & 8 else 1
            if previous == (frame - 1, a, b):
                previous = None
                continue
            previous = (frame, a, b)
        else:
            previous = None
        if current != service or (a == 0 and b == 0):
            continue
        screen = hidden if mode == "pop" else visible
        control = a & 0x17
        if 0x10 <= a < 0x20 and 0x40 <= b <= 0x7F:
            row = ROWS[2 * (a & 7) + ((b >> 5) & 1)]
            if row:
                screen.row = row
                screen.col = (b & 14) * 2 if b & 16 else 0
        elif 0x10 <= a < 0x20 and (control, b) in EXTRA:
            if control != 0x11:
                screen.backspace()
            screen.put(EXTRA[control, b])
        elif 0x10 <= a < 0x20 and control in (0x14, 0x15):
            if b == 0x20:
                mode = "pop"
            elif b == 0x21:
                screen.backspace()
            elif b == 0x24 and screen.row in screen.rows:
                screen.rows[screen.row][screen.col :] = [" "] * (32 - screen.col)
            elif b in (0x25, 0x26, 0x27, 0x29, 0x2A, 0x2B):
                new_mode = "roll" if b < 0x29 else "paint" if b == 0x29 else "text"
                if mode != new_mode:
                    flush(frame)
                    visible = _Screen()
                mode = new_mode
            elif b == 0x2C or (b == 0x2D and mode == "roll"):
                flush(frame)
                visible = _Screen()
            elif b == 0x2E:
                hidden = _Screen()
            elif b == 0x2F:
                flush(frame)
                visible, hidden = hidden, visible
                mode = "pop"
                if visible.content():
                    start = frame
        elif 0x10 <= a < 0x20 and control == 0x17 and b in (33, 34, 35):
            screen.col = min(31, screen.col + b - 32)
        elif 0x10 <= a < 0x20 and control == 0x11 and 0x20 <= b < 0x30:
            screen.put(" ")
        elif a >= 32 or a == 0:
            if mode == "text":
                continue
            for n in (a, b):
                if n >= 32:
                    screen.put(BASIC[n])
        if mode in {"roll", "paint"} and start is None and visible.rows:
            start = frame
    if start is not None and visible.content():
        flush(last + round(3 * RATE))
        cues[-1]["estimated_end"] = True
    if not cues:
        raise Problem(
            f"No visible captions on CC{service}. Try the other channel or check the source.", "empty"
        )
    return cues


def _word(a, b):
    def odd(n):
        return n | (0x80 if not n.bit_count() % 2 else 0)

    return bytes((odd(a), odd(b))).hex()


def _command(a, b):
    return (_word(a, b),) * 2


def _encode(lines, number):
    # Resume caption loading and erase the non-displayed memory.
    yield _command(0x14, 0x20)
    yield _command(0x14, 0x2E)
    for row, line in enumerate(lines, 16 - len(lines)):
        index = ROWS.index(row)
        yield _command(0x10 + index // 2, 0x40 + 32 * (index % 2))
        pending = None
        for position, char in enumerate(line):
            if char in SIMPLE:
                if pending is None:
                    pending = SIMPLE[char]
                else:
                    yield (_word(pending, SIMPLE[char]),)
                    pending = None
                continue
            if char not in SPECIAL:
                raise Problem(
                    f"SCC cannot store {char!r} at caption {number}. Use WebVTT or edit the text.",
                    "feature",
                )
            a, b = SPECIAL[char]
            if a == 0x11 and position and line[position - 1] == char:
                # Some decoders collapse a run of the same special code into one
                # character. Resume loading between consecutive pairs.
                yield _command(0x14, 0x20)
            if a != 0x11:
                # CEA-608 extended codes replace the preceding basic character.
                base = unicodedata.normalize("NFD", char)[0]
                fallback = SIMPLE.get(base, ord("?"))
                yield (_word(pending, fallback) if pending is not None else _word(fallback, 0),)
            elif pending is not None:
                yield (_word(pending, 0),)
            pending = None
            yield _command(a, b)
        if pending is not None:
            yield (_word(pending, 0),)


def _layout(text, number, wrap):
    lines = []
    for line in unicodedata.normalize("NFC", text).splitlines():
        line = line.strip()
        if len(line) > 32 and wrap:
            lines.extend(
                textwrap.wrap(
                    line,
                    width=32,
                    break_long_words=False,
                    break_on_hyphens=False,
                    expand_tabs=False,
                    replace_whitespace=False,
                )
            )
        elif line:
            lines.append(line)
    if not lines or len(lines) > 15 or any(len(line) > 32 for line in lines):
        raise Problem(
            f"Caption {number} must fit 1 to 15 SCC rows of 32 characters each. Shorten it or use WebVTT.",
            "settings",
        )
    return lines


def _preload(groups, start, floor, clear, number):
    """Schedule backwards. A clear may interrupt loading but never split a repeated control."""
    edge = start
    placed = []
    for group in reversed(groups):
        if clear is not None and edge > clear and edge - len(group) < clear + 2:
            edge = clear
        edge -= len(group)
        if edge < floor:
            raise Problem(
                f"Caption {number} needs more time to load into SCC. Delay it, shorten the text or use WebVTT.",
                "settings",
            )
        placed.append((edge, group))
    if clear is not None:
        placed.append((clear, _command(0x14, 0x2C)))
    words = []
    first = 0
    for index, group in sorted(placed):
        if words and index != first + len(words):
            yield first, words
            words = []
        if not words:
            first = index
        words.extend(group)
    yield first, words


def write(c, cues, labeled):
    drop = c.settings.get("drop_frame", True)
    floor = 0
    end = None
    expected = []
    changed = False
    with c.output.open("x", encoding="ascii", newline="\r\n") as output:

        def send(frame, words):
            output.write(f"{stamp(frame, drop)}\t{' '.join(words)}\n\n")

        output.write(HEADER + "\n\n")
        for number, cue in enumerate(cues, 1):
            start = round(cue["start"] * RATE)
            finish = round(cue["end"] * RATE)
            if finish - start < 2:
                raise Problem(f"Caption {number} must last at least two SCC frames.", "settings")
            if end is not None and (start < end or start == end + 1):
                raise Problem(
                    f"Caption {number} overlaps another or leaves a one-frame gap. Join the times, allow a larger gap or use WebVTT.",
                    "settings",
                )
            text = labeled(cue)
            lines = _layout(text, number, c.settings.get("scc_wrap", True))
            visible = "\n".join(lines)
            changed |= text != visible
            expected.append(dict(start=start / RATE, end=finish / RATE, text=visible))
            groups = list(_encode(lines, number))
            for frame, words in _preload(groups, start, floor, end if end != start else None, number):
                send(frame, words)
            # End Of Caption swaps the displayed and hidden screens on the first word.
            send(start, _command(0x14, 0x2F))
            floor = start + 2
            end = finish
        stamp(end + 1, drop)
        send(end, _command(0x14, 0x2C))
    if read(c.output.read_text("ascii"), {}) != expected:
        raise Problem(
            "SCC display text or timing changed. Use WebVTT or review the captions.", "verification"
        )
    c.metrics.update(fps=RATE, drop_frame=drop)
    c.warn("SCC stores CC1 pop-on captions with frame-rounded times. Check the result before broadcast.")
    if changed:
        c.warn("SCC text was wrapped or normalized to fit the display.")
