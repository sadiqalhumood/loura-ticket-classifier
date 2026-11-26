from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import repository
from app.db import get_connection
from app.main import app
from app.models import TicketIn

TICKET = {
    "id": "t-1001",
    "subject": "Charged twice this month",
    "body": "I see two charges of 49.00 on my card statement.",
}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = str(tmp_path / "test.db")
    monkeypatch.setenv("DB_PATH", path)
    return path


@pytest.fixture
def client(db_path):
    with TestClient(app) as test_client:  # `with` runs startup, i.e. init_db()
        yield test_client


def count_rows(db_path: str) -> int:
    conn = get_connection(db_path)
    try:
        return conn.execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"]
    finally:
        conn.close()


def assert_error_shape(response, code: str) -> None:
    error = response.json()["error"]
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]


def test_new_ticket_returns_202_pending(client):
    response = client.post("/tickets", json=TICKET)

    assert response.status_code == 202
    body = response.json()
    assert body["id"] == "t-1001"
    assert body["status"] == "pending"
    assert body["attempts"] == 0
    assert body["category"] is None


def test_same_ticket_twice_returns_200_and_one_row(client, db_path):
    first = client.post("/tickets", json=TICKET)
    second = client.post("/tickets", json=TICKET)

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json() == first.json()  # returned unchanged
    assert count_rows(db_path) == 1


def test_id_is_stripped_before_matching(client, db_path):
    client.post("/tickets", json=TICKET)
    response = client.post("/tickets", json={**TICKET, "id": "  t-1001  "})

    assert response.status_code == 200
    assert count_rows(db_path) == 1


def test_same_id_different_body_returns_409(client, db_path):
    client.post("/tickets", json=TICKET)
    response = client.post("/tickets", json={**TICKET, "body": "Something else."})

    assert response.status_code == 409
    assert_error_shape(response, "ticket_conflict")
    assert count_rows(db_path) == 1


@pytest.mark.parametrize("bad_id", ["", "   "])
def test_empty_or_whitespace_id_returns_422(client, bad_id):
    response = client.post("/tickets", json={**TICKET, "id": bad_id})

    assert response.status_code == 422
    assert_error_shape(response, "validation_error")
    assert "id" in response.json()["error"]["message"]


def test_missing_body_returns_422(client):
    response = client.post("/tickets", json={"id": "t-1", "subject": "Hi"})

    assert response.status_code == 422
    assert_error_shape(response, "validation_error")
    assert "body" in response.json()["error"]["message"]


def test_concurrent_creates_produce_exactly_one_row(client, db_path):
    """Many simultaneous inserts of the same id: exactly one reports created."""

    def create(_):
        conn = get_connection(db_path)
        try:
            return repository.create_ticket(conn, TicketIn(**TICKET))[1]
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(create, range(16)))

    assert results.count(True) == 1
    assert count_rows(db_path) == 1
