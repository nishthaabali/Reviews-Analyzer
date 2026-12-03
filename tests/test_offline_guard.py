"""Phase 9: the suite runs offline. The session-wide guard in conftest.py refuses every
non-loopback DNS lookup and connection; this checks the guard itself is in force."""

from __future__ import annotations

import socket

import httpx
import pytest

from tests import conftest

pytestmark = pytest.mark.skipif(conftest.LIVE, reason="the guard is lifted for live tests")


def test_dns_and_outbound_connections_are_refused_and_recorded() -> None:
    with pytest.raises(OSError, match="network access is disabled"):
        socket.getaddrinfo("play.google.com", 443)
    with pytest.raises(OSError, match="network access is disabled"), socket.socket() as s:
        s.connect(("8.8.8.8", 53))
    with pytest.raises(httpx.ConnectError, match="network access is disabled"):
        httpx.get("https://api.groq.com/openai/v1/models", timeout=2)
    assert len(conftest._blocked) == 3
    conftest._blocked.clear()  # expected here; any other test that does this fails


def test_loopback_stays_open_for_the_event_loop() -> None:
    a, b = socket.socketpair()  # what asyncio's Windows event loop does internally
    with a, b:
        a.sendall(b"ok")
        assert b.recv(2) == b"ok"
    assert socket.getaddrinfo("localhost", 0)
