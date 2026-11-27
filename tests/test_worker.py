import asyncio
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import repository
from app.db import get_connection, init_db
from app.llm import LLMError
from app.main import app
from app.models import Status, TicketIn
from app.worker import process_ticket

MAX_ATTEMPTS = 3
VALID = json.dumps({"category": "billing", "priority": "high", "summary": "Refund request."})
INVALID = "Sure! I think this is about billing."


class ScriptedLLM:
    """Returns the given responses in order; an Exception in the list is raised instead."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def complete(self, system: str, user: str) -> str:
        self.calls += 1
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def conn(db_path):
    init_db(db_path)
    connection = get_connection(db_path)
    yield connection
    connection.close()


def add_ticket(conn, ticket_id="t-1"):
    repository.create_ticket(conn, TicketIn(id=ticket_id, subject="Refund", body="Charged twice."))


def run(conn, llm):
    """Claim the pending ticket and process it with no backoff; return the stored result."""
    ticket = repository.claim_next_pending(conn)
    asyncio.run(process_ticket(conn, llm, ticket, max_attempts=MAX_ATTEMPTS, backoff=0))
    return repository.get_ticket(conn, ticket.id)


# --- process_ticket ---


def test_valid_first_response_is_classified(conn):
    add_ticket(conn)
    ticket = run(conn, ScriptedLLM(VALID))

    assert ticket.status == Status.CLASSIFIED
    assert (ticket.category, ticket.priority, ticket.summary) == ("billing", "high", "Refund request.")
    assert ticket.attempts == 0
    assert ticket.last_error is None


def test_two_bad_responses_then_valid_is_classified(conn):
    add_ticket(conn)
    llm = ScriptedLLM(INVALID, INVALID, VALID)
    ticket = run(conn, llm)

    assert llm.calls == 3
    assert ticket.status == Status.CLASSIFIED
    assert ticket.attempts == 2
    assert ticket.last_error is None


def test_always_invalid_fails_after_max_attempts(conn):
    add_ticket(conn)
    llm = ScriptedLLM(*[INVALID] * MAX_ATTEMPTS)
    ticket = run(conn, llm)

    assert llm.calls == MAX_ATTEMPTS
    assert ticket.status == Status.FAILED
    assert ticket.attempts == MAX_ATTEMPTS
    assert ticket.last_error == "invalid output: invalid JSON"
    assert (ticket.category, ticket.priority, ticket.summary) == (None, None, None)


def test_llm_error_then_valid_is_classified(conn):
    add_ticket(conn)
    ticket = run(conn, ScriptedLLM(LLMError("timeout"), VALID))

    assert ticket.status == Status.CLASSIFIED
    assert ticket.attempts == 1


def test_unexpected_exception_marks_failed_not_stuck(conn):
    add_ticket(conn)
    ticket = run(conn, ScriptedLLM(RuntimeError("boom")))

    assert ticket.status == Status.FAILED
    assert ticket.last_error == "internal error: RuntimeError"


# --- claiming ---


def test_ticket_can_only_be_claimed_once(conn):
    add_ticket(conn)

    first = repository.claim_next_pending(conn)
    second = repository.claim_next_pending(conn)

    assert first is not None and first.status == Status.PROCESSING
    assert second is None


def test_concurrent_claimers_never_share_a_ticket(conn, db_path):
    ids = [f"t-{n:02}" for n in range(30)]
    for ticket_id in ids:
        add_ticket(conn, ticket_id)
    claimed: list[str] = []
    lock = threading.Lock()

    def claimer():
        own = get_connection(db_path)  # one connection per worker, as in WorkerPool
        try:
            while (ticket := repository.claim_next_pending(own)) is not None:
                with lock:
                    claimed.append(ticket.id)
        finally:
            own.close()

    threads = [threading.Thread(target=claimer) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(claimed) == ids  # every ticket claimed exactly once


# --- API interaction ---


def test_reposting_classified_ticket_keeps_it_classified(client, db_path):
    payload = {"id": "t-1", "subject": "Refund", "body": "Charged twice."}
    client.post("/tickets", json=payload)
    conn = get_connection(db_path)
    run(conn, ScriptedLLM(VALID))
    conn.close()

    response = client.post("/tickets", json=payload)

    assert response.status_code == 200
    assert response.json()["status"] == "classified"
    assert client.get("/tickets/t-1").json()["status"] == "classified"


def test_end_to_end_ticket_gets_classified(db_path, monkeypatch):
    monkeypatch.setenv("WORKER_ENABLED", "1")
    monkeypatch.setenv("POLL_INTERVAL", "0.05")

    with TestClient(app) as client:  # starts the worker pool with FakeLLM(failure_rate=0)
        client.post("/tickets", json={"id": "e2e-1", "subject": "Refund", "body": "Charged twice."})

        deadline = time.monotonic() + 5
        while (ticket := client.get("/tickets/e2e-1").json())["status"] != "classified":
            assert time.monotonic() < deadline, f"not classified in time: {ticket}"
            time.sleep(0.05)

    assert ticket["category"] == "billing"
    assert ticket["attempts"] == 0
