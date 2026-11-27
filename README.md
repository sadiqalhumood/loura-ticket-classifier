# Ticket classifier

A small FastAPI service that takes support tickets and classifies them in the background with an LLM (a fake one by default) into category, priority and a one-line summary.

## Run it

Requires Python 3.11+. From a clean clone:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app
```

In a second terminal, load the sample tickets:

```sh
source .venv/bin/activate
python scripts/load_samples.py
curl http://127.0.0.1:8000/tickets
```

Tickets start as `pending` and are usually `classified` within a second or two. Open http://127.0.0.1:8000/docs to try the API by hand. Add `--check` to the loader to also run a quick smoke test of the read endpoints.

Run the tests with `pytest`.

## API

| Method | Path | What it does | Status codes |
|---|---|---|---|
| POST | `/tickets` | Accept a ticket `{id, subject, body}` for classification | 202 created, 200 already exists (same content), 409 same id with different content, 422 invalid |
| GET | `/tickets/{id}` | One ticket with its status and result | 200, 404 |
| GET | `/tickets` | List, filtered by `category`, `priority`, `status`, `needs_review`, paged with `limit` (1-100, default 20) and `offset` | 200, 422 |

Every error has the same shape:

```json
{"error": {"code": "ticket_not_found", "message": "Ticket 't-9999' does not exist."}}
```

A ticket moves `pending` -> `processing` -> `classified` or `failed`.

## Decisions

- Storage: SQLite.
  Zero setup, one file, the reviewer can run it immediately. CHECK constraints on status, category and priority are a second safety net.
- Async work: a pool of asyncio workers inside the app, using the tickets table as the queue.
  A single atomic `UPDATE ... RETURNING` claims a ticket, so two workers can't take the same one. No Redis or Celery to install.
- Concurrency: 3 workers by default (`WORKER_CONCURRENCY`).
  This caps parallel model calls, for cost and rate limits.
- Restarts: on startup, tickets stuck in `processing` go back to `pending` and keep their attempt count. Ones already at max attempts are marked failed.
  So classification is at-least-once: a ticket interrupted mid-call may be sent to the model twice, which is harmless here.
- Retries: up to 3 attempts with exponential backoff.
  Model errors and invalid output both count as a failed attempt. After the last one the ticket is `failed` and `last_error` says why.
- Validating model output: the model returns text. I parse it, allow harmless slips (prose around the JSON, capitalisation) and reject anything else.
  I don't guess meanings, so "urgent" is rejected, not mapped to "high". Invalid output is never stored.
- Prompt injection: I don't claim to prevent it. I contain it.
  Ticket text is wrapped and escaped in the prompt, and the model can only affect category and priority (fixed sets) and a summary string. I also flag suspicious tickets at ingestion with simple regex rules (`needs_review`), independent of the model. t-1005 is the example: the fake model obeys it, but the result is flagged for a person.
- Duplicates: same id and same content returns 200 with the existing ticket and doesn't re-run classification.
  Same id with different content returns 409.
- LLM: a fake by default.
  The brief says no live model will be used, and a fake lets me trigger every failure mode on purpose (bad JSON, out-of-range values, missing fields, timeouts, obeying injections), so the error paths are actually tested. The app only depends on an `LLMClient` interface that returns raw text, so a real provider is one class.
- Pagination: limit/offset, ordered by `created_at` then `id`.
  Simple, and fine at this size.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DB_PATH` | `tickets.db` | SQLite file |
| `WORKER_ENABLED` | `1` | `0` runs the API without workers (used in tests) |
| `WORKER_CONCURRENCY` | `3` | Number of worker tasks |
| `MAX_ATTEMPTS` | `3` | Attempts per ticket before it is failed |
| `RETRY_BACKOFF_BASE` | `0.5` | Seconds; retry n waits base * 2^n |
| `POLL_INTERVAL` | `0.5` | Seconds a worker waits when the queue is empty |
| `LLM_FAILURE_RATE` | `0.2` | Chance the fake model returns broken output or times out |
| `LLM_SEED` | unset | Seed for the fake model, for repeatable runs |

## Tests

The tests focus on the ticket lifecycle, idempotency under concurrent posts, every model failure mode, restart recovery and injection flagging. Worker logic is tested directly with a scripted model, plus a few end-to-end tests that start the app and wait for a ticket to be classified.

## Weaknesses

- Restart recovery assumes one server process. With several, one could requeue another's in-flight work. Leases with a timeout would fix it.
- Injection detection is regex. Different wording gets past it, and "you are now" can flag a normal ticket. A flag only costs a manual review, but it's not a real defense on its own.
- The fake classifier is keyword-based, so some results are valid but wrong (t-1009 goes to billing). Validation catches invalid output, not wrong answers. That needs an evaluation set.
- Offset pagination can skip or repeat items if tickets arrive while paging.
- DB calls in the worker run on the event loop. Fine for SQLite at this size, but a slow write would block other workers briefly.
- Schema changes are handled by a small ad-hoc check in `init_db`, not a migration tool.

## With more time

- Leases instead of startup recovery, so it works with several processes.
- Store `PROMPT_VERSION` on each ticket and add an endpoint to re-classify failed tickets or ones classified with an older prompt.
- A small labelled evaluation set and a script that reports agreement.
- Cursor pagination.
- A real model provider behind the same interface.
