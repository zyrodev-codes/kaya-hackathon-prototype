"""Google Gemini (REST generateContent). The key goes in the x-goog-api-key header, never in the URL."""

from __future__ import annotations

from typing import List

from amber.llm.providers.base import Provider
from amber.llm.types import LLMError, ProviderResponse


class GeminiProvider(Provider):
    name = "gemini"

    @staticmethod
    def default_base_url() -> str:
        return "https://generativelanguage.googleapis.com/v1beta"

    def _headers(self) -> dict:
        if not self.api_key:
            raise LLMError("config", "gemini: GEMINI_API_KEY is not set")
        return {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}

    def complete(self, *, model: str, system: str, user: str, max_tokens: int, temperature: float) -> ProviderResponse:
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
                "responseMimeType": "application/json",
            },
        }
        data = self._request("POST", f"{self.base_url}/models/{model}:generateContent", self._headers(), payload)
        candidates = data.get("candidates") or []
        if not candidates:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "no candidates returned")
            raise LLMError("empty", f"gemini: empty response ({reason})")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        if not text.strip():
            raise LLMError("empty", f"gemini: empty text (finishReason={candidates[0].get('finishReason')})")
        usage = data.get("usageMetadata") or {}
        tin = usage.get("promptTokenCount")
        total = usage.get("totalTokenCount")
        if tin is not None and total is not None:
            tout = max(0, int(total) - int(tin))  # candidates + thinking tokens
        else:
            tout = usage.get("candidatesTokenCount")
        return ProviderResponse(text=text, input_tokens=tin, output_tokens=tout, model=data.get("modelVersion") or model)

    def list_models(self) -> List[str]:
        names: List[str] = []
        url = f"{self.base_url}/models?pageSize=100"
        token = None
        for _ in range(10):
            data = self._request("GET", url + (f"&pageToken={token}" if token else ""), self._headers())
            for m in data.get("models", []):
                if "generateContent" in (m.get("supportedGenerationMethods") or []):
                    names.append(str(m.get("name", "")).removeprefix("models/"))
            token = data.get("nextPageToken")
            if not token:
                break
        return sorted(set(n for n in names if n))
