"""OpenAI and any OpenAI-style endpoint (Groq, OpenRouter, ...). Set AMBER_OPENAI_BASE_URL for non-OpenAI hosts."""

from __future__ import annotations

from typing import List

from amber.llm.providers.base import Provider
from amber.llm.types import LLMError, ProviderResponse


class OpenAICompatibleProvider(Provider):
    name = "openai_compatible"

    @staticmethod
    def default_base_url() -> str:
        return "https://api.openai.com/v1"

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def complete(self, *, model: str, system: str, user: str, max_tokens: int, temperature: float) -> ProviderResponse:
        payload = {
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        }
        data = self._request("POST", f"{self.base_url}/chat/completions", self._headers(), payload)
        choices = data.get("choices") or []
        text = ((choices[0].get("message") or {}).get("content") if choices else None) or ""
        if not text.strip():
            raise LLMError("empty", "openai_compatible: empty completion")
        usage = data.get("usage") or {}
        return ProviderResponse(text=text, input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                                model=data.get("model") or model)

    def list_models(self) -> List[str]:
        data = self._request("GET", f"{self.base_url}/models", self._headers())
        return sorted(str(m.get("id")) for m in data.get("data", []) if m.get("id"))
