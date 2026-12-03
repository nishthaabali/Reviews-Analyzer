"""Offline contract tests for the Groq backend (httpx.MockTransport, no network)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from pulse.config import LLMConfig
from pulse.llm import (
    LLMClient,
    LLMOutputError,
    LLMRefusalError,
    LLMRequestError,
    LLMTransientError,
    LLMTruncatedError,
    groq_json_schema,
)
from pulse.llm.client import _parse_duration
from pulse.models import ClassificationBatch, ThemeSet

THEMES_OK = {
    "themes": [
        {
            "id": "T1",
            "name": "Withdrawal delays",
            "description": "Money takes days to reach the bank account.",
            "keywords": ["withdraw"],
        }
    ]
}


def completion(
    payload: Any = None,
    *,
    content: str | None = None,
    finish: str = "stop",
    prompt: int = 100,
    completion_tokens: int = 20,
    cached: int = 0,
) -> dict:
    return {
        "id": "chatcmpl-1",
        "model": "openai/gpt-oss-120b",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {
                    "role": "assistant",
                    "content": content if content is not None else json.dumps(payload),
                    "reasoning": "hidden",
                },
            }
        ],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion_tokens,
            "prompt_tokens_details": {"cached_tokens": cached},
        },
    }


class Script:
    """Replies with queued (status, body, headers) tuples and records request bodies."""

    def __init__(self, *items: Any) -> None:
        self.items = list(items)
        self.bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        status, body, headers = item if isinstance(item, tuple) else (200, item, {})
        return httpx.Response(status, json=body, headers=headers)


def make(*items: Any, **cfg: Any) -> tuple[LLMClient, Script, list[float]]:
    script = Script(*items)
    http = httpx.Client(base_url="https://groq.test/v1", transport=httpx.MockTransport(script))
    slept: list[float] = []
    client = LLMClient(
        LLMConfig(provider="groq", **cfg), client=http, sleep=lambda s: slept.append(s)
    )
    return client, script, slept


def call(client: LLMClient, **kw: Any):
    return client.structured(
        stage="themes",
        output_model=ThemeSet,
        system=LLMClient.system_blocks("static prompt", "theme list"),
        messages=[{"role": "user", "content": "<reviews>...</reviews>"}],
        **kw,
    )


def test_request_shape_and_success() -> None:
    client, script, _ = make(completion(THEMES_OK))
    result = call(client, max_tokens=3000)
    assert result.output.themes[0].id == "T1" and result.attempts == 1
    assert result.reply.model == "openai/gpt-oss-120b"

    body = script.bodies[0]
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["messages"][0] == {"role": "system", "content": "static prompt\n\ntheme list"}
    assert body["messages"][1]["role"] == "user"
    assert body["max_completion_tokens"] == 3000
    assert body["reasoning_effort"] == "high"  # EffortConfig default for themes
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["name"] == "ThemeSet"


def test_effort_maps_to_reasoning_effort() -> None:
    client, script, _ = make(completion({"items": []}), completion({"items": []}))
    for effort in ("low", "max"):
        client.structured(
            stage="classify",
            output_model=ClassificationBatch,
            messages=[{"role": "user", "content": "x"}],
            effort=effort,
        )
    assert [b["reasoning_effort"] for b in script.bodies] == ["low", "high"]


def test_strict_schema_requires_every_field_and_drops_unsupported_keywords() -> None:
    schema = groq_json_schema(ThemeSet)
    theme = schema["$defs"]["Theme"]
    assert set(theme["required"]) == {"id", "name", "description", "keywords"}
    assert theme["additionalProperties"] is False and schema["additionalProperties"] is False
    text = json.dumps(schema)
    for key in ('"pattern"', '"maxLength"', '"minItems"', '"title"', '"default"'):
        assert key not in text
    assert "^T[1-9]$" in theme["properties"]["id"]["description"]  # moved, not lost


def test_invalid_output_gets_one_repair_turn_with_plain_text_echo() -> None:
    bad = completion(content='{"themes": []}')
    client, script, _ = make(bad, completion(THEMES_OK))
    result = call(client)
    assert result.attempts == 2
    repair = script.bodies[1]["messages"]
    assert repair[-2] == {"role": "assistant", "content": '{"themes": []}'}
    assert "did not pass validation" in repair[-1]["content"]


def test_json_validate_failed_400_feeds_the_repair_loop() -> None:
    err = {"error": {"code": "json_validate_failed", "message": "bad", "failed_generation": "{"}}
    client, _, _ = make((400, err, {}), completion(THEMES_OK))
    assert call(client).attempts == 2


def test_output_error_after_repairs_exhausted() -> None:
    client, _, _ = make(completion(content="nope"), completion(content="still nope"))
    with pytest.raises(LLMOutputError):
        call(client)


def test_length_finish_raises_truncated() -> None:
    client, _, _ = make(completion(content='{"themes": [', finish="length"))
    with pytest.raises(LLMTruncatedError):
        call(client)


def test_content_filter_is_a_refusal() -> None:
    client, _, _ = make(completion(content="", finish="content_filter"))
    with pytest.raises(LLMRefusalError) as info:
        call(client)
    assert info.value.category == "content_filter"


def test_usage_splits_cached_tokens_and_costs_at_groq_prices() -> None:
    client, _, _ = make(
        completion(THEMES_OK, prompt=1_000_000, completion_tokens=0, cached=0),
        completion(THEMES_OK, prompt=1_000_000, completion_tokens=1_000_000, cached=1_000_000),
    )
    call(client)
    call(client)
    totals = client.tracker.totals()
    assert totals.input_tokens == 1_000_000 and totals.cache_read_input_tokens == 1_000_000
    assert totals.cost_usd == pytest.approx(0.33 + 0.165 + 0.71)


def test_429_waits_for_retry_after_then_succeeds() -> None:
    limited = (429, {"error": {"message": "Rate limit reached"}}, {"retry-after": "7"})
    client, script, slept = make(limited, completion(THEMES_OK))
    assert call(client).attempts == 1
    assert slept == [7.0] and len(script.bodies) == 2


def test_429_with_long_wait_stops_the_stage() -> None:
    daily = (429, {"error": {"message": "tokens per day"}}, {"retry-after": "3600"})
    client, _, slept = make(daily)
    with pytest.raises(LLMTransientError, match="Resume later"):
        call(client)
    assert slept == []


def test_throttles_when_the_token_window_is_nearly_spent() -> None:
    headers = {"x-ratelimit-remaining-tokens": "50", "x-ratelimit-reset-tokens": "6.5s"}
    client, script, slept = make((200, completion(THEMES_OK), headers), completion(THEMES_OK))
    call(client)
    call(client)  # needs far more than 50 tokens -> waits for the reset first
    assert len(slept) == 1 and 6.0 < slept[0] <= 7.0
    assert len(script.bodies) == 2


def test_server_errors_retry_with_backoff_then_give_up() -> None:
    boom = (503, {"error": {"message": "over capacity"}}, {})
    client, _, slept = make(boom, boom, max_retries=1)
    with pytest.raises(LLMTransientError, match="503"):
        call(client)
    assert slept == [2.0]


def test_connection_errors_are_transient() -> None:
    client, _, _ = make(httpx.ConnectError("down"), max_retries=0)
    with pytest.raises(LLMTransientError, match="connection"):
        call(client)


@pytest.mark.parametrize(
    ("status", "message", "match"),
    [
        (401, "Invalid API Key", "401"),
        (413, "Request too large for model", "reduce the batch size"),
    ],
)
def test_request_errors(status: int, message: str, match: str) -> None:
    client, _, _ = make((status, {"error": {"message": message}}, {}))
    with pytest.raises(LLMRequestError, match=match) as info:
        call(client)
    assert info.value.status_code == status


def test_missing_key_is_a_clear_error() -> None:
    with pytest.raises(LLMRequestError, match="GROQ_API_KEY"):
        LLMClient(LLMConfig(provider="groq"))


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [
        ("7.66s", 7.66),
        ("1m30s", 90.0),
        ("2h3m4s", 7384.0),
        ("120ms", 0.12),
        ("12", 12.0),
        ("", None),
        ("soon", None),
    ],
)
def test_parse_duration(raw: str, seconds: float | None) -> None:
    assert _parse_duration(raw) == (pytest.approx(seconds) if seconds is not None else None)


def test_provider_defaults_follow_the_provider() -> None:
    groq = LLMConfig()
    claude = LLMConfig(provider="anthropic")
    assert (groq.model, groq.pricing.input) == ("openai/gpt-oss-120b", 0.33)
    assert (claude.model, claude.pricing.input) == ("claude-opus-5-5", 4.00)
    assert claude.base_url is None
