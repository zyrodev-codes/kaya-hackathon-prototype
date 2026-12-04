"""Environment handling (Execution_Plan 2.1)."""

from __future__ import annotations

import pytest

from amber import config
from amber.core.service import AmberService


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("AMBER_LLM_PROVIDER", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
                "OLLAMA_MODEL", "AMBER_PLANNER_MODEL", "AMBER_WORKER_MODEL", "AMBER_LLM_CACHE"):
        monkeypatch.delenv(var, raising=False)


def test_test_suite_runs_offline_by_default():
    assert config.is_offline() is True
    assert config.llm_provider() == "none"


def test_service_follows_the_offline_env_var(tmp_path, monkeypatch):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")
    assert AmberService(db_path=str(tmp_path / "a.db")).force_offline is False
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "1")
    assert AmberService(db_path=str(tmp_path / "b.db")).force_offline is True
    assert AmberService(db_path=str(tmp_path / "c.db"), force_offline=False).force_offline is False


def test_gemini_key_selects_gemini_and_no_key_is_deterministic(monkeypatch):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")
    assert config.startup_summary()["provider"] == "deterministic"
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AMBER_PLANNER_MODEL", "planner-x")
    assert config.llm_provider() == "gemini"
    line = config.startup_line()
    assert "provider=gemini" in line and "planner_model=planner-x" in line
    assert "test-key-not-real" not in line  # keys are never logged


def test_explicit_provider_without_key_falls_back_to_deterministic(monkeypatch):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")
    monkeypatch.setenv("AMBER_LLM_PROVIDER", "gemini")
    assert config.llm_provider() == "none"
    monkeypatch.setenv("AMBER_LLM_PROVIDER", "nonsense")
    with pytest.raises(ValueError):
        config.llm_provider()


def test_offline_mode_beats_a_present_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "1")
    assert config.llm_provider() == "none"


def test_dotenv_does_not_override_existing_variables(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("AMBER_PLANNER_MODEL=from-file\nAMBER_WORKER_MODEL=from-file\n", encoding="utf-8")
    monkeypatch.setenv("AMBER_PLANNER_MODEL", "from-shell")
    monkeypatch.setenv("AMBER_WORKER_MODEL", "tmp")
    monkeypatch.delenv("AMBER_WORKER_MODEL")  # registers cleanup, so the value load_env sets below does not leak
    assert config.load_env(str(env_file)) is True
    assert config.planner_model() == "from-shell"  # existing variable wins
    assert config.worker_model() == "from-file"  # unset variable is filled from the file
    assert config.load_env(str(tmp_path / "missing.env")) is False
