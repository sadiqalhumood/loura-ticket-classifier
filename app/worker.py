"""Background classification: claim pending tickets, ask the LLM, retry, store."""

import asyncio
import logging
import os
import sqlite3
from dataclasses import dataclass

from app import repository
from app.db import get_connection
from app.llm import LLMClient, LLMError
from app.models import Ticket
from app.prompts import SYSTEM_PROMPT, build_user_prompt
from app.validation import InvalidModelOutput, parse_classification

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WorkerConfig:
    concurrency: int = 3
    max_attempts: int = 3
    backoff_base: float = 0.5  # seconds; retry n waits backoff_base * 2**n
    poll_interval: float = 0.5  # seconds to wait when no ticket is pending

    @classmethod
    def from_env(cls) -> "WorkerConfig":
        """Read env vars at call time so tests and deployments can override them."""
        env = os.environ
        return cls(
            concurrency=int(env.get("WORKER_CONCURRENCY", cls.concurrency)),
            max_attempts=int(env.get("MAX_ATTEMPTS", cls.max_attempts)),
            backoff_base=float(env.get("RETRY_BACKOFF_BASE", cls.backoff_base)),
            poll_interval=float(env.get("POLL_INTERVAL", cls.poll_interval)),
        )


async def process_ticket(
    conn: sqlite3.Connection,
    llm: LLMClient,
    ticket: Ticket,
    max_attempts: int,
    backoff: float,
) -> None:
    """Classify one claimed (processing) ticket, ending in classified or failed.

    `attempts` counts failed attempts, so a first-try success leaves it at 0.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    try:
        user_prompt = build_user_prompt(ticket.subject, ticket.body)
        for attempt in range(max_attempts):
            try:
                # complete() is blocking I/O; run it off the event loop.
                raw = await asyncio.to_thread(llm.complete, SYSTEM_PROMPT, user_prompt)
                classification = parse_classification(raw)
            except LLMError as exc:
                reason = f"llm error: {exc}"
            except InvalidModelOutput as exc:
                reason = f"invalid output: {exc.reason}"
            else:
                repository.mark_classified(conn, ticket.id, classification)
                return

            repository.record_attempt_failure(conn, ticket.id, reason)
            if attempt + 1 < max_attempts:  # no point waiting after the last try
                await asyncio.sleep(backoff * 2**attempt)

        repository.mark_failed(conn, ticket.id, reason)
    except Exception as exc:
        # A bug or DB error must not leave the ticket stuck in processing.
        logger.exception("Unexpected error while processing ticket %s", ticket.id)
        conn.rollback()
        repository.mark_failed(conn, ticket.id, f"internal error: {type(exc).__name__}")


class WorkerPool:
    """N asyncio tasks, each with its own DB connection, draining pending tickets."""

    def __init__(self, llm: LLMClient, config: WorkerConfig | None = None):
        self.llm = llm
        self.config = config or WorkerConfig.from_env()
        self._tasks: list[asyncio.Task] = []

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._run(), name=f"ticket-worker-{n}")
            for n in range(self.config.concurrency)
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def _run(self) -> None:
        conn = get_connection()
        try:
            while True:
                try:
                    ticket = repository.claim_next_pending(conn)
                    if ticket is None:
                        await asyncio.sleep(self.config.poll_interval)
                        continue
                    await process_ticket(
                        conn, self.llm, ticket, self.config.max_attempts, self.config.backoff_base
                    )
                except Exception:
                    # Keep the worker alive through transient errors (e.g. DB locked).
                    logger.exception("Worker loop error")
                    await asyncio.sleep(self.config.poll_interval)
        finally:
            conn.close()
