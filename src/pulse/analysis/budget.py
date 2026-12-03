"""Keep every LLM request under ``analysis.request_token_budget`` (reply allowance included).

Groq's free tier allows about 8K tokens per minute, and a single request bigger than that is
rejected outright. Request builders size their input with these helpers before sending, and
``ensure_fits`` is the last check before every call. Repair turns grow the conversation by
the previous reply, so callers either reserve headroom for it or re-fit the repair request.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from pulse.llm import estimate_request_tokens

Messages = Sequence[dict[str, Any]]


class RequestBudgetError(ValueError):
    """A request could not be made to fit the configured token budget."""


def user(content: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": content}]


def input_tokens(system: Any, messages: Messages, output_model: type[BaseModel]) -> int:
    return estimate_request_tokens(
        system=system, messages=messages, output_model=output_model, max_tokens=0
    )


def fit_max_tokens(
    system: Any,
    messages: Messages,
    output_model: type[BaseModel],
    *,
    wanted: int,
    budget: int,
    floor: int,
    headroom: int = 0,
) -> int | None:
    """The reply allowance to use: ``wanted`` if it fits, else what is left above ``floor``,
    else ``None`` (the caller must shrink the input). ``headroom`` is kept free for a repair
    turn that will append the reply to the conversation."""
    room = budget - headroom - input_tokens(system, messages, output_model)
    if room >= wanted:
        return wanted
    if room >= floor:
        return room
    return None


def ensure_fits(
    system: Any,
    messages: Messages,
    output_model: type[BaseModel],
    *,
    max_tokens: int,
    budget: int,
) -> int:
    total = input_tokens(system, messages, output_model) + max_tokens
    if total > budget:
        raise RequestBudgetError(f"request estimated at {total} tokens exceeds budget {budget}")
    return total


def clip_words(text: str, words: int) -> str:
    parts = text.split()
    return text if len(parts) <= words else " ".join(parts[:words]) + " …"
