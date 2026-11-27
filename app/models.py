from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, StringConstraints


class Category(StrEnum):
    BILLING = "billing"
    TECHNICAL = "technical"
    ACCOUNT = "account"
    OTHER = "other"


class Priority(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Status(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    CLASSIFIED = "classified"
    FAILED = "failed"


class TicketIn(BaseModel):
    # Stripped before the length check, so "   " is rejected as empty.
    id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    subject: str = ""
    body: str


class Ticket(BaseModel):
    id: str
    subject: str
    body: str
    status: Status
    category: Category | None = None
    priority: Priority | None = None
    summary: str | None = None
    attempts: int = 0
    last_error: str | None = None
    needs_review: bool = False
    review_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class TicketPage(BaseModel):
    items: list[Ticket]
    total: int
    limit: int
    offset: int
