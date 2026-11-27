"""All SQL for tickets lives here; routes call these functions."""

import sqlite3
from datetime import UTC, datetime

from app.injection import detect_injection
from app.models import Category, Priority, Status, Ticket, TicketIn
from app.validation import Classification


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

    Suspected prompt injection is flagged here, at ingestion, independently of
    whatever the model later does with the ticket.
    """
    now = _utc_now()
    review_reason = detect_injection(ticket_in.subject, ticket_in.body)
    cursor = conn.execute(
        """
        INSERT INTO tickets (id, subject, body, status, attempts, needs_review, review_reason,
                             created_at, updated_at)
        VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)
        ON CONFLICT(id) DO NOTHING
        """,
        (
            ticket_in.id,
            ticket_in.subject,
            ticket_in.body,
            Status.PENDING,
            review_reason is not None,
            review_reason,
            now,
            now,
        ),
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
    needs_review: bool | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[Ticket], int]:
    """Return one page of matching tickets plus the total number of matches."""
    # Column names are fixed literals; only values go in as parameters.
    filters = {
        "category": category,
        "priority": priority,
        "status": status,
        "needs_review": needs_review,  # bool binds as 1/0
    }
    clauses = [f"{column} = ?" for column, value in filters.items() if value is not None]
    params = [value for value in filters.values() if value is not None]
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    total = conn.execute(f"SELECT COUNT(*) AS n FROM tickets {where}", params).fetchone()["n"]
    rows = conn.execute(
        f"SELECT * FROM tickets {where} ORDER BY created_at, id LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return [Ticket.model_validate(row) for row in rows], total


# --- Worker state transitions ---------------------------------------------------
# Each is one UPDATE whose WHERE clause checks the current status, so a ticket
# only moves pending -> processing -> classified | failed, never backwards.


def claim_next_pending(conn: sqlite3.Connection) -> Ticket | None:
    """Atomically move the oldest pending ticket to processing and return it.

    SQLite runs one write statement at a time, and the `status = 'pending'`
    re-check means that if two workers pick the same id, only the first
    UPDATE matches; the second gets no row back.
    """
    rows = conn.execute(
        """
        UPDATE tickets SET status = ?, updated_at = ?
        WHERE id = (
            SELECT id FROM tickets WHERE status = ? ORDER BY created_at, id LIMIT 1
        )
          AND status = ?
        RETURNING *
        """,
        (Status.PROCESSING, _utc_now(), Status.PENDING, Status.PENDING),
    ).fetchall()  # read every row so the statement is finished before commit
    conn.commit()
    return Ticket.model_validate(rows[0]) if rows else None


def record_attempt_failure(conn: sqlite3.Connection, ticket_id: str, reason: str) -> None:
    conn.execute(
        "UPDATE tickets SET attempts = attempts + 1, last_error = ?, updated_at = ? WHERE id = ?",
        (reason, _utc_now(), ticket_id),
    )
    conn.commit()


def mark_classified(
    conn: sqlite3.Connection, ticket_id: str, classification: Classification
) -> bool:
    """Store the result. Returns False if the ticket was not in processing."""
    cursor = conn.execute(
        """
        UPDATE tickets
        SET category = ?, priority = ?, summary = ?, status = ?, last_error = NULL, updated_at = ?
        WHERE id = ? AND status = ?
        """,
        (
            classification.category,
            classification.priority,
            classification.summary,
            Status.CLASSIFIED,
            _utc_now(),
            ticket_id,
            Status.PROCESSING,
        ),
    )
    conn.commit()
    return cursor.rowcount == 1


def mark_failed(conn: sqlite3.Connection, ticket_id: str, reason: str) -> bool:
    """Give up on a ticket. Returns False if the ticket was not in processing."""
    cursor = conn.execute(
        "UPDATE tickets SET status = ?, last_error = ?, updated_at = ? WHERE id = ? AND status = ?",
        (Status.FAILED, reason, _utc_now(), ticket_id, Status.PROCESSING),
    )
    conn.commit()
    return cursor.rowcount == 1


INTERRUPTED_REASON = "interrupted by restart after max attempts"


def recover_in_flight(conn: sqlite3.Connection, max_attempts: int) -> tuple[int, int]:
    """Resolve tickets left in processing by a crash or shutdown. Run before workers start.

    Tickets with attempts left go back to pending; the rest are failed.
    Returns (requeued, failed). Both updates commit together or not at all.
    """
    now = _utc_now()
    with conn:  # one transaction: commits on success, rolls back on error
        requeued = conn.execute(
            "UPDATE tickets SET status = ?, updated_at = ? WHERE status = ? AND attempts < ?",
            (Status.PENDING, now, Status.PROCESSING, max_attempts),
        ).rowcount
        failed = conn.execute(
            """
            UPDATE tickets SET status = ?, last_error = ?, updated_at = ?
            WHERE status = ? AND attempts >= ?
            """,
            (Status.FAILED, INTERRUPTED_REASON, now, Status.PROCESSING, max_attempts),
        ).rowcount
    return requeued, failed
