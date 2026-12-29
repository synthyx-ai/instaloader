"""One SQLite connection per thread. Queue rows double as permanent job history."""

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import asdict
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS profiles(name TEXT PRIMARY KEY, category TEXT, tags TEXT, notes TEXT,
    hours INTEGER DEFAULT 0, due REAL DEFAULT 0, account TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, target TEXT, plan TEXT, status TEXT,
    created REAL, ended REAL, profile TEXT DEFAULT '', folder TEXT DEFAULT '',
    posts INTEGER DEFAULT 0, media INTEGER DEFAULT 0, saved INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, current TEXT DEFAULT '',
    message TEXT DEFAULT '', detail TEXT DEFAULT '', hidden INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS job_state ON jobs(status,id);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, job INTEGER, stamp REAL, message TEXT);
CREATE INDEX IF NOT EXISTS event_job ON events(job,id);
CREATE TABLE IF NOT EXISTS retries(job INTEGER,code TEXT,source TEXT, PRIMARY KEY(job,code));
CREATE TABLE IF NOT EXISTS marks(profile TEXT, source TEXT, stamp REAL, PRIMARY KEY(profile,source));
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, identity TEXT, mid TEXT, code TEXT,
    profile TEXT, pid TEXT, position INTEGER, published REAL, added REAL, path TEXT UNIQUE,
    bytes INTEGER, kind TEXT, source TEXT, favorite INTEGER DEFAULT 0, missing INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS lookup ON files(identity);
CREATE INDEX IF NOT EXISTS recently ON files(added);
CREATE INDEX IF NOT EXISTS by_profile ON files(profile,published);
CREATE INDEX IF NOT EXISTS by_date ON files(published);
"""


def checksum(path, check=lambda: None):
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        while chunk := file.read(1024 * 1024):
            check()
            digest.update(chunk)
    return digest.hexdigest()


class Store:
    def __init__(self, home):
        home.mkdir(parents=True, exist_ok=True)
        self.home = home
        self.local = threading.local()
        self.db.executescript("PRAGMA journal_mode=WAL;" + SCHEMA)
        if not any(r[1] == "sha256" for r in self.run("PRAGMA table_info(files)")):
            self.run("ALTER TABLE files ADD COLUMN sha256 TEXT")

    @property
    def db(self):
        if not hasattr(self.local, "conn"):
            self.local.conn = sqlite3.connect(
                self.home / "archive.sqlite3", timeout=10, isolation_level=None
            )
            self.local.conn.row_factory = sqlite3.Row
        return self.local.conn

    def run(self, sql, *values):
        return self.db.execute(sql, values)

    def one(self, sql, *values):
        return self.run(sql, *values).fetchone()

    def get(self, key, fallback=None):
        row = self.one("SELECT value FROM settings WHERE key=?", key)
        return json.loads(row[0]) if row else fallback

    @staticmethod
    def describe_issue(message):
        # Older builds combined feedback_required and checkpoint responses.
        if message == "Login challenge. Complete verification in Instagram before retrying.":
            return "Instagram restricted a request or requested verification. The earlier build did not distinguish these responses. Check Instagram before retrying."
        return message

    def hold_reason(self):
        return self.describe_issue(self.get("hold", ""))

    def set(self, key, value):
        self.run("INSERT OR REPLACE INTO settings VALUES(?,?)", key, json.dumps(value))

    def enqueue(self, plan, state="Queued"):
        plan.validate()
        return self.run(
            "INSERT INTO jobs(target,plan,status,created) VALUES(?,?,?,?)",
            plan.target,
            json.dumps(asdict(plan)),
            state,
            time.time(),
        ).lastrowid

    def update(self, job, **fields):
        keys = ",".join(k + "=?" for k in fields)
        self.run(f"UPDATE jobs SET {keys} WHERE id=?", *fields.values(), job)

    def recover(self):
        self.run("""UPDATE jobs SET status='Paused',message='Interrupted. Resume to check files and continue.'
                    WHERE status IN ('Running','Pausing','Cancelling')""")

    def log(self, job, message):
        self.run("INSERT INTO events(job,stamp,message) VALUES(?,?,?)", job, time.time(), message)

    def existing(self, identity, check=lambda: None):
        for row in self.run("SELECT * FROM files WHERE identity=? ORDER BY added DESC", identity):
            try:
                present = Path(row["path"]).stat().st_size == row["bytes"] > 0
                if present and row["sha256"]:
                    present = checksum(row["path"], check) == row["sha256"]
            except FileNotFoundError:
                present = False
            if bool(row["missing"]) == present:
                self.run("UPDATE files SET missing=? WHERE id=?", int(not present), row["id"])
            if present:
                return True
        return False

    def index(
        self, identity, mid, code, profile, pid, position, published, path, kind, source, digest=None
    ):
        self.run(
            """INSERT INTO files(identity,mid,code,profile,pid,position,published,added,path,bytes,kind,source,sha256)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
            identity=excluded.identity,mid=excluded.mid,code=excluded.code,profile=excluded.profile,
            pid=excluded.pid,position=excluded.position,published=excluded.published,added=excluded.added,
            bytes=excluded.bytes,kind=excluded.kind,source=excluded.source,sha256=excluded.sha256,missing=0""",
            identity,
            str(mid),
            code,
            profile,
            str(pid),
            position,
            published,
            time.time(),
            str(path),
            path.stat().st_size,
            kind,
            source,
            digest,
        )

    def save_profile(self, name, category, tags, notes, hours, account):
        self.run(
            """INSERT OR REPLACE INTO profiles VALUES(?,?,?,?,?,?,?)""",
            name,
            category,
            tags,
            notes,
            hours,
            time.time() + hours * 3600,
            account,
        )

    def schedule(self, defaults):
        from .models import Plan

        now = time.time()
        if self.get("hold") or self.get("next", 0) > now:
            return
        row = self.one(
            """SELECT * FROM profiles WHERE hours>0 AND due<=? AND NOT EXISTS
            (SELECT 1 FROM jobs WHERE status IN ('Running','Queued','Paused') AND target=profiles.name)
            ORDER BY due LIMIT 1""",
            now,
        )
        if row:
            options = {
                k: defaults[k]
                for k in ("root", "selection", "folders", "months", "pattern", "duplicate", "reels_tab")
            }
            self.enqueue(
                Plan(row["name"], row["account"], **options, limit=0, incremental=True, scheduled=True)
            )
            self.run("UPDATE profiles SET due=? WHERE name=?", now + row["hours"] * 3600, row["name"])
            self.set("next", now + 900)
