"""Small, local, crash-recoverable job journal. Never persist preview or transcript content."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import time
import uuid
from contextlib import closing

from .domain import Request, Result
from .resources import DATA


class Journal:
    def __init__(self, home=DATA):
        self.volatile = home is None
        self.skipped_records = 0
        self.invalid_preferences = set()
        if self.volatile:
            # Keep the shared in-memory database alive between short transactions.
            self.path = f"file:uconvert-{uuid.uuid4().hex}?mode=memory&cache=shared"
            self._keepalive = self.db()
        else:
            home.mkdir(parents=True, exist_ok=True)
            self.path = home / "jobs.sqlite3"
        with closing(self.db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, created REAL NOT NULL, finished REAL,
                    state TEXT NOT NULL, spec TEXT NOT NULL, output TEXT,
                    size INTEGER, seconds REAL, detail TEXT, pid INTEGER
                );
                CREATE INDEX IF NOT EXISTS recent ON jobs(created DESC);
                CREATE TABLE IF NOT EXISTS prefs(name TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)

    @classmethod
    def for_desktop(cls, home=DATA):
        """Keep the session usable if storage is damaged. Never overwrite the old database."""
        try:
            journal = cls(home)
            journal.recover()
            journal.get("preferences", {})
            journal.list()
            return journal
        except (sqlite3.Error, OSError):
            return cls(None)

    def db(self):
        db = sqlite3.connect(str(self.path), uri=self.volatile, timeout=2)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA secure_delete=ON")
        return db

    def recover(self):
        import psutil

        with closing(self.db()) as db, db:
            rows = db.execute(
                "SELECT id, created, pid FROM jobs WHERE state IN ('Queued','Converting')"
            ).fetchall()
            for row in rows:
                try:
                    if (
                        type(row["pid"]) is int
                        and psutil.Process(row["pid"]).create_time() <= row["created"] + 1
                    ):
                        continue
                except psutil.AccessDenied:
                    # Another instance may still own this job.
                    continue
                except (psutil.NoSuchProcess, ValueError, OverflowError, TypeError):
                    pass
                db.execute(
                    "UPDATE jobs SET state='Interrupted',finished=?,detail=? WHERE id=? "
                    "AND state IN ('Queued','Converting')",
                    (
                        time.time(),
                        "The process stopped. Check the destination before retrying.",
                        row["id"],
                    ),
                )

    def get(self, key, fallback=None):
        with closing(self.db()) as db:
            row = db.execute("SELECT value FROM prefs WHERE name=?", (key,)).fetchone()
        if not row:
            return fallback
        try:
            result = json.loads(row[0])
            if fallback is not None and type(result) is not type(fallback):
                raise ValueError("Incompatible stored preference")
            return result
        except (ValueError, TypeError, RecursionError):
            self.invalid_preferences.add(key)
            return fallback

    def set(self, key, value):
        with closing(self.db()) as db, db:
            db.execute("INSERT OR REPLACE INTO prefs(name,value) VALUES (?,?)", (key, json.dumps(value)))
        self.invalid_preferences.discard(key)

    def start(self, req: Request):
        return self.start_many([req])[0]

    @staticmethod
    def _spec(req):
        # Do not save prompts or pronunciation dictionaries containing private content.
        spec = dict(
            paths=[i.path for i in req.files],
            raw=[i.details.get("raw_spec") for i in req.files],
            route=req.route,
            directory=req.directory,
            stem=req.stem,
            options={
                k: v for k, v in req.options.items() if k not in ("prompt", "pronounce", "vocabulary")
            },
        )
        return json.dumps(spec)

    def start_many(self, requests: list[Request]):
        if not requests:
            return []
        records = [
            (uuid.uuid4().hex, time.time(), "Queued", self._spec(req), os.getpid()) for req in requests
        ]
        with closing(self.db()) as db, db:
            db.executemany("INSERT INTO jobs(id,created,state,spec,pid) VALUES (?,?,?,?,?)", records)
        return [row[0] for row in records]

    def state_many(self, ids, state):
        rows = [(state, time.time(), job_id) for job_id in ids if job_id]
        if not rows:
            return
        with closing(self.db()) as db, db:
            db.executemany("UPDATE jobs SET state=?,finished=? WHERE id=?", rows)

    def state(self, job_id, state, result: Result | None = None, message=""):
        if not job_id:
            return
        with closing(self.db()) as db, db:
            db.execute(
                "UPDATE jobs SET state=?, finished=?, output=?, size=?, seconds=?, detail=? WHERE id=?",
                (
                    state,
                    None if state == "Converting" else time.time(),
                    result.path if result else None,
                    result.size if result else 0,
                    result.seconds if result else 0,
                    "\n".join(result.warnings) if result else message,
                    job_id,
                ),
            )

    def list(self, limit=1000):
        with closing(self.db()) as db:
            rows = db.execute(
                "SELECT * FROM jobs ORDER BY created DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        records = []
        for row in rows:
            try:
                spec = json.loads(row["spec"])
                if (
                    not isinstance(spec, dict)
                    or not isinstance(spec.get("paths"), list)
                    or not spec["paths"]
                ):
                    continue
                if any(not isinstance(s, str) or not s or "\0" in s for s in spec["paths"]):
                    continue
                if any(
                    not isinstance(spec.get(k), str) or "\0" in spec[k]
                    for k in ("route", "directory", "stem")
                ):
                    continue
                if not isinstance(spec.get("options"), dict) or not isinstance(spec.get("raw", []), list):
                    continue
                if not isinstance(row["state"], str) or any(
                    row[k] is not None and not isinstance(row[k], str) for k in ("output", "detail")
                ):
                    continue
                finished = row["finished"]
                if finished is not None and not (math.isfinite(finished) and 0 <= finished < 32503680000):
                    continue
                if row["size"] is not None and type(row["size"]) is not int:
                    continue
                records.append({**dict(row), "spec": spec})
            except (ValueError, TypeError, RecursionError, OverflowError):
                continue
        self.skipped_records = len(rows) - len(records)
        return records

    def clear(self):
        with closing(self.db()) as db, db:
            db.execute("DELETE FROM jobs WHERE state NOT IN ('Queued','Converting')")
