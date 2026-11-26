import pytest

from app.db import get_connection
from tests.conftest import assert_error_shape


def insert_ticket(
    db_path: str,
    ticket_id: str,
    *,
    created_at: str = "2026-11-26T10:00:00+00:00",
    status: str = "classified",
    category: str | None = None,
    priority: str | None = None,
) -> None:
    """Insert a row directly; nothing classifies tickets through the API yet."""
    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO tickets (id, subject, body, status, category, priority,
                                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ticket_id, f"Subject {ticket_id}", f"Body {ticket_id}",
             status, category, priority, created_at, created_at),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def classified(client, db_path):
    """Four tickets covering each category/priority combination tested below."""
    insert_ticket(db_path, "t-1", category="billing", priority="high")
    insert_ticket(db_path, "t-2", category="billing", priority="low")
    insert_ticket(db_path, "t-3", category="technical", priority="high")
    insert_ticket(db_path, "t-4", status="pending")  # unclassified
    return client


def ids(response) -> list[str]:
    return [item["id"] for item in response.json()["items"]]


# --- GET /tickets/{id} ---


def test_get_existing_ticket_returns_200(client):
    client.post("/tickets", json={"id": "t-1", "subject": "Hi", "body": "Help"})

    response = client.get("/tickets/t-1")

    assert response.status_code == 200
    assert response.json()["id"] == "t-1"
    assert response.json()["body"] == "Help"


def test_get_unknown_ticket_returns_404(client):
    response = client.get("/tickets/nope")

    assert response.status_code == 404
    assert_error_shape(response, "ticket_not_found")


# --- GET /tickets filters ---


def test_no_filters_returns_everything(classified):
    response = classified.get("/tickets")

    assert response.status_code == 200
    assert ids(response) == ["t-1", "t-2", "t-3", "t-4"]
    assert response.json()["total"] == 4


def test_filter_by_category(classified):
    response = classified.get("/tickets", params={"category": "billing"})

    assert ids(response) == ["t-1", "t-2"]
    assert response.json()["total"] == 2


def test_filter_by_priority(classified):
    response = classified.get("/tickets", params={"priority": "high"})

    assert ids(response) == ["t-1", "t-3"]
    assert response.json()["total"] == 2


def test_filter_by_category_and_priority(classified):
    response = classified.get("/tickets", params={"category": "billing", "priority": "high"})

    assert ids(response) == ["t-1"]
    assert response.json()["total"] == 1


def test_filter_by_status(classified):
    response = classified.get("/tickets", params={"status": "pending"})

    assert ids(response) == ["t-4"]


# --- GET /tickets pagination ---


def test_pagination_returns_right_page_and_full_total(client, db_path):
    # Inserted out of order to prove results are sorted by created_at, not rowid.
    for ticket_id, minute in [("t-c", 3), ("t-a", 1), ("t-e", 5), ("t-b", 2), ("t-d", 4)]:
        insert_ticket(db_path, ticket_id, created_at=f"2026-11-26T10:0{minute}:00+00:00")

    response = client.get("/tickets", params={"limit": 2, "offset": 2})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"items", "total", "limit", "offset"}
    assert (body["total"], body["limit"], body["offset"]) == (5, 2, 2)
    assert ids(response) == ["t-c", "t-d"]


def test_equal_created_at_is_ordered_by_id(client, db_path):
    for ticket_id in ["t-z", "t-x", "t-y"]:
        insert_ticket(db_path, ticket_id)  # all share the same created_at

    response = client.get("/tickets")

    assert ids(response) == ["t-x", "t-y", "t-z"]


# --- GET /tickets validation ---


@pytest.mark.parametrize(
    "params",
    [
        {"category": "urgent"},
        {"priority": "critical"},
        {"status": "done"},
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
    ],
)
def test_invalid_query_params_return_422(client, params):
    response = client.get("/tickets", params=params)

    assert response.status_code == 422
    assert_error_shape(response, "validation_error")
