"""LLM client used by every LLM stage, with a Groq (default) and an Anthropic backend.

What it adds over the bare APIs:

* One place for the model, per-stage reasoning effort and provider-specific options.
* ``structured()``: a JSON-schema structured-output call that validates the reply with the
  Pydantic model **in code**, runs optional extra checks, and on failure sends one repair turn
  with the exact errors. The provider only constrains the output; code is the judge.
* A typed error chain: retryable failures vs. request/config errors vs. refusals vs. unusable
  output.
* Token-usage logging per call and per stage, with a cost estimate.

Backends
--------
* ``groq`` (default): OpenAI-compatible ``/chat/completions`` over ``httpx``.
  ``response_format`` uses strict ``json_schema`` (constrained decoding), effort maps to
  gpt-oss ``reasoning_effort``, and rate limits are respected from the ``x-ratelimit-*``
  headers: the client waits for the window to reset instead of failing, and gives up only when
  the wait is longer than ``llm.rate_limit_max_wait_seconds`` (for example the daily cap).
* ``anthropic``: Messages API with adaptive thinking, ``output_config.effort`` and the
  server-side refusal fallback.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Generic, Protocol, TypeVar

import anthropic
import httpx
from anthropic import transform_schema
from pydantic import BaseModel, ValidationError

from pulse import obs
from pulse.config import Effort, LLMConfig, LLMStage, PricingConfig

log = logging.getLogger("pulse.llm")

FALLBACK_BETA = "server-side-fallback-2026-07-01"
DEFAULT_MAX_TOKENS = 16_000

T = TypeVar("T", bound=BaseModel)
Check = Callable[[T], Sequence[str]]
"""Extra code-level check on a parsed output. Returns error strings; empty means OK."""


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class LLMError(RuntimeError):
    """Base class for every failure raised by :class:`LLMClient`."""

    def __init__(self, message: str, *, stage: str, request_id: str | None = None) -> None:
        super().__init__(f"[{stage}] {message}")
        self.stage = stage
        self.request_id = request_id


class LLMTransientError(LLMError):
    """Rate limit, overload, 5xx, timeout or network failure that persisted through retries.

    Safe to retry later (for example on the next scheduled run). ``retry_after`` (seconds) is
    set when a provider rate limit (e.g. Groq's daily cap) stopped the call: the run is paused
    until then, not failed.
    """

    def __init__(
        self,
        message: str,
        *,
        stage: str,
        request_id: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, stage=stage, request_id=request_id)
        self.retry_after = retry_after


class LLMRequestError(LLMError):
    """A non-retryable problem with the request or account (400/401/403/404/413...)."""

    def __init__(self, message: str, *, stage: str, status_code: int | None = None, **kw: Any):
        super().__init__(message, stage=stage, **kw)
        self.status_code = status_code


class LLMRefusalError(LLMError):
    """The model (and any fallback) declined the request."""

    def __init__(self, message: str, *, stage: str, category: str | None = None, **kw: Any):
        super().__init__(message, stage=stage, **kw)
        self.category = category


class LLMOutputError(LLMError):
    """The reply could not be turned into a valid output, even after repair attempts.

    ``last_output`` is the final reply parsed into the output model when it was well-formed
    but failed the extra code checks, so a caller can salvage it (``None`` otherwise).
    """

    def __init__(
        self,
        message: str,
        *,
        stage: str,
        errors: Sequence[str] = (),
        last_output: Any | None = None,
        **kw: Any,
    ):
        super().__init__(message, stage=stage, **kw)
        self.errors = list(errors)
        self.last_output = last_output


class LLMTruncatedError(LLMOutputError):
    """The reply hit ``max_tokens``. Raise ``max_tokens`` or shrink the input."""


# ---------------------------------------------------------------------------
# Usage accounting
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UsageRecord:
    stage: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    duration_s: float
    request_id: str | None = None
    stop_reason: str | None = None

    def cost_usd(self, pricing: PricingConfig) -> float:
        per_token = 1 / 1_000_000
        return (
            self.input_tokens * pricing.input
            + self.output_tokens * pricing.output
            + self.cache_read_input_tokens * pricing.cache_read
            + self.cache_creation_input_tokens * pricing.cache_write
        ) * per_token


@dataclass
class UsageTotals:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class UsageTracker:
    """Collects one :class:`UsageRecord` per API call, for logs and the run summary.

    Also counts rate-limit waits (Groq 429s and pre-emptive throttling), which explain slow
    runs on the free tier.
    """

    pricing: PricingConfig = field(default_factory=PricingConfig)
    records: list[UsageRecord] = field(default_factory=list)
    rate_limit_waits: int = 0
    rate_limit_wait_seconds: float = 0.0

    def add(self, record: UsageRecord) -> None:
        self.records.append(record)

    def record_wait(self, seconds: float) -> None:
        self.rate_limit_waits += 1
        self.rate_limit_wait_seconds += max(0.0, seconds)

    def cache_read_ratio(self, records: Iterable[UsageRecord] | None = None) -> float | None:
        """Share of prompt tokens served from the prompt cache (None before any call)."""
        t = self.totals(records)
        prompt = t.input_tokens + t.cache_read_input_tokens + t.cache_creation_input_tokens
        return round(t.cache_read_input_tokens / prompt, 4) if prompt else None

    def totals(self, records: Iterable[UsageRecord] | None = None) -> UsageTotals:
        out = UsageTotals()
        for r in self.records if records is None else records:
            out.calls += 1
            out.input_tokens += r.input_tokens
            out.output_tokens += r.output_tokens
            out.cache_creation_input_tokens += r.cache_creation_input_tokens
            out.cache_read_input_tokens += r.cache_read_input_tokens
            out.cost_usd += r.cost_usd(self.pricing)
        out.cost_usd = round(out.cost_usd, 6)
        return out

    def by_stage(self) -> dict[str, UsageTotals]:
        stages = dict.fromkeys(r.stage for r in self.records)
        return {s: self.totals(r for r in self.records if r.stage == s) for s in stages}

    def summary(self) -> dict[str, Any]:
        return {
            "total": asdict(self.totals()),
            "by_stage": {s: asdict(t) for s, t in self.by_stage().items()},
            "cache_read_ratio": self.cache_read_ratio(),
            "rate_limit_waits": self.rate_limit_waits,
            "rate_limit_wait_seconds": round(self.rate_limit_wait_seconds, 1),
            "pricing_note": "estimate at configured list prices; fallback-model calls may differ",
        }


# ---------------------------------------------------------------------------
# Provider-neutral reply
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Reply:
    """One model reply, normalised across providers.

    ``stop_reason`` is one of ``end_turn``, ``max_tokens``, ``refusal``, ``tool_use`` (or the
    provider's raw value if it is something else). ``raw`` is the provider's own object.
    """

    text: str | None
    stop_reason: str
    model: str
    raw: Any
    refusal_category: str | None = None


@dataclass(frozen=True)
class _Usage:
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    request_id: str | None = None


class _Backend(Protocol):
    def send(
        self,
        *,
        stage: LLMStage,
        system: str | list[dict[str, Any]] | None,
        messages: list[dict[str, Any]],
        effort: Effort,
        max_tokens: int,
        output_model: type[BaseModel] | None,
        tools: list[dict[str, Any]] | None,
    ) -> tuple[Reply, _Usage]: ...

    def assistant_turn(self, reply: Reply) -> dict[str, Any]: ...


@dataclass(frozen=True)
class StructuredResult(Generic[T]):
    output: T
    reply: Reply  # the final (successful) attempt
    attempts: int
    usage: list[UsageRecord]

    @property
    def message(self) -> Any:
        """The provider's raw reply object (kept for backwards compatibility)."""
        return self.reply.raw


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class LLMClient:
    """Thin, stage-aware wrapper around the configured provider.

    Pass ``client=`` to inject a fake in tests: an object with ``beta.messages.create`` for
    ``anthropic``, or an ``httpx.Client`` (e.g. on a ``MockTransport``) for ``groq``.
    """

    def __init__(
        self,
        config: LLMConfig,
        *,
        api_key: str | None = None,
        client: Any | None = None,
        tracker: UsageTracker | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.tracker = tracker or UsageTracker(pricing=config.pricing)
        if config.provider == "groq":
            self._backend: _Backend = GroqBackend(
                config, api_key=api_key, http=client, sleep=sleep, on_wait=self.tracker.record_wait
            )
        else:
            self._backend = AnthropicBackend(config, api_key=api_key, client=client)

    # -- prompt helpers -----------------------------------------------------

    @staticmethod
    def system_blocks(*parts: str, cache: bool = True) -> list[dict[str, Any]]:
        """Build a ``system`` list. With ``cache=True`` the last block gets a cache breakpoint.

        Put only static text here (prompt + theme definitions), never timestamps or run ids,
        so the prefix is byte-identical across batches and actually hits the cache. (Groq
        caches identical prefixes automatically; the breakpoint is used by Anthropic.)
        """
        blocks: list[dict[str, Any]] = [{"type": "text", "text": p} for p in parts if p]
        if cache and blocks:
            blocks[-1]["cache_control"] = {"type": "ephemeral"}
        return blocks

    # -- public calls -------------------------------------------------------

    def structured(
        self,
        *,
        stage: LLMStage,
        output_model: type[T],
        messages: list[dict[str, Any]],
        system: str | list[dict[str, Any]] | None = None,
        effort: Effort | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        checks: Sequence[Check[T]] = (),
        repair_attempts: int = 1,
    ) -> StructuredResult[T]:
        """Ask for JSON matching ``output_model``; validate, check and repair in code."""
        convo = list(messages)
        usage: list[UsageRecord] = []

        for attempt in range(1, repair_attempts + 2):
            reply, record = self._send(
                stage=stage,
                system=system,
                messages=convo,
                effort=effort,
                max_tokens=max_tokens,
                output_model=output_model,
            )
            usage.append(record)

            if reply.stop_reason == "max_tokens":
                raise LLMTruncatedError(
                    f"reply truncated at max_tokens={max_tokens}",
                    stage=stage,
                    request_id=record.request_id,
                )

            output, errors = self._validate(reply, output_model, checks)
            if output is not None and not errors:
                return StructuredResult(output=output, reply=reply, attempts=attempt, usage=usage)

            log.warning(
                "llm.invalid_output %s",
                json.dumps({"stage": stage, "attempt": attempt, "errors": errors[:10]}),
            )
            if attempt > repair_attempts:
                raise LLMOutputError(
                    f"output failed validation after {attempt} attempt(s)",
                    stage=stage,
                    errors=errors,
                    last_output=output,
                    request_id=record.request_id,
                )
            # Append-only repair turn: echo the reply unchanged, then list the errors.
            convo = [
                *convo,
                self._backend.assistant_turn(reply),
                {"role": "user", "content": _repair_prompt(errors)},
            ]

        raise AssertionError("unreachable")  # pragma: no cover

    def create(
        self,
        *,
        stage: LLMStage,
        messages: list[dict[str, Any]],
        system: str | list[dict[str, Any]] | None = None,
        effort: Effort | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        """A plain call (used by the delivery agent's tool loop). Returns the raw reply."""
        reply, _ = self._send(
            stage=stage,
            system=system,
            messages=messages,
            effort=effort,
            max_tokens=max_tokens,
            tools=tools,
        )
        return reply.raw

    # -- internals ----------------------------------------------------------

    def _send(
        self,
        *,
        stage: LLMStage,
        system: str | list[dict[str, Any]] | None,
        messages: list[dict[str, Any]],
        effort: Effort | None,
        max_tokens: int,
        output_model: type[BaseModel] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> tuple[Reply, UsageRecord]:
        started = time.monotonic()
        reply, used = self._backend.send(
            stage=stage,
            system=system,
            messages=messages,
            effort=effort or self.config.effort.for_stage(stage),
            max_tokens=max_tokens,
            output_model=output_model,
            tools=tools,
        )
        record = UsageRecord(
            stage=stage,
            model=reply.model,
            input_tokens=used.input_tokens,
            output_tokens=used.output_tokens,
            cache_creation_input_tokens=used.cache_creation_input_tokens,
            cache_read_input_tokens=used.cache_read_input_tokens,
            duration_s=round(time.monotonic() - started, 3),
            request_id=used.request_id,
            stop_reason=reply.stop_reason,
        )
        self.tracker.add(record)
        payload = asdict(record) | {"cost_usd": round(record.cost_usd(self.tracker.pricing), 6)}
        call = {("call_stage" if k == "stage" else k): v for k, v in payload.items()}
        log.info("llm.usage %s", json.dumps(payload), extra=obs.fields(event="llm.call", **call))
        obs.emit_usage(payload)

        if reply.stop_reason == "refusal":
            raise LLMRefusalError(
                f"request declined (category={reply.refusal_category})",
                stage=stage,
                category=reply.refusal_category,
                request_id=record.request_id,
            )
        return reply, record

    @staticmethod
    def _validate(
        reply: Reply, output_model: type[T], checks: Sequence[Check[T]]
    ) -> tuple[T | None, list[str]]:
        if not reply.text:
            return None, ["reply contained no JSON text block"]
        try:
            output = output_model.model_validate_json(reply.text)
        except ValidationError as exc:
            return None, [
                f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
                for e in exc.errors()
            ]
        errors = [err for check in checks for err in check(output)]
        return output, errors


def _repair_prompt(errors: Sequence[str]) -> str:
    bullet_list = "\n".join(f"- {e}" for e in errors)
    return (
        "Your previous reply did not pass validation:\n"
        f"{bullet_list}\n\n"
        "Reply again with the complete corrected JSON. Fix every error above and change "
        "nothing else."
    )


# ---------------------------------------------------------------------------
# Anthropic backend
# ---------------------------------------------------------------------------


class AnthropicBackend:
    def __init__(self, config: LLMConfig, *, api_key: str | None, client: Any | None) -> None:
        self.config = config
        if client is None:
            kwargs: dict[str, Any] = {
                "max_retries": config.max_retries,
                "timeout": config.timeout_seconds,
            }
            if api_key:
                kwargs["api_key"] = api_key
            client = anthropic.Anthropic(**kwargs)
        self._client = client

    def send(
        self,
        *,
        stage: LLMStage,
        system: str | list[dict[str, Any]] | None,
        messages: list[dict[str, Any]],
        effort: Effort,
        max_tokens: int,
        output_model: type[BaseModel] | None,
        tools: list[dict[str, Any]] | None,
    ) -> tuple[Reply, _Usage]:
        output_config: dict[str, Any] = {"effort": effort}
        if output_model is not None:
            output_config["format"] = {
                "type": "json_schema",
                "schema": transform_schema(output_model),
            }
        params: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": max_tokens,
            "messages": messages,
            # Claude Opus 5.5 always thinks adaptively; effort is the depth control.
            "thinking": {"type": "adaptive"},
            "output_config": output_config,
        }
        if system:
            params["system"] = system
        if tools:
            params["tools"] = tools
            params["tool_choice"] = {"type": "auto"}
        if self.config.refusal_fallback:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"

        try:
            message = self._client.beta.messages.create(**params)
        except anthropic.APIConnectionError as exc:  # includes APITimeoutError
            raise LLMTransientError(f"connection failed: {exc}", stage=stage) from exc
        except anthropic.RateLimitError as exc:
            raise LLMTransientError(
                "rate limited after retries", stage=stage, request_id=exc.request_id
            ) from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500 or exc.status_code in (408, 409):
                raise LLMTransientError(
                    f"server error {exc.status_code}: {exc.message}",
                    stage=stage,
                    request_id=exc.request_id,
                ) from exc
            raise LLMRequestError(
                f"request rejected ({exc.status_code}): {exc.message}",
                stage=stage,
                status_code=exc.status_code,
                request_id=exc.request_id,
            ) from exc
        except TypeError as exc:  # the SDK raises this when no credentials resolve
            if "authentication" not in str(exc).lower():
                raise
            raise LLMRequestError(
                "no Anthropic credentials: set ANTHROPIC_API_KEY in .env", stage=stage
            ) from exc

        u = message.usage
        details = getattr(message, "stop_details", None)
        reply = Reply(
            text=next((b.text for b in message.content if b.type == "text"), None),
            stop_reason=message.stop_reason,
            model=getattr(message, "model", self.config.model),
            raw=message,
            refusal_category=getattr(details, "category", None),
        )
        used = _Usage(
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
            request_id=getattr(message, "_request_id", None),
        )
        return reply, used

    def assistant_turn(self, reply: Reply) -> dict[str, Any]:
        # Echo the full reply (thinking blocks included) unchanged.
        return {"role": "assistant", "content": reply.raw.content}


# ---------------------------------------------------------------------------
# Groq backend
# ---------------------------------------------------------------------------

_GROQ_STOP = {
    "stop": "end_turn",
    "length": "max_tokens",
    "content_filter": "refusal",
    "tool_calls": "tool_use",
}
_GROQ_EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}
# Constraint keywords moved into the description instead of being sent to Groq; pydantic
# still enforces them when the reply is validated.
_STRIP_KEYS = (
    "title",
    "default",
    "minItems",
    "maxItems",
    "minLength",
    "maxLength",
    "pattern",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "format",
    "uniqueItems",
)
_DURATION_RE = re.compile(
    r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?"
    r"(?:(\d+(?:\.\d+)?)ms)?$"
)
_RATE_LIMIT_WAITS = 30  # 429 waits per request before giving up


def groq_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema for Groq strict mode: every property required, no extra properties, and
    validation keywords moved into descriptions (code enforces them on the parsed reply)."""
    schema = copy.deepcopy(transform_schema(model))

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            moved = {k: node.pop(k) for k in _STRIP_KEYS if k in node}
            moved.pop("title", None)
            moved.pop("default", None)
            if moved:
                hint = ", ".join(f"{k}: {v}" for k, v in moved.items())
                desc = node.get("description", "")
                node["description"] = f"{desc}\n\n{{{hint}}}".strip()
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(schema)
    return schema


def _parse_duration(value: str | None) -> float | None:
    """Groq reset headers look like ``7.66s``, ``1m30s``, ``2h3m4s`` or ``120ms``."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        pass
    m = _DURATION_RE.match(value.strip())
    if not m or not any(m.groups()):
        return None
    h, mi, s, ms = (float(g) if g else 0.0 for g in m.groups())
    return h * 3600 + mi * 60 + s + ms / 1000


def _text_of(content: Any) -> str:
    if content is None:  # an assistant turn that only carries tool_calls
        return ""
    if isinstance(content, str):
        return content
    return "\n\n".join(b.get("text", "") for b in content if isinstance(b, dict))


CHARS_PER_TOKEN = 3.5


def estimate_request_tokens(
    *,
    system: str | list[dict[str, Any]] | None,
    messages: Sequence[dict[str, Any]],
    output_model: type[BaseModel] | None,
    max_tokens: int,
) -> int:
    """Conservative size of one request, reply allowance included, as the Groq backend
    counts it for rate limiting. Request builders use it to stay under the per-minute budget.
    """
    chars = len(_text_of(system)) if system else 0
    chars += sum(len(_text_of(m["content"])) for m in messages)
    if output_model is not None:
        chars += len(json.dumps(_response_format(output_model, strict=False)))
    return int(chars / CHARS_PER_TOKEN) + max_tokens


def _response_format(output_model: type[BaseModel], *, strict: bool) -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": output_model.__name__,
            "strict": strict,
            "schema": groq_json_schema(output_model),
        },
    }


class GroqBackend:
    def __init__(
        self,
        config: LLMConfig,
        *,
        api_key: str | None,
        http: httpx.Client | None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        on_wait: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config
        self._sleep = sleep
        self._clock = clock
        self._on_wait = on_wait or (lambda _s: None)
        self._remaining_tokens: int | None = None
        self._tokens_reset_at = 0.0
        if http is None:
            if not api_key:
                raise LLMRequestError(
                    "no Groq API key: set GROQ_API_KEY in .env (see .env.example)",
                    stage="setup",
                )
            http = httpx.Client(
                base_url=config.base_url or "",
                timeout=config.timeout_seconds,
                headers={"Authorization": f"Bearer {api_key}"},
            )
        self._http = http

    # -- request ------------------------------------------------------------

    def send(
        self,
        *,
        stage: LLMStage,
        system: str | list[dict[str, Any]] | None,
        messages: list[dict[str, Any]],
        effort: Effort,
        max_tokens: int,
        output_model: type[BaseModel] | None,
        tools: list[dict[str, Any]] | None,
    ) -> tuple[Reply, _Usage]:
        msgs: list[dict[str, Any]] = []
        if system:
            msgs.append({"role": "system", "content": _text_of(system)})
        msgs += [{**m, "content": _text_of(m["content"])} for m in messages]
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": msgs,
            "max_completion_tokens": max_tokens,
        }
        if self.config.model and self.config.model.startswith("openai/gpt-oss"):
            body["reasoning_effort"] = _GROQ_EFFORT[effort]
        if output_model is not None:
            body["response_format"] = _response_format(output_model, strict=self.config.strict_json)
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        response = self._post(stage, body)
        data = response.json()
        request_id = response.headers.get("x-request-id") or data.get("id")
        if response.status_code == 400:
            # Best-effort JSON mode reports schema failures as 400 json_validate_failed with
            # the generation attached; hand it back so the repair loop can fix it.
            failed = (data.get("error") or {}).get("failed_generation")
            reply = Reply(
                text=failed or "", stop_reason="end_turn", model=self.config.model or "", raw=data
            )
            return reply, _Usage(0, 0, request_id=request_id)

        choice = data["choices"][0]
        finish = choice.get("finish_reason") or "stop"
        usage = data.get("usage") or {}
        cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        reply = Reply(
            text=choice["message"].get("content"),
            stop_reason=_GROQ_STOP.get(finish, finish),
            model=data.get("model") or self.config.model or "",
            raw=data,
            refusal_category="content_filter" if finish == "content_filter" else None,
        )
        used = _Usage(
            input_tokens=max(0, int(usage.get("prompt_tokens") or 0) - cached),
            output_tokens=int(usage.get("completion_tokens") or 0),
            cache_read_input_tokens=cached,
            request_id=request_id,
        )
        return reply, used

    def assistant_turn(self, reply: Reply) -> dict[str, Any]:
        return {"role": "assistant", "content": reply.text or ""}

    # -- transport, retries and rate limits ---------------------------------

    def _post(self, stage: LLMStage, body: dict[str, Any]) -> httpx.Response:
        estimate = self._estimate_tokens(body)
        failures = 0
        waits = 0
        while True:
            self._throttle(estimate)
            try:
                response = self._http.post("/chat/completions", json=body)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                failures += 1
                if failures > self.config.max_retries:
                    raise LLMTransientError(f"connection failed: {exc}", stage=stage) from exc
                self._sleep(min(2.0**failures, 30.0))
                continue

            self._update_limits(response.headers)
            status = response.status_code
            request_id = response.headers.get("x-request-id")
            if status < 300:
                return response
            if status == 429:
                wait = self._retry_after(response)
                waits += 1
                if wait > self.config.rate_limit_max_wait_seconds or waits > _RATE_LIMIT_WAITS:
                    raise LLMTransientError(
                        f"Groq rate limit: next window in {wait:.0f}s "
                        f"({_error_message(response)}). Resume later.",
                        stage=stage,
                        request_id=request_id,
                        retry_after=wait,
                    )
                log.info("llm.rate_limited %s", json.dumps({"stage": stage, "wait_s": wait}))
                self._on_wait(wait)
                self._sleep(wait)
                continue
            if status >= 500 or status in (408, 409):
                failures += 1
                if failures > self.config.max_retries:
                    raise LLMTransientError(
                        f"server error {status}: {_error_message(response)}",
                        stage=stage,
                        request_id=request_id,
                    )
                self._sleep(min(2.0**failures, 30.0))
                continue
            if status == 400 and _error_code(response) == "json_validate_failed":
                return response
            hint = ""
            if status == 413 or "too large" in _error_message(response).lower():
                hint = (
                    f" (~{estimate} tokens incl. max_tokens; reduce the batch size or "
                    "max_tokens to fit the per-minute token limit)"
                )
            raise LLMRequestError(
                f"request rejected ({status}): {_error_message(response)}{hint}",
                stage=stage,
                status_code=status,
                request_id=request_id,
            )

    @staticmethod
    def _estimate_tokens(body: dict[str, Any]) -> int:
        chars = sum(len(m.get("content") or "") for m in body["messages"])
        chars += sum(
            len(json.dumps(m["tool_calls"])) for m in body["messages"] if "tool_calls" in m
        )
        chars += len(json.dumps(body.get("response_format", "")))
        if "tools" in body:
            chars += len(json.dumps(body["tools"]))
        return int(chars / 3.5) + int(body.get("max_completion_tokens") or 0)

    def _throttle(self, estimate: int) -> None:
        """Wait for the token window to reset if the next request would not fit in it."""
        if self._remaining_tokens is None or estimate <= self._remaining_tokens:
            return
        wait = self._tokens_reset_at - self._clock()
        if wait > 0:
            log.info(
                "llm.throttle %s",
                json.dumps(
                    {
                        "need": estimate,
                        "remaining": self._remaining_tokens,
                        "wait_s": round(wait, 2),
                    }
                ),
            )
            pause = min(wait + 0.25, self.config.rate_limit_max_wait_seconds)
            self._on_wait(pause)
            self._sleep(pause)
        self._remaining_tokens = None

    def _update_limits(self, headers: httpx.Headers) -> None:
        remaining = headers.get("x-ratelimit-remaining-tokens")
        reset = _parse_duration(headers.get("x-ratelimit-reset-tokens"))
        if remaining is not None:
            try:
                self._remaining_tokens = int(float(remaining))
            except ValueError:
                self._remaining_tokens = None
        if reset is not None:
            self._tokens_reset_at = self._clock() + reset

    @staticmethod
    def _retry_after(response: httpx.Response) -> float:
        for header in ("retry-after", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
            value = _parse_duration(response.headers.get(header))
            if value is not None:
                return value
        return 10.0


def _error_body(response: httpx.Response) -> dict[str, Any]:
    try:
        return response.json().get("error") or {}
    except (ValueError, AttributeError):
        return {}


def _error_code(response: httpx.Response) -> str | None:
    return _error_body(response).get("code")


def _error_message(response: httpx.Response) -> str:
    return str(_error_body(response).get("message") or response.text[:300])
