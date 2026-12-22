"""Qt-facing state machine. All visible state changes happen on the UI thread."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from .. import client
from ..domain import Cancelled, Info, Problem, Request, Result, Route
from ..registry import combined_routes, fields, reason, routes

PREFERENCES = dict(
    theme="System",
    workers=2,
    threads=min(4, os.cpu_count() or 1),
    memory=8192,
    timeout=0,
    history=True,
    directory="",
    previews=True,
    recursive=True,
)
LIMITS = {"workers": (1, 8), "threads": (1, 128), "memory": (512, 131072), "timeout": (0, 43200)}
THEMES = ("System", "Light", "Dark")
ACTIVE = {"Queued", "Converting", "Stopping"}
ENDING = {"Complete", "Failed", "Cancelled"}


def preferences(journal):
    valid = PREFERENCES.copy()
    values = journal.get("preferences", {})
    for name, fallback in PREFERENCES.items():
        value = values.get(name, fallback)
        if (
            type(value) is not type(fallback)
            or (name in LIMITS and not LIMITS[name][0] <= value <= LIMITS[name][1])
            or (name == "theme" and value not in THEMES)
            or (
                name == "directory"
                and value
                and ("\0" in value or not Path(value).is_absolute() or value.startswith(("\\\\", "//")))
            )
        ):
            journal.invalid_preferences.add("preferences")
        else:
            valid[name] = value
    if "preferences" in journal.invalid_preferences and "history" not in values:
        valid["history"] = False
    if type(values.get("history", False)) is not bool:
        valid["history"] = False
    return valid


class Tasks(QObject):
    """One signal bridge for blocking work. Signals queue callbacks to the GUI thread."""

    ready = Signal(object, object, object)

    def __init__(self):
        super().__init__()
        self.pool = ThreadPoolExecutor(12, thread_name_prefix="converter")
        self.ready.connect(self.deliver)

    def submit(self, task, done):
        future = self.pool.submit(task)

        def result(f):
            try:
                data = f.result()
            except Exception as exc:
                self.ready.emit(done, None, exc)
            else:
                self.ready.emit(done, data, None)

        future.add_done_callback(result)
        return future

    @Slot(object, object, object)
    def deliver(self, fn, data, error):
        fn(data, error)


@dataclass(eq=False)
class Entry:
    paths: list[Path]
    intent: str = ""
    raw: list = field(default_factory=list)
    sources: list[Info] = field(default_factory=list)
    route: Route | None = None
    opts: dict = field(default_factory=dict)
    stem: str = ""
    directory: str = ""
    state: str = "Reading"
    progress: float = 0.0
    message: str = ""
    detail: str = ""
    category: str = ""
    result: Result | None = None
    event: threading.Event = field(default_factory=threading.Event)
    job_id: str = ""
    request: Request | None = None
    thumbnail: str = ""
    preview_started: bool = False
    restore: dict | None = None

    @property
    def name(self):
        return (
            self.paths[0].name
            if len(self.paths) == 1
            else f"{len(self.paths)} files · {self.paths[0].name}"
        )

    @property
    def info(self):
        return self.sources[0] if self.sources else None

    @property
    def editing(self):
        return self.state not in ACTIVE and self.state != "Reading"

    @property
    def recognizes_speech(self):
        return self.route and (
            self.route.engine == "transcribe"
            or (self.route.engine == "lecture" and self.info and self.info.kind == "video")
        )

    def choices(self, tools):
        if not self.info:
            return []
        return (
            routes(self.info, tools) if len(self.sources) == 1 else combined_routes(self.sources, tools)
        )


def default_route(info: Info, choices, intent):
    available = {r.key: r for r in choices if not r.requires}
    if intent:
        if intent in available:
            return available[intent]
        selected = next((r for r in available.values() if r.engine == intent), None)
        if selected:
            return selected
    candidates = {
        "pdf": ["document:txt" if info.details.get("excerpt", "").strip() else "ocr:pdf", "pdf:png"],
        "document": ["office:pdf", "document:pdf", "document:docx"],
        "slides": ["office:pdf", "document:pdf"],
        "ebook": ["document:pdf"],
        "image": [
            "encode-image:tiff" if info.fmt == "png" else "encode-image:png",
            "image:webp" if info.fmt == "png" else "image:png",
        ],
        "codec-image": ["decode-image:png"],
        "camera": ["develop:tiff", "image:tiff"],
        "text": ["document:pdf"],
        "mail": ["document:pdf"],
        "audio": ["audio:wav" if info.fmt == "mp3" else "audio:mp3"],
        "video": ["video:mp4"],
        "subtitle": ["captions:vtt" if info.fmt == "srt" else "captions:srt"],
        "bitmap-subtitle": ["bitmap:srt", "bitmap:zip"],
        "transcript": ["captions:docx"],
        "table": ["table:xlsx" if info.fmt in {"csv", "tsv"} else "table:csv"],
        "data": ["data:yaml" if info.fmt == "json" else "data:json", "table:csv"],
        "archive": ["archive:tar.gz" if info.fmt == "zip" else "archive:zip"],
        "midi": ["synth:wav"],
    }
    for key in candidates.get(info.kind, []):
        if key in available:
            return available[key]
    return next(iter(available.values()), None)


def expand_paths(paths, recursive):
    result, issues = [], []
    for path in paths:
        if str(path).startswith(("\\\\", "//")):
            issues.append(f"Use a local copy of {path.name}.")
            continue
        if not path.is_dir():
            result.append(path)
            continue

        def failed(exc):
            issues.append(str(exc))

        for root, dirs, files in os.walk(path, onerror=failed, followlinks=False):
            folder = Path(root)
            dirs[:] = sorted(
                name
                for name in dirs
                if recursive
                and not name.startswith(".uconvert-")
                and not (folder / name).is_symlink()
                and not (folder / name).is_junction()
            )
            result.extend(folder / f for f in sorted(files) if not (folder / f).is_symlink())
    if any(p.suffix.lower() == ".idx" for p in result):
        # VobSub is one logical input. Only group a pair when both signatures
        # match. MicroDVD text files can use the same SUB suffix.
        from ..engines.subpictures import INDEX
        from ..safety import local_file

        candidates = set(result)
        paired = set()
        for path in candidates:
            if path.suffix.lower() != ".idx" or path.with_suffix(".sub") not in candidates:
                continue
            sub = path.with_suffix(".sub")
            try:
                if local_file(path) != path or local_file(sub) != sub:
                    continue
                with path.open("rb") as idx_file, sub.open("rb") as sub_file:
                    if idx_file.read(len(INDEX)) == INDEX and sub_file.read(4) == b"\0\0\1\xba":
                        paired.add(sub)
            except (OSError, Problem):
                continue
        result = [p for p in result if p not in paired]
    return result, issues


class Controller(QObject):
    changed = Signal(object)
    rows_changed = Signal()
    stats = Signal()
    capabilities = Signal()
    alert = Signal(str)
    progress_changed = Signal(object, float, str)
    history_changed = Signal()
    imported = Signal(object)

    def __init__(self, journal, tasks):
        super().__init__()
        self.journal = journal
        self.tasks = tasks
        self.prefs = preferences(journal)
        self.directory = self.prefs["directory"]
        self.tools = {}
        self.entries = []
        self._members = set()
        self.rows_changed.connect(self._refresh_members)
        self._stats_timer = QTimer(self)
        self._stats_timer.setSingleShot(True)
        self._stats_timer.timeout.connect(self.stats.emit)
        self.scans = deque()
        self.reading = 0
        self.folders = 0
        self.paused = False
        self.discovering = False
        self.closing = False
        self.progress_changed.connect(self._progress)

    def _refresh_members(self):
        self._members = set(self.entries)

    def _stats_soon(self):
        if not self._stats_timer.isActive():
            self._stats_timer.start(35)

    def _history(self, fn, *args):
        try:
            return fn(*args)
        except (sqlite3.Error, OSError) as exc:
            self.alert.emit(
                f"Could not access local history or settings. Conversion will continue. {exc}"
            )
            return None

    def discover(self):
        if self.discovering:
            return
        self.discovering = True
        self.capabilities.emit()
        self.tasks.submit(lambda: client.call("discover", {}), self._tools)

    def _tools(self, tools, error):
        self.discovering = False
        if error:
            self.alert.emit(f"Engine discovery failed. {error}")
        else:
            self.tools = tools
            for item in self.entries:
                if item.info and item.editing and item.state != "Complete":
                    choices = item.choices(self.tools)
                    if not item.route or item.route.key not in {r.key for r in choices if not r.requires}:
                        item.route = default_route(item.info, choices, item.intent)
                        item.opts.clear()
                        item.state = "Ready" if item.route else "Unavailable"
                        item.message = "" if item.route else reason(item.info, self.tools)
                        self.changed.emit(item)
        self.capabilities.emit()
        self.drain_scans()
        self.stats.emit()

    def import_paths(self, paths, intent="", raw=None):
        if not paths:
            return
        self.folders += 1
        self.stats.emit()

        def finish(result, error):
            self.folders -= 1
            if error:
                self.alert.emit(str(error))
                self.stats.emit()
                return
            found, issues = result
            if issues:
                self.alert.emit(f"{len(issues)} import issue(s). {issues[0]}")
            if not found:
                self.alert.emit("No local files found.")
                self.stats.emit()
            self.add_entries([Entry([p], intent, [raw]) for p in found])

        self.tasks.submit(
            lambda: expand_paths([Path(p).absolute() for p in paths], self.prefs["recursive"]), finish
        )

    def add_entries(self, entries):
        if self.closing or not entries:
            return
        self.entries.extend(entries)
        self.scans.extend(entries)
        self.rows_changed.emit()
        self.imported.emit(entries[0])
        self.drain_scans()
        self.stats.emit()

    def restore(self, spec):
        item = Entry([Path(p) for p in spec["paths"]], raw=spec.get("raw") or [], restore=spec)
        self.add_entries([item])

    def drain_scans(self):
        while self.tools and not self.closing and self.reading < 3 and self.scans:
            item = self.scans.popleft()
            if item not in self._members:
                continue
            self.reading += 1

            def task(e=item):
                return [
                    client.inspect(path, self.tools, e.raw[i] if i < len(e.raw) else None, e.event)
                    for i, path in enumerate(e.paths)
                ]

            self.tasks.submit(task, lambda data, exc, e=item: self._inspected(e, data, exc))

    def _inspected(self, item, data, error):
        self.reading -= 1
        if item in self._members:
            if error:
                self.failure(item, error)
            else:
                item.sources = data
                choices = item.choices(self.tools)
                item.route = default_route(item.info, choices, item.intent)
                item.state = "Ready" if item.route else "Unavailable"
                item.message = "" if item.route else reason(item.info, self.tools)
                if item.intent and (
                    not item.route or item.intent not in {item.route.engine, item.route.key}
                ):
                    item.route = None
                    item.state = "Unavailable"
                    item.message = "This task is unavailable for the selected file. Choose an output or check Engines."
                if item.restore:
                    saved = item.restore
                    item.directory = saved["directory"]
                    item.stem = saved["stem"]
                    item.route = next(
                        (r for r in choices if r.key == saved["route"] and not r.requires), None
                    )
                    item.opts = self.shared_options(item, saved["options"]) if item.route else {}
                    if not item.route:
                        item.state = "Unavailable"
                        item.message = "The original output is unavailable. Select another."
                    item.restore = None
            self.changed.emit(item)
        self.drain_scans()
        if self.scans or self.reading:
            self._stats_soon()
        else:
            self.stats.emit()

    def combine(self, items, route):
        if len(items) < 2 or any(
            i not in self._members or i.state != "Ready" or len(i.paths) != 1 for i in items
        ):
            self.alert.emit("The selection changed. Select the ready files again.")
            return
        entry = Entry(
            [i.paths[0] for i in items], sources=[i.info for i in items], route=route, state="Ready"
        )
        entry.raw = [i.info.details.get("raw_spec") for i in items]
        at = self.entries.index(items[0])
        selected = set(items)
        self.entries[:] = [e for e in self.entries if e not in selected]
        self.entries.insert(at, entry)
        self.rows_changed.emit()
        self.imported.emit(entry)
        self.stats.emit()

    def split(self, item):
        at = self.entries.index(item)
        entries = []
        for info in item.sources:
            entry = Entry([info.file], sources=[info], state="Ready", raw=[info.details.get("raw_spec")])
            entry.route = default_route(info, routes(info, self.tools), "")
            if not entry.route:
                entry.state = "Unavailable"
            entries.append(entry)
        self.entries[at : at + 1] = entries
        self.rows_changed.emit()
        self.imported.emit(entries[0])
        self.stats.emit()

    def shared_options(self, item, opts):
        applicable = {}
        for spec in fields(item.info, item.route, self.tools):
            if spec.key in opts:
                try:
                    applicable[spec.key] = spec.validate(opts[spec.key])
                except Problem:
                    pass
        return applicable

    def edit(self, item, route=None, opts=None):
        if not item.editing:
            return
        if route:
            if not item.route or route.key != item.route.key:
                item.opts = {}
            item.route = route
        if opts is not None:
            item.opts = opts
        if item.route:
            item.state = "Ready"
            item.result = None
            item.progress = 0
            item.message = item.detail = item.category = ""
        self.changed.emit(item)
        self._stats_soon()

    def remove(self, items):
        selected = {i for i in items if i.state not in ACTIVE and i in self._members}
        for item in selected:
            item.event.set()
        self.entries[:] = [e for e in self.entries if e not in selected]
        self.rows_changed.emit()
        self.stats.emit()

    @property
    def active(self):
        return [e for e in self.entries if e.state in ACTIVE]

    @property
    def running(self):
        return [e for e in self.entries if e.state in {"Converting", "Stopping"}]

    def enqueue(self, items):
        selected = []
        for item in items:
            if item not in self._members or not item.route or not item.info or item.state != "Ready":
                continue
            item.event = threading.Event()
            options = {**item.opts, "threads": self.prefs["threads"]}
            item.request = Request(
                item.sources, item.route.key, item.directory or self.directory, item.stem, options
            )
            item.state = "Queued"
            item.progress = 0
            item.message = ""
            selected.append(item)
        ids = None
        if self.prefs["history"]:
            ids = self._history(self.journal.start_many, [i.request for i in selected])
        for item, job_id in zip(selected, ids or [""] * len(selected), strict=True):
            item.job_id = job_id
            self.changed.emit(item)
        self.pump()
        self.history_changed.emit()

    def pump(self):
        if not self.paused and not self.closing:
            count = len(self.running)
            transcribing = any(e.recognizes_speech for e in self.running)
            for item in self.entries:
                if count >= self.prefs["workers"]:
                    break
                if item.state != "Queued":
                    continue
                if item.recognizes_speech:
                    if transcribing:
                        continue
                    transcribing = True
                count += 1
                item.state = "Converting"
                item.message = "Starting"
                self._history(self.journal.state, item.job_id, "Converting")
                self.changed.emit(item)
                tools = self.tools

                def work(e=item, t=tools):
                    def progress(v, msg):
                        self.progress_changed.emit(e, v, msg)

                    return client.convert(
                        e.request,
                        t,
                        progress,
                        e.event,
                        timeout=self.prefs["timeout"] * 60,
                        memory_mb=self.prefs["memory"],
                    )

                self.tasks.submit(work, lambda data, exc, e=item: self.finished(e, data, exc))
        self.stats.emit()

    @Slot(object, float, str)
    def _progress(self, item, value, msg):
        if item.state == "Converting":
            item.progress = max(item.progress, value)
            item.message = msg
            self.changed.emit(item)

    def failure(self, item, error):
        item.state = "Cancelled" if isinstance(error, Cancelled) else "Failed"
        item.progress = 0
        item.message = str(error)
        item.detail = getattr(error, "detail", "")
        item.category = getattr(error, "code", "io")

    def finished(self, item, result, error):
        if error:
            self.failure(item, error)
        else:
            item.result = result
            item.state = "Complete"
            item.progress = 1
            item.message = "\n".join(result.warnings)
        self._history(self.journal.state, item.job_id, item.state, result, item.message)
        self.changed.emit(item)
        self.history_changed.emit()
        self.pump()

    def cancel(self, items):
        cancelled = []
        for item in items:
            if item.state == "Queued":
                item.state = "Cancelled"
                item.message = "Cancelled before starting."
                cancelled.append(item.job_id)
            elif item.state == "Converting":
                item.event.set()
                item.state = "Stopping"
                item.message = "Cancelling…"
            self.changed.emit(item)
        self._history(self.journal.state_many, cancelled, "Cancelled")
        self.stats.emit()
        self.history_changed.emit()

    def retry(self, item):
        if not item.editing:
            return
        if item.info and item.route and item.category not in {"changed", "missing"}:
            self.edit(item)
            self.enqueue([item])
        else:
            item.event = threading.Event()
            item.state = "Reading"
            item.sources = []
            item.route = item.result = None
            item.message = item.detail = item.category = ""
            item.opts = {}
            item.thumbnail = ""
            item.preview_started = False
            self.scans.append(item)
            self.changed.emit(item)
            self.drain_scans()
            self.stats.emit()

    def move(self, item, offset):
        if item not in self.entries:
            return
        position = self.entries.index(item)
        self.entries.pop(position)
        self.entries.insert(max(0, position + offset), item)
        self.rows_changed.emit()
        self.imported.emit(item)
