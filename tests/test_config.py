from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from pulse.config import ConfigError, load_settings
from tests.conftest import REPO_CONFIG


def _write_config(tmp_path: Path, **sections: dict) -> Path:
    base = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    for name, values in sections.items():
        base[name] = {**base.get(name, {}), **values}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(base), encoding="utf-8")
    return path


def test_repo_config_loads_with_expected_values() -> None:
    s = load_settings(REPO_CONFIG)
    assert s.product.play_store_app_id == "com.nextbillion.groww"
    assert 8 <= s.window.weeks <= 12
    assert s.llm.provider == "groq" and s.llm.model == "openai/gpt-oss-120b"
    assert s.llm.base_url == "https://api.groq.com/openai/v1"
    assert s.llm.effort.for_stage("classify") == "low"
    assert s.llm.effort.for_stage("themes") == "medium"
    assert s.analysis.max_themes == 5 and s.analysis.max_words == 250
    assert "send" not in " ".join(s.mcp.tool_allowlist).lower()


def test_relative_storage_paths_resolve_next_to_config(tmp_path: Path) -> None:
    s = load_settings(_write_config(tmp_path))
    assert s.storage.data_dir == (tmp_path / "data").resolve()
    assert s.storage.db_path == (tmp_path / "data" / "pulse.db").resolve()


def test_env_var_overrides_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PULSE_WINDOW__WEEKS", "9")
    monkeypatch.setenv("PULSE_LLM__EFFORT__CLASSIFY", "medium")
    s = load_settings(_write_config(tmp_path))
    assert s.window.weeks == 9
    assert s.llm.effort.classify == "medium"


def test_api_key_read_from_dotenv_next_to_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    path = _write_config(tmp_path)
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=sk-test-123\n", encoding="utf-8")
    s = load_settings(path)
    assert s.anthropic_api_key is not None
    assert s.anthropic_api_key.get_secret_value() == "sk-test-123"
    assert "sk-test-123" not in repr(s)


@pytest.mark.parametrize("weeks", [7, 13])
def test_window_outside_8_to_12_weeks_is_rejected(tmp_path: Path, weeks: int) -> None:
    with pytest.raises(ConfigError, match="weeks"):
        load_settings(_write_config(tmp_path, window={"weeks": weeks}))


@pytest.mark.parametrize("draft_to", ["a@x.com,b@x.com", "a@x.com; b@x.com", ""])
def test_draft_to_must_be_a_single_recipient(tmp_path: Path, draft_to: str) -> None:
    with pytest.raises(ConfigError, match="draft_to"):
        load_settings(_write_config(tmp_path, delivery={"draft_to": draft_to}))


def test_more_than_five_themes_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="max_themes"):
        load_settings(_write_config(tmp_path, analysis={"max_themes": 6}))


def test_unknown_key_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="typo_key"):
        load_settings(_write_config(tmp_path, window={"typo_key": 1}))


def test_missing_config_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_settings(tmp_path / "nope.yaml")
