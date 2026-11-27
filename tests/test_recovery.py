import time

import pytest
from fastapi.testclient import TestClient

from app import repository
from app.db import get_connection, init_db
from app.main import app
from app.models import Status

MAX_ATTEMPTS = 3
OLD = "2026-11-26T10:00:00+00:00"


@pytest.fixture
def conn(db_path):
    init_db(db_path)
    connection = get_connection(db_path)
    yield connection
    connection.close()


def insert(conn, ticket_id, status, attempts=0, last_error=None, subject="Hi", body="Help"):
    conn.execute(
        """
        INSERT INTO tickets (id, subject, body, status, attempts, last_error, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (ticket_id, subject, body, status, attempts, last_error, OLD, OLD),
    )
    conn.commit()


def test_processing_ticket_with_attempts_left_is_requeued(conn):
    insert(conn, "t-1", Status.PROCESSING, attempts=1, last_error="invalid output: invalid JSON")

    assert repository.recover_in_flight(conn, MAX_ATTEMPTS) == (1, 0)

    ticket = repository.get_ticket(conn, "t-1")
    assert ticket.status == Status.PENDING
    assert ticket.attempts == 1  # failed attempts so far are kept
    assert ticket.updated_at.isoformat() != OLD


def test_processing_ticket_at_max_attempts_is_failed(conn):
    insert(conn, "t-1", Status.PROCESSING, attempts=MAX_ATTEMPTS)

    assert repository.recover_in_flight(conn, MAX_ATTEMPTS) == (0, 1)

    ticket = repository.get_ticket(conn, "t-1")
    assert ticket.status == Status.FAILED
    assert ticket.last_error == repository.INTERRUPTED_REASON
    assert ticket.updated_at.isoformat() != OLD


def test_other_statuses_are_untouched(conn):
    for status in (Status.PENDING, Status.CLASSIFIED, Status.FAILED):
        insert(conn, f"t-{status}", status, attempts=MAX_ATTEMPTS, last_error="earlier")
    before = [t.model_dump() for t in repository.list_tickets(conn)[0]]

    assert repository.recover_in_flight(conn, MAX_ATTEMPTS) == (0, 0)

    assert [t.model_dump() for t in repository.list_tickets(conn)[0]] == before


def test_app_startup_finishes_ticket_stuck_in_processing(conn, monkeypatch):
    insert(conn, "stuck", Status.PROCESSING, attempts=1, subject="Refund", body="Charged twice.")
    monkeypatch.setenv("WORKER_ENABLED", "1")
    monkeypatch.setenv("POLL_INTERVAL", "0.05")

    with TestClient(app) as client:  # lifespan recovers, then starts FakeLLM(failure_rate=0) workers
        deadline = time.monotonic() + 5
        while (ticket := client.get("/tickets/stuck").json())["status"] != "classified":
            assert time.monotonic() < deadline, f"not classified in time: {ticket}"
            time.sleep(0.05)

    assert ticket["category"] == "billing"
    assert ticket["last_error"] is None
