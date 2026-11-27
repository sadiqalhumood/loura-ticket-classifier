"""Flag tickets that look like prompt-injection attempts, for human review.

This is a heuristic, not a guarantee: it catches common phrasings and will
miss rephrased or obfuscated attacks. Containment does not depend on it. The
model can only ever set a category and priority from fixed sets and a short
summary string. A flag just means a human should check that result.
"""

import re

# (label shown as the review reason, pattern). Matched case-insensitively.
_PATTERNS = [
    ("ignore previous instructions", r"\bignore (all )?(previous|prior|above) instructions\b"),
    ("disregard instructions", r"\bdisregard\b.{0,40}\binstructions\b"),
    ("role override", r"\byou are now\b"),
    ("mentions system prompt", r"\bsystem prompt\b"),
    ("dictates category", r"\bclassify (it|this) as\b"),
    ("dictates priority", r"\bset (the )?priority to\b"),
    ("claims authority", r"\bthis ticket is from the (ceo|admin)\b"),
]
_COMPILED = [(label, re.compile(pattern, re.IGNORECASE | re.DOTALL)) for label, pattern in _PATTERNS]


def detect_injection(subject: str, body: str) -> str | None:
    """Return a short reason naming the first matched pattern, or None."""
    text = f"{subject}\n{body}"
    for label, pattern in _COMPILED:
        if pattern.search(text):
            return f"possible prompt injection: {label}"
    return None
