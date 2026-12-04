"""Provider registry."""

from __future__ import annotations

import os
from typing import Optional

import httpx

from amber import config
from amber.llm.providers.anthropic import AnthropicProvider
from amber.llm.providers.base import Provider
from amber.llm.providers.gemini import GeminiProvider
from amber.llm.providers.ollama import OllamaProvider
from amber.llm.providers.openai_compatible import OpenAICompatibleProvider
from amber.llm.types import LLMError

__all__ = ["Provider", "build_provider"]


def build_provider(name: str, http: Optional[httpx.Client] = None) -> Provider:
    """Create a provider from environment configuration. Raises LLMError('config') if unusable."""
    if name == "gemini":
        return GeminiProvider(api_key=config.provider_key("gemini"), http=http)
    if name == "anthropic":
        return AnthropicProvider(api_key=config.provider_key("anthropic"), http=http)
    if name == "openai_compatible":
        return OpenAICompatibleProvider(api_key=config.provider_key("openai_compatible"),
                                        base_url=os.getenv("AMBER_OPENAI_BASE_URL") or None, http=http)
    if name == "ollama":
        return OllamaProvider(base_url=os.getenv("OLLAMA_HOST") or None, http=http)
    raise LLMError("config", f"unknown LLM provider {name!r}")
