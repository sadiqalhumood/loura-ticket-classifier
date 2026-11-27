import json
from pathlib import Path

import pytest

from app.llm import FakeLLM, LLMError
from app.prompts import SYSTEM_PROMPT, build_user_prompt
from app.validation import Classification, InvalidModelOutput, parse_classification

VALID = {"category": "billing", "priority": "high", "summary": "Customer was charged twice."}
SAMPLES = json.loads((Path(__file__).parent.parent / "data" / "sample_tickets.json").read_text())


def reason_for(raw: str) -> str:
    with pytest.raises(InvalidModelOutput) as exc_info:
        parse_classification(raw)
    return exc_info.value.reason


# --- Accepted ---


def test_valid_json_passes():
    result = parse_classification(json.dumps(VALID))
    assert result == Classification(**VALID)


def test_json_wrapped_in_prose_passes():
    raw = f"Sure! Here's the classification: {json.dumps(VALID)}\nLet me know if you need more."
    assert parse_classification(raw) == Classification(**VALID)


def test_category_and_priority_are_normalized():
    raw = json.dumps({**VALID, "category": "  Billing ", "priority": "HIGH"})
    result = parse_classification(raw)
    assert (result.category, result.priority) == ("billing", "high")


def test_summary_is_stripped():
    raw = json.dumps({**VALID, "summary": "  Charged twice.  \n"})
    assert parse_classification(raw).summary == "Charged twice."


# --- FakeLLM failure modes ---


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (json.dumps(VALID)[:30], "invalid JSON"),  # truncated
        (json.dumps({**VALID, "category": "urgent"}), "category 'urgent' not allowed"),
        (json.dumps({**VALID, "priority": "critical"}), "priority 'critical' not allowed"),
        (json.dumps({"category": "billing", "priority": "high"}), "missing field: summary"),
    ],
)
def test_fake_llm_failure_modes_are_rejected(raw, reason):
    assert reason_for(raw) == reason


def test_synonyms_are_not_mapped():
    # "urgent" means high priority to a human, but it is not an allowed value.
    assert reason_for(json.dumps({**VALID, "priority": "urgent"})) == "priority 'urgent' not allowed"


# --- Other rejected inputs ---


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("", "empty output"),
        ("   \n", "empty output"),
        ("Sorry, I can't help with that.", "invalid JSON"),
        (json.dumps([VALID]), "expected a JSON object, got list"),
        (json.dumps({**VALID, "confidence": 0.9}), "unexpected field: confidence"),
        (json.dumps({**VALID, "summary": "   "}), "summary is empty"),
        (json.dumps({**VALID, "summary": "x" * 1000}), "summary too long (1000 chars, max 300)"),
        (json.dumps({**VALID, "category": 3}), "category must be a string"),
        (json.dumps({**VALID, "summary": None}), "summary must be a string"),
    ],
)
def test_bad_outputs_are_rejected(raw, reason):
    assert reason_for(raw) == reason


def test_reason_truncates_echoed_values():
    long_value = "ticket content " * 100
    reason = reason_for(json.dumps({**VALID, "category": long_value}))

    assert len(reason) < 100
    assert reason.endswith("...' not allowed")


def test_reason_never_contains_raw_output():
    raw = "Here is a long rambling answer that quotes the ticket: " + "secret " * 200
    assert reason_for(raw) == "invalid JSON"


# --- Property-style: against the real fake ---


def test_reliable_fake_output_always_validates():
    llm = FakeLLM(failure_rate=0)
    for ticket in SAMPLES:
        raw = llm.complete(SYSTEM_PROMPT, build_user_prompt(ticket["subject"], ticket["body"]))
        assert isinstance(parse_classification(raw), Classification)


@pytest.mark.parametrize("seed", [0, 1, 42])
def test_failing_fake_never_yields_a_wrong_classification(seed):
    """Every broken output is rejected, except prose-wrapped JSON.

    The prose mode wraps an otherwise correct answer, and recovering it is
    intended. So the property is: each output raises LLMError or
    InvalidModelOutput, or recovers exactly the answer a reliable call gives.
    """
    failing, reliable = FakeLLM(failure_rate=1, seed=seed), FakeLLM(failure_rate=0)
    outcomes = set()

    for i in range(100):
        ticket = SAMPLES[i % len(SAMPLES)]
        prompt = build_user_prompt(ticket["subject"], ticket["body"])
        try:
            raw = failing.complete(SYSTEM_PROMPT, prompt)
        except LLMError:
            outcomes.add("llm_error")
            continue
        try:
            result = parse_classification(raw)
        except InvalidModelOutput:
            outcomes.add("rejected")
            continue

        assert raw.startswith("Sure!"), f"broken output accepted: {raw[:80]}"
        assert result == parse_classification(reliable.complete(SYSTEM_PROMPT, prompt))
        outcomes.add("recovered")

    assert outcomes == {"llm_error", "rejected", "recovered"}
