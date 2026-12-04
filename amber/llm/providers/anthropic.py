"""Anthropic Messages API."""

from __future__ import annotations

from typing import List

from amber.llm.providers.base import Provider
from amber.llm.types import LLMError, ProviderResponse


class AnthropicProvider(Provider):
    name = "anthropic"

    @staticmethod
    def default_base_url() -> str:
        return "https://api.anthropic.com/v1"

    def _headers(self) -> dict:
        if not self.api_key:
            raise LLMError("config", "anthropic: ANTHROPIC_API_KEY is not set")
        return {"x-api-key": self.api_key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"}

    def complete(self, *, model: str, system: str, user: str, max_tokens: int, temperature: float) -> ProviderResponse:
        # temperature is left at the API default: some current models reject an explicit value
        payload = {"model": model, "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": user}]}
        data = self._request("POST", f"{self.base_url}/messages", self._headers(), payload)
        text = "".join(b.get("text", "") for b in data.get("content", []) if isinstance(b, dict) and b.get("type") == "text")
        if not text.strip():
            raise LLMError("empty", "anthropic: empty completion")
        usage = data.get("usage") or {}
        return ProviderResponse(text=text, input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                                model=data.get("model") or model)

    def list_models(self) -> List[str]:
        data = self._request("GET", f"{self.base_url}/models?limit=100", self._headers())
        return sorted(str(m.get("id")) for m in data.get("data", []) if m.get("id"))
