import os
import sqlite3
from enum import Enum

from app.models import Category, Priority, Status

DEFAULT_DB_PATH = "tickets.db"


def get_db_path() -> str:
    """Read DB_PATH at call time so tests and deployments can override it."""
    return os.environ.get("DB_PATH", DEFAULT_DB_PATH)


def _allowed(enum: type[Enum]) -> str:
    """Render an enum's values as a SQL list, e.g. 'low', 'medium', 'high'."""
    return ", ".join(f"'{member.value}'" for member in enum)


# CHECK constraints are generated from the enums so the two never drift apart.
# They are a second line of defense: invalid values can never be stored,
# even if application-level validation is bypassed.
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS tickets (
    id          TEXT PRIMARY KEY,
    subject     TEXT,
    body        TEXT,
    status      TEXT NOT NULL CHECK (status IN ({_allowed(Status)})),
    category    TEXT NULL CHECK (category IS NULL OR category IN ({_allowed(Category)})),
    priority    TEXT NULL CHECK (priority IS NULL OR priority IN ({_allowed(Priority)})),
    summary     TEXT NULL,
    attempts    INTEGER DEFAULT 0,
    last_error  TEXT NULL,
    needs_review  INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0, 1)),
    review_reason TEXT NULL,
    created_at  TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_tickets_category_priority
    ON tickets (category, priority);
-- Lets workers find the oldest pending ticket without scanning the table.
CREATE INDEX IF NOT EXISTS idx_tickets_status_created
    ON tickets (status, created_at, id);
"""


def _dict_factory(cursor: sqlite3.Cursor, row: tuple) -> dict:
    return {col[0]: value for col, value in zip(cursor.description, row)}


def get_connection(path: str | None = None) -> sqlite3.Connection:
    # FastAPI may open, use, and close a per-request connection on different
    # threadpool threads. Each connection is still used by one request at a
    # time, so disabling sqlite3's same-thread check is safe here.
    conn = sqlite3.connect(path or get_db_path(), check_same_thread=False)
    conn.row_factory = _dict_factory
    # WAL lets readers proceed while one writer writes; busy_timeout makes a
    # second writer wait (up to 5s) for the lock instead of failing at once.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


# Columns added after the first release. CREATE TABLE IF NOT EXISTS leaves an
# existing table alone, so init_db adds any of these that are missing.
_ADDED_COLUMNS = {
    "needs_review": "INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0, 1))",
    "review_reason": "TEXT NULL",
}


def init_db(path: str | None = None) -> None:
    conn = get_connection(path)
    try:
        conn.executescript(SCHEMA)
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(tickets)")}
        for column, definition in _ADDED_COLUMNS.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE tickets ADD COLUMN {column} {definition}")
        conn.commit()
    finally:
        conn.close()
