"""Runtime configuration: .env loading, offline mode, LLM provider selection (Execution_Plan 2.1).

Rules
- `load_env()` is called only by entry points (CLI, MCP stdio). Importing a module never reads `.env`, so tests are not
  affected by a developer's local keys.
- Variables already present in the process environment win over `.env`.
- Nothing here ever returns or logs a secret.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Dict, Optional

logger = logging.getLogger("amber.config")

_TRUE = ("1", "true", "yes", "on")

PROVIDERS = ("gemini", "openai_compatible", "anthropic", "ollama", "none")

_KEY_VARS = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openai_compatible": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
}


def load_env(path: Optional[str] = None) -> bool:
    """Load a .env file into os.environ without overriding existing variables. Returns True if a file was read."""
    try:
        from dotenv import load_dotenv
    except ImportError:  # python-dotenv is a declared dependency; degrade quietly if it is missing
        logger.warning("python-dotenv is not installed; .env was not loaded")
        return False
    env_path = Path(path) if path else Path.cwd() / ".env"
    if not env_path.is_file():
        return False
    return bool(load_dotenv(env_path, override=False))


def is_offline() -> bool:
    """True when the deterministic path is forced (AMBER_OFFLINE_MODE=1)."""
    return os.getenv("AMBER_OFFLINE_MODE", "0").strip().lower() in _TRUE


def provider_key(provider: str) -> Optional[str]:
    for var in _KEY_VARS.get(provider, ()):
        value = os.getenv(var, "").strip()
        if value:
            return value
    return None


def llm_provider() -> str:
    """Selected provider: AMBER_LLM_PROVIDER, else the first provider that has a key, else 'none'."""
    if is_offline():
        return "none"
    explicit = os.getenv("AMBER_LLM_PROVIDER", "").strip().lower()
    if explicit:
        if explicit not in PROVIDERS:
            raise ValueError(f"AMBER_LLM_PROVIDER={explicit!r} is not one of {', '.join(PROVIDERS)}")
        if explicit in _KEY_VARS and not provider_key(explicit):
            logger.warning("AMBER_LLM_PROVIDER=%s but its API key is not set; running deterministic", explicit)
            return "none"
        if explicit == "openai_compatible" and not provider_key("openai_compatible") and not os.getenv("AMBER_OPENAI_BASE_URL"):
            return "none"
        return explicit
    for candidate in ("gemini", "anthropic", "openai_compatible"):
        if provider_key(candidate):
            return candidate
    if os.getenv("OLLAMA_MODEL", "").strip():
        return "ollama"
    return "none"


def specialist_mode() -> str:
    """How the specialists read documents: 'auto' (LLM when a provider is configured, else deterministic), 'llm', or 'deterministic'."""
    mode = os.getenv("AMBER_SPECIALIST_MODE", "auto").strip().lower() or "auto"
    if mode not in ("auto", "llm", "deterministic"):
        raise ValueError(f"AMBER_SPECIALIST_MODE={mode!r} is not one of auto, llm, deterministic")
    return mode


def planner_model() -> Optional[str]:
    return os.getenv("AMBER_PLANNER_MODEL", "").strip() or None


def worker_model() -> Optional[str]:
    return os.getenv("AMBER_WORKER_MODEL", "").strip() or planner_model()


def fallback_models() -> list:
    """Models of the same provider to try, in order, when the chosen model is overloaded or unavailable (comma separated)."""
    return [m.strip() for m in os.getenv("AMBER_LLM_FALLBACK_MODELS", "").split(",") if m.strip()]


def llm_timeout_seconds() -> float:
    """Per-request timeout. Short on purpose: a hung model should fail over, not stall the job."""
    raw = os.getenv("AMBER_LLM_TIMEOUT_S", "").strip()
    try:
        value = float(raw) if raw else 45.0
    except ValueError:
        value = 45.0
    return value if value > 0 else 45.0


def cache_mode() -> str:
    mode = os.getenv("AMBER_LLM_CACHE", "off").strip().lower()
    return mode if mode in ("off", "read", "readwrite") else "off"


def startup_summary() -> Dict[str, object]:
    provider = llm_provider()
    return {
        "provider": provider if provider != "none" else "deterministic",
        "planner_model": planner_model() if provider != "none" else None,
        "worker_model": worker_model() if provider != "none" else None,
        "offline": is_offline(),
        "cache": cache_mode(),
    }


def startup_line() -> str:
    s = startup_summary()
    return (
        f"Amber LLM config: provider={s['provider']} planner_model={s['planner_model'] or '-'} "
        f"worker_model={s['worker_model'] or '-'} offline={'yes' if s['offline'] else 'no'} cache={s['cache']}"
    )
