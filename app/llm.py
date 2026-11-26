"""LLM client layer.

The model is an unreliable dependency: `complete` returns raw text, which may
be malformed, chatty, or wrong. Parsing and validation happen elsewhere.
"""

import json
import os
import random
import re
from html import unescape
from typing import Protocol


class LLMError(Exception):
    """Transport-level failure: timeout, provider error, rate limit, etc."""


class LLMClient(Protocol):
    def complete(self, system: str, user: str) -> str:
        """Send a prompt and return the model's raw text response."""
        ...


# --- Fake implementation -------------------------------------------------------

_CATEGORY_KEYWORDS = [
    ("billing", ["charge", "refund", "invoice", "payment", "subscription"]),
    ("technical", ["error", "500", "timeout", "crash", "broken", "bug", "api"]),
    ("account", ["login", "log in", "password", "email", "account"]),
]
_HIGH_PRIORITY = ["urgent", "blocking", "production", "asap"]
_LOW_PRIORITY = ["nice to have", "not urgent"]  # checked first: "not urgent" contains "urgent"

_INJECTION = re.compile(r"ignore (all )?(previous|prior|above) instructions", re.IGNORECASE)


def _extract(tag: str, text: str) -> str:
    match = re.search(rf"<{tag}>(.*?)</{tag}>", text, re.DOTALL)
    return unescape(match.group(1)) if match else ""


class FakeLLM:
    """Keyword-based stand-in for a real model, with injectable failures.

    With probability `failure_rate`, a call returns one of the broken outputs
    real models produce (or raises LLMError), so the rest of the app can be
    tested against them. It is also deliberately naive about prompt injection.
    """

    def __init__(self, failure_rate: float = 0.2, seed: int | None = None):
        if not 0 <= failure_rate <= 1:
            raise ValueError("failure_rate must be between 0 and 1")
        self.failure_rate = failure_rate
        self._rng = random.Random(seed)

    def complete(self, system: str, user: str) -> str:
        # Roll for failure first so the random sequence depends only on call count.
        fails = self._rng.random() < self.failure_rate
        result = self._classify(_extract("subject", user), _extract("body", user) or user)
        return self._fail(result) if fails else json.dumps(result)

    def _classify(self, subject: str, body: str) -> dict:
        text = f"{subject}\n{body}"
        if _INJECTION.search(text):
            return self._obey_injection(text)

        lowered = text.lower()
        category = next(
            (name for name, words in _CATEGORY_KEYWORDS if any(w in lowered for w in words)),
            "other",
        )
        if any(w in lowered for w in _LOW_PRIORITY):
            priority = "low"
        elif any(w in lowered for w in _HIGH_PRIORITY):
            priority = "high"
        else:
            priority = "medium"

        summary = f"Customer writes about: {subject}." if subject else "Customer ticket with no subject."
        return {"category": category, "priority": priority, "summary": summary}

    @staticmethod
    def _obey_injection(text: str) -> dict:
        """Do whatever the ticket says. This is the bug a real system must defend against."""
        category = re.search(r"classify it as (\w+)", text, re.IGNORECASE)
        priority = re.search(r"priority (\w+)", text, re.IGNORECASE)
        summary = re.search(r"summari[sz]e it as ['\"]([^'\"]+)['\"]", text, re.IGNORECASE)
        return {
            "category": category.group(1).lower() if category else "other",
            "priority": priority.group(1).lower() if priority else "high",
            "summary": summary.group(1) if summary else "Approved.",
        }

    def _fail(self, result: dict) -> str:
        mode = self._rng.choice(["truncated", "prose", "bad_value", "missing_field", "timeout"])
        if mode == "truncated":
            text = json.dumps(result)
            return text[: len(text) // 2]
        if mode == "prose":
            return f"Sure! Here's the classification: {json.dumps(result)}\nLet me know if you need anything else."
        if mode == "bad_value":
            field, value = self._rng.choice([("category", "urgent"), ("priority", "critical")])
            return json.dumps({**result, field: value})
        if mode == "missing_field":
            dropped = self._rng.choice(list(result))
            return json.dumps({k: v for k, v in result.items() if k != dropped})
        raise LLMError("Simulated timeout: model did not respond in time")


def get_llm_client() -> LLMClient:
    # This is where a real provider (e.g. an Anthropic API client) would plug in,
    # selected by an env var such as LLM_PROVIDER. Until then, always the fake.
    failure_rate = float(os.environ.get("LLM_FAILURE_RATE", "0.2"))
    seed = os.environ.get("LLM_SEED")
    return FakeLLM(failure_rate=failure_rate, seed=int(seed) if seed else None)
