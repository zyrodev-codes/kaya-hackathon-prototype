"""Local Ollama daemon (zero cost)."""

from __future__ import annotations

from typing import List

from amber.llm.providers.base import Provider
from amber.llm.types import LLMError, ProviderResponse


class OllamaProvider(Provider):
    name = "ollama"

    @staticmethod
    def default_base_url() -> str:
        return "http://localhost:11434"

    def complete(self, *, model: str, system: str, user: str, max_tokens: int, temperature: float) -> ProviderResponse:
        headers = {"Content-Type": "application/json"}
        options = {"num_predict": max_tokens, "temperature": temperature}
        try:
            data = self._request("POST", f"{self.base_url}/api/chat", headers, {
                "model": model, "stream": False, "format": "json", "options": options,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            })
            text = (data.get("message") or {}).get("content") or ""
        except LLMError as exc:
            if exc.status != 404:  # older daemons only have /api/generate
                raise
            data = self._request("POST", f"{self.base_url}/api/generate", headers, {
                "model": model, "stream": False, "format": "json", "options": options, "system": system, "prompt": user,
            })
            text = data.get("response") or ""
        if not text.strip():
            raise LLMError("empty", "ollama: empty completion")
        return ProviderResponse(text=text, input_tokens=data.get("prompt_eval_count"), output_tokens=data.get("eval_count"),
                                model=data.get("model") or model)

    def list_models(self) -> List[str]:
        data = self._request("GET", f"{self.base_url}/api/tags", {})
        return sorted(str(m.get("name")) for m in data.get("models", []) if m.get("name"))
