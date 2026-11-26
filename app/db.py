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
    created_at  TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_tickets_category_priority
    ON tickets (category, priority);
"""


def _dict_factory(cursor: sqlite3.Cursor, row: tuple) -> dict:
    return {col[0]: value for col, value in zip(cursor.description, row)}


def get_connection(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or get_db_path())
    conn.row_factory = _dict_factory
    return conn


def init_db(path: str | None = None) -> None:
    conn = get_connection(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()
