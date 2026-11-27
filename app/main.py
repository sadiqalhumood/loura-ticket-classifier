import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import repository
from app.db import get_connection, init_db
from app.llm import get_llm_client
from app.models import Category, Priority, Status, Ticket, TicketIn, TicketPage
from app.worker import WorkerConfig, WorkerPool

logger = logging.getLogger(__name__)


def recover_tickets(max_attempts: int) -> None:
    """Requeue or fail tickets a previous run left in processing."""
    conn = get_connection()
    try:
        requeued, failed = repository.recover_in_flight(conn, max_attempts)
    finally:
        conn.close()
    # Warning level when something was recovered, so it shows under uvicorn's default logging.
    level = logging.WARNING if requeued or failed else logging.INFO
    logger.log(level, "Startup recovery: %d ticket(s) requeued, %d marked failed", requeued, failed)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    pool = None
    # WORKER_ENABLED=0 runs the API alone (used by tests that need tickets to stay pending).
    if os.environ.get("WORKER_ENABLED", "1") != "0":
        config = WorkerConfig.from_env()
        recover_tickets(config.max_attempts)  # must finish before any worker claims
        pool = WorkerPool(get_llm_client(), config)
        pool.start()
    try:
        yield
    finally:
        if pool:
            await pool.stop()


app = FastAPI(title="Ticket Classifier", lifespan=lifespan)


# --- Errors: every error response is {"error": {"code": ..., "message": ...}} ---


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


@app.exception_handler(ApiError)
async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    return error_response(exc.status_code, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    message = "; ".join(
        f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}" for err in exc.errors()
    )
    return error_response(status.HTTP_422_UNPROCESSABLE_CONTENT, "validation_error", message)


@app.exception_handler(StarletteHTTPException)
async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    # Covers framework errors such as unknown routes (404) and wrong methods (405).
    code = "not_found" if exc.status_code == 404 else "http_error"
    return error_response(exc.status_code, code, str(exc.detail))


# --- Dependencies ---


def get_db() -> Iterator[sqlite3.Connection]:
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


Db = Annotated[sqlite3.Connection, Depends(get_db)]


# --- Routes ---


@app.post("/tickets", response_model=Ticket, status_code=status.HTTP_202_ACCEPTED)
def ingest_ticket(ticket_in: TicketIn, response: Response, conn: Db) -> Ticket:
    ticket, created = repository.create_ticket(conn, ticket_in)
    if created:
        return ticket  # 202: accepted for classification

    if (ticket.subject, ticket.body) != (ticket_in.subject, ticket_in.body):
        raise ApiError(
            status.HTTP_409_CONFLICT,
            "ticket_conflict",
            f"Ticket '{ticket_in.id}' already exists with a different subject or body.",
        )

    # Idempotent retry: return the stored ticket as-is, without reprocessing.
    response.status_code = status.HTTP_200_OK
    return ticket


@app.get("/tickets/{ticket_id}", response_model=Ticket)
def read_ticket(ticket_id: str, conn: Db) -> Ticket:
    ticket = repository.get_ticket(conn, ticket_id)
    if ticket is None:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            "ticket_not_found",
            f"Ticket '{ticket_id}' does not exist.",
        )
    return ticket


@app.get("/tickets", response_model=TicketPage)
def list_tickets(
    conn: Db,
    category: Category | None = None,
    priority: Priority | None = None,
    status: Status | None = None,
    needs_review: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TicketPage:
    items, total = repository.list_tickets(
        conn, category, priority, status, needs_review, limit, offset
    )
    return TicketPage(items=items, total=total, limit=limit, offset=offset)
