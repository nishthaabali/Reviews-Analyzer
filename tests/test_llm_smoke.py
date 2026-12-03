"""Live smoke test (Phase 0 exit criterion): one tiny structured request to the LLM.

Skipped unless PULSE_LIVE_TESTS=1, so the default test run stays offline and free.
"""

from __future__ import annotations

import os

import pytest

from pulse.config import load_settings
from pulse.llm import LLMClient
from pulse.main import SmokeReply
from tests.conftest import REPO_CONFIG

pytestmark = pytest.mark.live


@pytest.mark.skipif(os.environ.get("PULSE_LIVE_TESTS") != "1", reason="set PULSE_LIVE_TESTS=1")
def test_tiny_structured_request_round_trips() -> None:
    settings = load_settings(REPO_CONFIG)
    client = LLMClient(settings.llm, api_key=settings.llm_api_key())

    result = client.structured(
        stage="smoke",
        output_model=SmokeReply,
        messages=[{"role": "user", "content": 'Return status "ok" and echo the word "groww".'}],
        max_tokens=2000,
    )

    assert result.output.status == "ok"
    assert result.output.echo.lower() == "groww"
    assert client.tracker.totals().output_tokens > 0
