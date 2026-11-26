import sqlite3

import pytest

from app.db import get_connection, init_db

INSERT = """
INSERT INTO tickets (id, subject, body, status, category, priority,
                     created_at, updated_at)
VALUES (:id, :subject, :body, :status, :category, :priority,
        :created_at, :updated_at)
"""


def make_row(**overrides) -> dict:
    row = {
        "id": "t-1",
        "subject": "Charged twice",
        "body": "Two charges on my card.",
        "status": "pending",
        "category": None,
        "priority": None,
        "created_at": "2026-11-26T00:00:00+00:00",
        "updated_at": "2026-11-26T00:00:00+00:00",
    }
    row.update(overrides)
    return row


@pytest.fixture
def conn(tmp_path):
    path = str(tmp_path / "test.db")
    init_db(path)
    connection = get_connection(path)
    yield connection
    connection.close()


def test_table_is_created(conn):
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    assert {"name": "tickets"} in tables


def test_init_db_is_idempotent(tmp_path):
    path = str(tmp_path / "test.db")
    init_db(path)
    init_db(path)  # must not raise


def test_insert_valid_row(conn):
    conn.execute(
        INSERT,
        make_row(status="classified", category="billing", priority="high"),
    )
    conn.commit()

    row = conn.execute("SELECT * FROM tickets WHERE id = 't-1'").fetchone()
    assert isinstance(row, dict)
    assert row["category"] == "billing"
    assert row["priority"] == "high"
    assert row["attempts"] == 0
    assert row["summary"] is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"category": "urgent"},
        {"status": "done"},
        {"priority": "critical"},
    ],
)
def test_check_constraint_rejects_invalid_values(conn, overrides):
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        conn.execute(INSERT, make_row(**overrides))
