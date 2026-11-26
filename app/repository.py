"""All SQL for tickets lives here; routes call these functions."""

import sqlite3
from datetime import UTC, datetime

from app.models import Category, Priority, Status, Ticket, TicketIn


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def get_ticket(conn: sqlite3.Connection, ticket_id: str) -> Ticket | None:
    row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    return Ticket.model_validate(row) if row else None


def create_ticket(conn: sqlite3.Connection, ticket_in: TicketIn) -> tuple[Ticket, bool]:
    """Insert a new pending ticket, or return the existing one with that id.

    The single INSERT ... ON CONFLICT DO NOTHING statement is atomic, so two
    concurrent requests with the same id can never both create a row. The
    returned flag says whether this call created it.
    """
    now = _utc_now()
    cursor = conn.execute(
        """
        INSERT INTO tickets (id, subject, body, status, attempts, created_at, updated_at)
        VALUES (?, ?, ?, ?, 0, ?, ?)
        ON CONFLICT(id) DO NOTHING
        """,
        (ticket_in.id, ticket_in.subject, ticket_in.body, Status.PENDING, now, now),
    )
    conn.commit()
    created = cursor.rowcount == 1

    ticket = get_ticket(conn, ticket_in.id)
    assert ticket is not None  # it was just inserted, or already existed
    return ticket, created


def list_tickets(
    conn: sqlite3.Connection,
    category: Category | None = None,
    priority: Priority | None = None,
    status: Status | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[Ticket], int]:
    """Return one page of matching tickets plus the total number of matches."""
    # Column names are fixed literals; only values go in as parameters.
    filters = {"category": category, "priority": priority, "status": status}
    clauses = [f"{column} = ?" for column, value in filters.items() if value is not None]
    params = [value for value in filters.values() if value is not None]
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    total = conn.execute(f"SELECT COUNT(*) AS n FROM tickets {where}", params).fetchone()["n"]
    rows = conn.execute(
        f"SELECT * FROM tickets {where} ORDER BY created_at, id LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return [Ticket.model_validate(row) for row in rows], total
