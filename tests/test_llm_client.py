"""Offline contract tests for LLMClient (Anthropic backend), using a scripted fake client."""

from __future__ import annotations

import anthropic
import httpx2
import pytest

from pulse.config import LLMConfig
from pulse.llm import (
    LLMClient,
    LLMOutputError,
    LLMRefusalError,
    LLMRequestError,
    LLMTransientError,
    LLMTruncatedError,
)
from pulse.llm.client import FALLBACK_BETA
from pulse.models import ThemeSet
from tests.conftest import FakeAnthropic, fake_message

THEMES_OK = {
    "themes": [
        {
            "id": "T1",
            "name": "Withdrawal delays",
            "description": "Money stuck after redemption.",
            "keywords": ["withdraw"],
        },
        {
            "id": "T2",
            "name": "KYC friction",
            "description": "Document upload loops in KYC.",
            "keywords": ["kyc"],
        },
    ]
}
REQ = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def _client(*responses, **cfg) -> tuple[LLMClient, FakeAnthropic]:
    fake = FakeAnthropic(*responses)
    return LLMClient(LLMConfig(**{"provider": "anthropic", **cfg}), client=fake), fake


def _call(client: LLMClient, **kw):
    return client.structured(
        stage="themes",
        output_model=ThemeSet,
        messages=[{"role": "user", "content": "reviews..."}],
        **kw,
    )


def test_structured_success_and_request_shape() -> None:
    client, fake = _client(fake_message(THEMES_OK))
    result = _call(client, system=LLMClient.system_blocks("static prompt"))

    assert [t.name for t in result.output.themes] == ["Withdrawal delays", "KYC friction"]
    assert result.attempts == 1

    params = fake.calls[0]
    assert params["model"] == "claude-opus-5-5"
    assert params["thinking"] == {"type": "adaptive"}
    assert params["output_config"]["effort"] == "high"  # themes stage default
    assert params["output_config"]["format"]["type"] == "json_schema"
    assert params["betas"] == [FALLBACK_BETA] and params["fallbacks"] == "default"
    assert params["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in params and "budget_tokens" not in str(params)


def test_effort_is_per_stage_and_overridable() -> None:
    client, fake = _client(fake_message({"items": []}), fake_message({"items": []}))
    from pulse.models import ClassificationBatch

    msgs = [{"role": "user", "content": "x"}]
    client.structured(stage="classify", output_model=ClassificationBatch, messages=msgs)
    client.structured(
        stage="classify", output_model=ClassificationBatch, messages=msgs, effort="medium"
    )
    assert [c["output_config"]["effort"] for c in fake.calls] == ["low", "medium"]


def test_fallback_can_be_disabled() -> None:
    client, fake = _client(fake_message(THEMES_OK), refusal_fallback=False)
    _call(client)
    assert "fallbacks" not in fake.calls[0] and "betas" not in fake.calls[0]


def test_invalid_json_triggers_one_append_only_repair_turn() -> None:
    bad = fake_message(text='{"themes": []}')  # violates min_length=1
    client, fake = _client(bad, fake_message(THEMES_OK))
    result = _call(client)

    assert result.attempts == 2
    second = fake.calls[1]["messages"]
    assert second[0] == {"role": "user", "content": "reviews..."}
    assert second[1] == {"role": "assistant", "content": bad.content}  # echoed unchanged
    assert second[2]["role"] == "user" and "themes" in second[2]["content"]
    assert len(client.tracker.records) == 2  # usage of the failed attempt is still counted


def test_code_level_check_feeds_repair_loop() -> None:
    client, fake = _client(fake_message(THEMES_OK), fake_message(THEMES_OK))

    def at_most_one(ts: ThemeSet) -> list[str]:
        return [f"return at most 1 theme, got {len(ts.themes)}"] if len(ts.themes) > 1 else []

    with pytest.raises(LLMOutputError) as info:
        _call(client, checks=[at_most_one])
    assert info.value.errors == ["return at most 1 theme, got 2"]
    assert "at most 1 theme" in fake.calls[1]["messages"][-1]["content"]


def test_output_error_after_repairs_exhausted() -> None:
    client, _ = _client(fake_message(text="not json"), fake_message(text="still not json"))
    with pytest.raises(LLMOutputError):
        _call(client)


def test_no_text_block_is_an_output_error() -> None:
    client, _ = _client(fake_message(), fake_message())
    with pytest.raises(LLMOutputError, match="validation"):
        _call(client)


def test_refusal_raises_with_category() -> None:
    client, _ = _client(fake_message(stop_reason="refusal", category="cyber"))
    with pytest.raises(LLMRefusalError) as info:
        _call(client)
    assert info.value.category == "cyber"


def test_max_tokens_raises_truncated_without_repair() -> None:
    client, fake = _client(fake_message(text='{"themes": [', stop_reason="max_tokens"))
    with pytest.raises(LLMTruncatedError):
        _call(client)
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    "exc, expected",
    [
        (
            anthropic.RateLimitError(
                "slow down", response=httpx2.Response(429, request=REQ), body=None
            ),
            LLMTransientError,
        ),
        (
            anthropic.InternalServerError(
                "boom", response=httpx2.Response(500, request=REQ), body=None
            ),
            LLMTransientError,
        ),
        (anthropic.APIConnectionError(request=REQ), LLMTransientError),
        (
            anthropic.AuthenticationError(
                "bad key", response=httpx2.Response(401, request=REQ), body=None
            ),
            LLMRequestError,
        ),
        (
            anthropic.BadRequestError("bad", response=httpx2.Response(400, request=REQ), body=None),
            LLMRequestError,
        ),
    ],
)
def test_error_chain(exc: Exception, expected: type) -> None:
    client, _ = _client(exc)
    with pytest.raises(expected) as info:
        _call(client)
    assert info.value.stage == "themes"
    assert info.value.__cause__ is exc


def test_usage_tracking_and_cost() -> None:
    client, _ = _client(
        fake_message(THEMES_OK, input_tokens=1_000_000, output_tokens=0),
        fake_message(THEMES_OK, input_tokens=0, output_tokens=0, cache_read=1_000_000),
    )
    _call(client)
    _call(client)
    totals = client.tracker.totals()
    assert totals.calls == 2
    assert totals.input_tokens == 1_000_000 and totals.cache_read_input_tokens == 1_000_000
    assert totals.cost_usd == pytest.approx(4.00 + 0.20)
    assert set(client.tracker.by_stage()) == {"themes"}


def test_create_passes_tools_with_auto_choice() -> None:
    client, fake = _client(fake_message(text="done"))
    tools = [{"name": "create_draft", "description": "d", "input_schema": {"type": "object"}}]
    client.create(stage="delivery", messages=[{"role": "user", "content": "go"}], tools=tools)
    assert fake.calls[0]["tool_choice"] == {"type": "auto"}
    assert fake.calls[0]["output_config"] == {"effort": "low"}
