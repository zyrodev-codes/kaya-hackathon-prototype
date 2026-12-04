"""Provider interface. Every provider talks HTTP through an injectable httpx.Client so tests never touch the network."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

import httpx

from amber.llm.types import LLMError, ProviderResponse, redact


class Provider(ABC):
    name: str = "base"

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None,
                 http: Optional[httpx.Client] = None, timeout: Optional[float] = None):
        self.api_key = api_key
        self.base_url = (base_url or self.default_base_url()).rstrip("/")
        self._http = http
        from amber import config

        self.timeout = timeout if timeout is not None else config.llm_timeout_seconds()

    @staticmethod
    @abstractmethod
    def default_base_url() -> str: ...

    @abstractmethod
    def complete(self, *, model: str, system: str, user: str, max_tokens: int, temperature: float) -> ProviderResponse:
        """One JSON-mode completion. Raises LLMError."""

    @abstractmethod
    def list_models(self) -> List[str]:
        """Model ids this provider/key can use."""

    # ------------------------------------------------------------------ shared HTTP plumbing
    def _client(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=self.timeout)
        return self._http

    def _request(self, method: str, url: str, headers: Dict[str, str], json_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        secrets = [self.api_key or ""]
        try:
            resp = self._client().request(method, url, headers=headers, json=json_body, timeout=self.timeout)
        except httpx.TimeoutException as exc:
            raise LLMError("timeout", f"{self.name}: request timed out", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise LLMError("network", f"{self.name}: network error ({type(exc).__name__})", retryable=True) from exc
        if resp.status_code >= 400:
            snippet = redact(resp.text[:300], secrets)
            if resp.status_code == 429:
                raise LLMError("rate_limit", f"{self.name}: rate limited (429) {snippet}", retryable=True, status=429)
            if resp.status_code >= 500:
                raise LLMError("server", f"{self.name}: server error {resp.status_code} {snippet}", retryable=True, status=resp.status_code)
            raise LLMError("client", f"{self.name}: request rejected {resp.status_code} {snippet}", retryable=False, status=resp.status_code)
        try:
            return resp.json()
        except ValueError as exc:
            raise LLMError("parse", f"{self.name}: response was not JSON", retryable=False) from exc
