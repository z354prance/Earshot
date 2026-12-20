"""SQLite storage. One table; transcripts live in it as JSON."""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import config

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    kind            TEXT NOT NULL,              -- meeting | dictation
    source          TEXT NOT NULL,              -- tab | mic | upload
    status          TEXT NOT NULL,              -- recording | queued | processing | ready | failed
    progress        REAL NOT NULL DEFAULT 0,
    stage           TEXT,
    error           TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    last_chunk_at   REAL,
    chunk_count     INTEGER NOT NULL DEFAULT 0,
    bytes           INTEGER NOT NULL DEFAULT 0,
    duration        REAL,
    consent_at      REAL,
    parent_id       TEXT,
    num_speakers    INTEGER,
    upload_name     TEXT,
    audio_deleted   INTEGER NOT NULL DEFAULT 0,
    processing_secs REAL,
    speakers        TEXT NOT NULL DEFAULT '{}',
    segments        TEXT NOT NULL DEFAULT '[]',
    search_text     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_rec_created ON recordings(created_at);
CREATE INDEX IF NOT EXISTS idx_rec_status ON recordings(status);
CREATE INDEX IF NOT EXISTS idx_rec_parent ON recordings(parent_id);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

JSON_FIELDS = ("speakers", "segments", "summary")


def init() -> None:
    global _conn
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, isolation_level=None)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.executescript(SCHEMA)
    cols = {r[1] for r in _conn.execute("PRAGMA table_info(recordings)")}
    if "num_speakers" not in cols:
        _conn.execute("ALTER TABLE recordings ADD COLUMN num_speakers INTEGER")
    if "finished_at" not in cols:
        # When the transcription last finished; audio is deleted a set time after it.
        _conn.execute("ALTER TABLE recordings ADD COLUMN finished_at REAL")
        _conn.execute("UPDATE recordings SET finished_at = updated_at WHERE status IN ('ready', 'failed')")
    if "summary" not in cols:
        # AI summary of the whole note (JSON), and where it is in its own queue:
        # NULL (none) | queued | running | ready | failed
        _conn.execute("ALTER TABLE recordings ADD COLUMN summary TEXT")
        _conn.execute("ALTER TABLE recordings ADD COLUMN summary_status TEXT")
        _conn.execute("ALTER TABLE recordings ADD COLUMN summary_stage TEXT")
        _conn.execute("ALTER TABLE recordings ADD COLUMN summary_error TEXT")
        _conn.execute("ALTER TABLE recordings ADD COLUMN summary_queued_at REAL")


@contextmanager
def cursor():
    with _lock:
        yield _conn


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for f in JSON_FIELDS:
        if f in d:  # queries may select only some columns
            if f == "summary":
                d[f] = json.loads(d[f]) if d[f] else None
            else:
                d[f] = json.loads(d[f] or ("{}" if f == "speakers" else "[]"))
    return d


def create(**fields) -> dict:
    now = time.time()
    fields.setdefault("created_at", now)
    fields["updated_at"] = now
    for f in JSON_FIELDS:
        if f in fields:
            fields[f] = json.dumps(fields[f])
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    with cursor() as c:
        c.execute(f"INSERT INTO recordings ({cols}) VALUES ({marks})", tuple(fields.values()))
    return get(fields["id"])


def update(rid: str, **fields) -> None:
    fields["updated_at"] = time.time()
    for f in JSON_FIELDS:
        if f in fields and not (f == "summary" and fields[f] is None):
            fields[f] = json.dumps(fields[f])
    sets = ", ".join(f"{k} = ?" for k in fields)
    with cursor() as c:
        c.execute(f"UPDATE recordings SET {sets} WHERE id = ?", (*fields.values(), rid))


def get(rid: str) -> dict | None:
    with cursor() as c:
        return _row(c.execute("SELECT * FROM recordings WHERE id = ?", (rid,)).fetchone())


def delete(rid: str) -> None:
    with cursor() as c:
        c.execute("DELETE FROM recordings WHERE id = ?", (rid,))


def query(sql: str, args=()) -> list[dict]:
    with cursor() as c:
        return [_row(r) for r in c.execute(sql, args).fetchall()]


def scalar(sql: str, args=()):
    with cursor() as c:
        row = c.execute(sql, args).fetchone()
        return row[0] if row else None


def add_chunk(rid: str, size: int) -> None:
    now = time.time()
    with cursor() as c:
        c.execute(
            "UPDATE recordings SET chunk_count = chunk_count + 1, bytes = bytes + ?, "
            "last_chunk_at = ?, updated_at = ? WHERE id = ?",
            (size, now, now, rid),
        )


def get_setting(key: str, default: str | None = None) -> str | None:
    with cursor() as c:
        row = c.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(key: str, value: str) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
