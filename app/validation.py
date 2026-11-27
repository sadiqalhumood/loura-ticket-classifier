"""Turn raw LLM text into a trusted Classification, or reject it.

Error reasons are short and never echo the full model output, which may be
long or contain ticket content. Echoed values are truncated.
"""

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.models import Category, Priority

MAX_SUMMARY_LENGTH = 300
_FIELDS = ("category", "priority", "summary")


class Classification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Category
    priority: Priority
    summary: str = Field(min_length=1, max_length=MAX_SUMMARY_LENGTH)


class InvalidModelOutput(Exception):
    """The model's output could not be turned into a valid Classification."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _short(value: Any, limit: int = 50) -> str:
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "..."


def _load_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Retry once from the first "{", ignoring prose before and after the object.
    start = text.find("{")
    if start != -1:
        try:
            return json.JSONDecoder().raw_decode(text, start)[0]
        except json.JSONDecodeError:
            pass
    raise InvalidModelOutput("invalid JSON")


def _enum_value(data: dict, field: str, allowed: type[Category] | type[Priority]) -> str:
    value = data[field]
    if not isinstance(value, str):
        raise InvalidModelOutput(f"{field} must be a string")
    normalized = value.strip().lower()  # normalize only; no synonym mapping
    if normalized not in {member.value for member in allowed}:
        raise InvalidModelOutput(f"{field} '{_short(value)}' not allowed")
    return normalized


def parse_classification(raw: str) -> Classification:
    text = raw.strip()
    if not text:
        raise InvalidModelOutput("empty output")

    data = _load_json(text)
    if not isinstance(data, dict):
        raise InvalidModelOutput(f"expected a JSON object, got {type(data).__name__}")

    for field in _FIELDS:
        if field not in data:
            raise InvalidModelOutput(f"missing field: {field}")
    extra = sorted(set(data) - set(_FIELDS))
    if extra:
        raise InvalidModelOutput(f"unexpected field: {_short(extra[0])}")

    category = _enum_value(data, "category", Category)
    priority = _enum_value(data, "priority", Priority)

    summary = data["summary"]
    if not isinstance(summary, str):
        raise InvalidModelOutput("summary must be a string")
    summary = summary.strip()
    if not summary:
        raise InvalidModelOutput("summary is empty")
    if len(summary) > MAX_SUMMARY_LENGTH:
        raise InvalidModelOutput(f"summary too long ({len(summary)} chars, max {MAX_SUMMARY_LENGTH})")

    try:  # the model re-checks everything as a backstop
        return Classification(category=category, priority=priority, summary=summary)
    except ValidationError:
        raise InvalidModelOutput("failed schema validation") from None
