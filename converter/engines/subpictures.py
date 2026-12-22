"""Decode subtitle displays from local SUP, VobSub pairs and selected container tracks."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..domain import Problem
from ..safety import MAX_FRAMES, MAX_PART, check_size, local_file

PGS = "hdmv_pgs_subtitle"
DVD = "dvd_subtitle"
CODECS = {PGS: "pgssub", DVD: "dvdsub"}
READERS = {"sup": "sup", "vobsub": "vobsub", "matroska": "matroska", "mpegts": "mpegts"}
INDEX = b"# VobSub index file"
MAX_PLANE = 17_000_000
MAX_PACKET = 32 << 20


def reader(details):
    return READERS.get(details.get("container", "").split(",")[0])


def streams(info):
    if not reader(info.details):
        return []
    return [s for s in info.streams("subtitle") if s["codec"] in CODECS]


def pair_file(file):
    if file.suffix.lower() not in {".sub", ".idx"}:
        raise Problem("Keep the matching .idx and .sub filenames together for VobSub.", "missing")
    other = file.with_suffix(".sub" if file.suffix.lower() == ".idx" else ".idx")
    try:
        if other.is_symlink() or other.is_junction() or local_file(other) != other:
            raise Problem("Use ordinary local VobSub files in the same folder.", "path")
        stat = other.stat()
    except FileNotFoundError as exc:
        raise Problem(f"VobSub also needs {other.name} beside this file.", "missing") from exc
    return other, (stat.st_size, stat.st_mtime_ns)


def check_pair(info):
    _, stamp = pair_file(info.file)
    if tuple(info.details.get("companion", ())) != stamp:
        raise Problem(
            "The matching subtitle file changed. Remove this pair and import it again.", "changed"
        )


def vobsub_details(file):
    other, stamp = pair_file(file)
    idx, sub = (file, other) if file.suffix.lower() == ".idx" else (other, file)
    check_size(idx, 16 << 20)
    size = sub.stat().st_size
    with sub.open("rb") as f:
        if f.read(4) != b"\0\0\1\xba":
            raise Problem("The companion SUB has no MPEG pack header.", "corrupt")
    index = idx.read_bytes()
    if not index.startswith(INDEX) or b"\x00" in index:
        raise Problem("The companion IDX has no VobSub header.", "corrupt")
    tracks = []
    count = 0
    for line in index.splitlines():
        if line.startswith(b"id:"):
            tag = re.fullmatch(rb"id:\s*([a-zA-Z0-9_-]{1,20}),\s*index:\s*(\d{1,2})\s*", line)
            if not tag or int(tag[2]) >= 32 or len(tracks) >= 32:
                raise Problem("Invalid VobSub language track.", "corrupt")
            number = int(tag[2])
            if any(t["id"] == number for t in tracks):
                raise Problem("Repeated VobSub track ID.", "corrupt")
            tracks.append(
                dict(
                    type="subtitle",
                    index=len(tracks),
                    id=number,
                    codec=DVD,
                    tags={"language": tag[1].decode("ascii")},
                    cues=0,
                )
            )
        elif line.startswith(b"timestamp:"):
            event = re.fullmatch(
                rb"timestamp:\s*\d{1,2}:[0-5]\d:[0-5]\d:\d{3},\s*filepos:\s*([a-f0-9A-F]{1,16})\s*", line
            )
            if not event or int(event[1], 16) >= size or not tracks:
                raise Problem("A VobSub timestamp or image position is invalid.", "corrupt")
            tracks[-1]["cues"] += 1
            count += 1
            if count > MAX_FRAMES * 4:
                raise Problem("Too many VobSub index entries.", "limit")
    if not count:
        raise Problem("This VobSub index has no caption positions.", "empty")
    return dict(container="vobsub", streams=[s for s in tracks if s["cues"]], companion=list(stamp))


def inspect(file, head):
    if head.startswith(INDEX) or (
        file.suffix.lower() == ".sub"
        and head.startswith(b"\0\0\1\xba")
        and file.with_suffix(".idx").exists()
    ):
        return "vobsub", vobsub_details(file)
    if head.startswith(b"PG") and len(head) >= 13 and head[10] in {0x16, 0x14, 0x15, 0x17, 0x80}:
        length = int.from_bytes(head[11:13], "big")
        if head[10] == 0x16 and length >= 11 and 13 + length <= len(head):
            w, h = int.from_bytes(head[13:15], "big"), int.from_bytes(head[15:17], "big")
            bounds(w, h)
            return "sup", dict(
                container="sup", streams=[dict(type="subtitle", index=0, codec=PGS)], width=w, height=h
            )
    return None


def bounds(w, h):
    if min(w, h) < 1 or max(w, h) > 8192 or w * h > MAX_PLANE:
        raise Problem("Invalid or excessive subtitle picture dimensions.", "limit")


def require(ok):
    if not ok:
        raise Problem("Damaged or incomplete subtitle picture data.", "corrupt")


def check_sup(path):
    """FFmpeg can return EOF on truncated sectors. Check standalone SUP framing."""
    size = path.stat().st_size
    check_size(path, MAX_PART)
    displaying = False
    with path.open("rb") as stream:
        count = 0
        while stream.tell() < size:
            header = stream.read(13)
            require(len(header) == 13 and header.startswith(b"PG"))
            kind = header[10]
            if kind == 0x16:
                require(not displaying)
                displaying = True
                count += 1
                if count > MAX_FRAMES * 3:
                    raise Problem("Too many subtitle display sets.", "limit")
            else:
                require(displaying)
            if kind == 0x80:
                displaying = False
            length = int.from_bytes(header[11:13], "big")
            require(stream.tell() + length <= size)
            stream.seek(length, 1)
    require(not displaying)


class Palettes:
    """PyAV exposes packed indices only. Read the color controls before decoding."""

    def __init__(self):
        self.selected = 0
        self.height = 1080
        self.maps = {}
        self.in_display = False

    def update(self, data):
        pos = 0
        while pos < len(data):
            require(pos + 3 <= len(data))
            kind = data[pos]
            length = int.from_bytes(data[pos + 1 : pos + 3], "big")
            pos += 3
            payload = data[pos : pos + length]
            require(len(payload) == length)
            pos += length
            if kind == 0x16:
                require(length >= 11)
                self.height = int.from_bytes(payload[2:4], "big")
                bounds(int.from_bytes(payload[0:2], "big"), self.height)
                if payload[7] & 0x80:
                    self.maps.clear()
                self.selected = payload[9]
                self.in_display = True
                offset = 11
                for _ in range(payload[10]):
                    require(offset + 8 <= length)
                    if payload[offset + 3] & 0x80:
                        raise Problem("Cropped PGS composition objects are unsupported.", "feature")
                    offset += 8
            elif kind == 0x14:
                require(length >= 2 and (length - 2) % 5 == 0 and length <= 1282)
                colors = self.maps.setdefault(payload[0], {})
                for j in range(2, length, 5):
                    slot, y, cr, cb, alpha = payload[j : j + 5]
                    colors[slot] = ycbcr(y, cr, cb, self.height > 576) + (alpha,)
            elif kind == 0x15:
                require(length >= 4)
                if payload[3] & 0x80:
                    require(length >= 11)
                    bounds(int.from_bytes(payload[7:9], "big"), int.from_bytes(payload[9:11], "big"))
            elif kind == 0x80:
                require(not length)
                self.in_display = False

    def selected_colors(self):
        return self.maps.get(self.selected, {})


def ycbcr(y, cr, cb, hd):
    # Limited-range Y'CbCr. SUP records store the red difference first.
    red, blue = (0.2126, 0.0722) if hd else (0.299, 0.114)
    luma = (y - 16) * 255 / 219
    r = luma + (cr - 128) * 2 * (1 - red) * 255 / 224
    b = luma + (cb - 128) * 2 * (1 - blue) * 255 / 224
    g = (luma - red * r - blue * b) / (1 - red - blue)
    return tuple(max(0, min(255, round(value))) for value in (r, g, b))


def dvd_colors(extra, data, warn):
    require(len(data) >= 4 and int.from_bytes(data[:2], "big") == len(data))
    colors = alpha = None
    pos = int.from_bytes(data[2:4], "big")
    require(pos >= 4)
    for _ in range(64):
        require(pos + 4 <= len(data))
        following = int.from_bytes(data[pos + 2 : pos + 4], "big")
        current = pos
        pos += 4
        while pos < len(data):
            cmd = data[pos]
            pos += 1
            if cmd == 0xFF:
                break
            if cmd in {0, 1, 2}:
                continue
            if cmd in {3, 4}:
                require(pos + 2 <= len(data))
                value = int.from_bytes(data[pos : pos + 2], "big")
                pos += 2
                if cmd == 3:
                    if colors is not None and colors != value:
                        warn("Only the first DVD color map was used.")
                    if colors is None:
                        colors = value
                elif alpha is None or not alpha:
                    alpha = value
                elif value != alpha:
                    warn("Animated DVD transparency was flattened.")
            elif cmd in {5, 6}:
                pos += 6 if cmd == 5 else 4
            else:
                raise Problem("This DVD subtitle uses unsupported display effects.", "feature")
        else:
            raise Problem("Missing DVD display command terminator.", "corrupt")
        if following == current:
            break
        require(following >= pos)
        pos = following
    else:
        raise Problem("Too many DVD display controls.", "limit")
    require(colors is not None and alpha is not None)
    match = re.search(rb"(?im)^palette:\s*([0-9a-f ,\t]+)", extra or b"")
    codes = [v.strip() for v in match[1].split(b",")] if match else []
    if len(codes) != 16 or not all(re.fullmatch(rb"[A-Fa-f0-9]{6}", value) for value in codes):
        raise Problem("This DVD subtitle requires its original 16-color palette.", "feature")
    return {
        i: tuple(bytes.fromhex(codes[colors >> (4 * i) & 15].decode("ascii")))
        + ((alpha >> (4 * i) & 15) * 17,)
        for i in range(4)
    }


@dataclass
class Display:
    start: float
    end: float | None
    x: int
    y: int
    image: object
    estimated: bool = False


def compose(rects, colors):
    from PIL import Image

    require(0 < len(rects) <= 64)
    left = min(r.x for r in rects)
    top = min(r.y for r in rects)
    w = max(r.x + r.width for r in rects) - left
    h = max(r.y + r.height for r in rects) - top
    bounds(w, h)
    require(left >= 0 and top >= 0 and left + w <= 8192 and top + h <= 8192)
    require(sum(r.width * r.height for r in rects) <= 2 * MAX_PLANE)
    result = Image.new("RGBA", (w, h))
    palette = bytes(channel for i in range(256) for channel in colors.get(i, (0, 0, 0, 0)))
    for rect in rects:
        bounds(rect.width, rect.height)
        require(rect.type == b"bitmap" and rect.planes and rect.planes[0].index == 0)
        indexes = bytes(rect.planes[0])
        require(len(indexes) == rect.width * rect.height)
        frame = Image.frombytes("P", (rect.width, rect.height), indexes)
        require(all(not count or index in colors for index, count in enumerate(frame.histogram())))
        frame.putpalette(palette, rawmode="RGBA")
        result.alpha_composite(frame.convert("RGBA"), (rect.x - left, rect.y - top))
    return left, top, result


def displays(info, stream, warn):
    import av

    mode = reader(info.details)
    if not mode:
        raise Problem("Choose a supported container with subtitle pictures.", "direction")
    path = info.file
    options = {
        "protocol_whitelist": "file",
        "format_whitelist": {"matroska": "matroska,webm", "vobsub": "vobsub,mpeg"}.get(mode, mode),
    }
    if mode == "vobsub":
        check_pair(info)
        path = path.with_suffix(".idx")
        options["sub_name"] = str(path.with_suffix(".sub"))
    elif mode == "sup":
        check_sup(path)
    try:
        with av.open(str(path), mode="r", format=mode, container_options=options) as source:
            track = next((s for s in source.streams.subtitles if s.index == stream["index"]), None)
            if (
                not track
                or track.codec_context.name != CODECS[stream["codec"]]
                or mode == "vobsub"
                and track.id != stream["id"]
            ):
                raise Problem(
                    "Cannot match the original subtitle track. Import the files again.", "changed"
                )
            yield from timeline(source, track, info, stream, warn)
    except av.FFmpegError as exc:
        raise Problem("The selected subtitle data could not be decoded.", "corrupt", str(exc)) from exc


def timeline(source, track, info, stream, warn):
    pgs = stream["codec"] == PGS
    palette = Palettes()
    previous = None
    origin = (source.start_time or 0) / 1e6 if info.kind in {"video", "audio"} else 0
    active = 0
    payload_size = 0
    last = -1
    decoded_count = 0
    for packet in source.demux(track):
        if not packet.size:
            continue
        payload_size += packet.size
        if packet.size > MAX_PACKET or payload_size > MAX_PART:
            raise Problem("Subtitle track exceeds the packet or total size limit.", "limit")
        data = bytes(packet)
        if pgs:
            palette.update(data)
        else:
            dvd = dvd_colors(track.codec_context.extradata, data, warn)
        decoded = track.codec_context.decode2(packet)
        if decoded is None:
            if not pgs:
                raise Problem("The DVD subtitle has no complete image.", "corrupt")
            continue
        decoded_count += 1
        require(decoded.pts is not None and abs(decoded.pts) < 10**15)
        start = round(decoded.pts / 1e6 - origin + decoded.start_display_time / 1000, 6)
        if start < 0:
            warn("Subtitle times before the video start were clipped.")
            start = 0
        if start < last:
            raise Problem("Subtitle times do not increase in display order.", "corrupt")
        last = start
        if previous is not None:
            if previous.end is None or previous.end > start:
                previous.end = start
            if previous.end > previous.start:
                yield previous
            else:
                warn("A subtitle replaced at the same instant has no visible duration.")
            previous = None
        if not decoded.rects:
            continue
        active += 1
        if active > MAX_FRAMES:
            raise Problem("Too many subtitle pictures. Split the track into shorter parts.", "limit")
        x, y, image = compose(decoded.rects, palette.selected_colors() if pgs else dvd)
        if not image.getbbox():
            warn("A fully transparent subtitle display was treated as a clear event.")
            continue
        end = None
        if decoded.start_display_time < decoded.end_display_time < 0xFFFFFFFF:
            end = round(decoded.pts / 1e6 - origin + decoded.end_display_time / 1000, 6)
        elif packet.duration and packet.duration > 0 and packet.time_base:
            end = round(start + float(packet.duration * packet.time_base), 6)
        previous = Display(start, end, x, y, image)
    if pgs and palette.in_display:
        raise Problem("Incomplete final PGS display.", "corrupt")
    if stream.get("cues") and decoded_count != stream["cues"]:
        raise Problem("The number of DVD pictures differs from its index.", "corrupt")
    if previous is not None:
        if previous.end is None or previous.end <= previous.start:
            previous.end = round(previous.start + 3.0, 6)
            previous.estimated = True
            warn("The final subtitle has no stop time. Its duration was estimated at three seconds.")
        yield previous
