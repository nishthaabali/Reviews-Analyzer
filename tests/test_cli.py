from __future__ import annotations

import json

from typer.testing import CliRunner

from pulse.main import app
from tests.conftest import REPO_CONFIG

runner = CliRunner()


def test_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("run", "deliver", "status", "doctor"):
        assert command in result.output


def test_doctor_reports_config_without_network() -> None:
    result = runner.invoke(app, ["--config", str(REPO_CONFIG), "doctor"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["llm_provider"] == "groq" and report["model"] == "openai/gpt-oss-120b"
    assert report["play_store_app_id"] == "com.nextbillion.groww"


def test_doctor_llm_without_key_fails_with_a_clear_message(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")  # no .env here
    result = runner.invoke(app, ["--config", str(cfg), "doctor", "--llm"])
    assert result.exit_code == 1
    assert "GROQ_API_KEY" in result.output and "Traceback" not in result.output


def test_run_rejects_malformed_week() -> None:
    result = runner.invoke(app, ["--config", str(REPO_CONFIG), "run", "--week", "2026-48"])
    assert result.exit_code == 2


def test_bad_config_path_exits_2(tmp_path) -> None:
    result = runner.invoke(app, ["--config", str(tmp_path / "missing.yaml"), "doctor"])
    assert result.exit_code == 2
