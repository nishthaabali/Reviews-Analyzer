from __future__ import annotations

import json
import os
import socket
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_CONFIG = REPO_ROOT / "config.yaml"

# ---------------------------------------------------------------------------
# Offline guard (Phase 9 exit criterion: the whole suite runs with no network)
# ---------------------------------------------------------------------------

LIVE = os.environ.get("PULSE_LIVE_TESTS") == "1"  # read once, before _isolate_env runs
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "", None}
_blocked: list[str] = []


def _is_local(host: Any) -> bool:
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    return host in _LOCAL_HOSTS or (isinstance(host, str) and host.startswith("127."))


@pytest.fixture(scope="session", autouse=True)
def _offline() -> Iterator[None]:
    """Refuse every non-loopback connection and DNS lookup for the whole session.

    Loopback stays open because asyncio's event loop uses a local socket pair on Windows.
    A blocked attempt raises *and* is recorded, so code that swallows network errors (for
    example the Play Store retry loop) still fails the test via ``_no_network_attempts``.
    ``PULSE_LIVE_TESTS=1`` lifts the guard for the opt-in live tests.
    """
    if LIVE:
        yield
        return
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def refuse(what: str) -> OSError:
        _blocked.append(what)
        return OSError(f"network access is disabled in tests: {what}")

    def getaddrinfo(host, *args, **kwargs):
        if not _is_local(host):
            raise refuse(f"DNS lookup of {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    def connect(self, address):
        if isinstance(address, tuple) and not _is_local(address[0]):
            raise refuse(f"connect to {address!r}")
        return real_connect(self, address)

    def connect_ex(self, address):
        if isinstance(address, tuple) and not _is_local(address[0]):
            raise refuse(f"connect to {address!r}")
        return real_connect_ex(self, address)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socket, "getaddrinfo", getaddrinfo)
        mp.setattr(socket.socket, "connect", connect)
        mp.setattr(socket.socket, "connect_ex", connect_ex)
        yield


@pytest.fixture(autouse=True)
def _no_network_attempts() -> Iterator[None]:
    """Fail any test that tried to reach the network, even if the code caught the error."""
    _blocked.clear()
    yield
    attempts, _blocked[:] = list(_blocked), []
    assert not attempts, f"test tried to use the network: {attempts[:3]}"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's shell env from leaking into config tests."""
    import os

    for key in list(os.environ):
        if key.startswith("PULSE_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _no_real_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never reach the real MCP server (it writes to a real Google account). Delivery
    tests pass an in-process fake server instead, which never uses the HTTP transport."""

    def refuse(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a test tried to open a real MCP connection")

    monkeypatch.setattr("pulse.delivery.mcp_client._http_transport", refuse)


def fake_message(
    payload: Any = None,
    *,
    text: str | None = None,
    stop_reason: str = "end_turn",
    input_tokens: int = 100,
    output_tokens: int = 20,
    cache_read: int = 0,
    cache_write: int = 0,
    category: str | None = None,
    model: str = "claude-opus-5-5",
) -> SimpleNamespace:
    """A stand-in for ``BetaMessage`` with the attributes LLMClient reads."""
    content: list[SimpleNamespace] = [SimpleNamespace(type="thinking", thinking="", signature="s")]
    body = text if text is not None else (json.dumps(payload) if payload is not None else None)
    if body is not None:
        content.append(SimpleNamespace(type="text", text=body))
    msg = SimpleNamespace(
        content=content,
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category=category) if stop_reason == "refusal" else None,
        model=model,
        usage=SimpleNamespace(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_input_tokens=cache_read,
            cache_creation_input_tokens=cache_write,
        ),
    )
    msg._request_id = "req_test"
    return msg


class FakeAnthropic:
    """Scripted ``client.beta.messages.create``: returns (or raises) queued items in order."""

    def __init__(self, *responses: Any) -> None:
        self._queue = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **params: Any) -> Any:
        self.calls.append(params)
        item = self._queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


FIXTURES = Path(__file__).resolve().parent / "fixtures"


def make_settings(tmp_path: Path, **ingest_overrides: Any):
    """Repo config with storage under ``tmp_path`` and no real sleeping between pages."""
    from pulse.config import IngestConfig, StorageConfig, load_settings

    settings = load_settings(REPO_CONFIG)
    ingest = {
        **settings.ingest.model_dump(),
        "sleep_seconds": 0.0,
        "jitter_seconds": 0.0,
        "backoff_base_seconds": 0.0,
        **ingest_overrides,
    }
    return settings.model_copy(
        update={
            "ingest": IngestConfig.model_validate(ingest),
            "storage": StorageConfig(
                data_dir=tmp_path / "data", out_dir=tmp_path / "out", db_path=tmp_path / "p.db"
            ),
        }
    )
