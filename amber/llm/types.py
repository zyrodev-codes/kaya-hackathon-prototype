"""Shared types for the LLM layer (Execution_Plan 2.7)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from pydantic import BaseModel, Field


class LLMError(Exception):
    """An LLM call failed. `kind` is one of: config, timeout, network, rate_limit, server, client, empty, parse."""

    def __init__(self, kind: str, message: str, *, retryable: bool = False, status: Optional[int] = None):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.status = status


@dataclass
class ProviderResponse:
    """What a provider returns for one call. Token counts are None when the provider did not report them."""

    text: str
    input_tokens: Optional[int]
    output_tokens: Optional[int]
    model: str


class LLMResult(BaseModel):
    """Outcome of `LLMClient.complete_json` (section 5.8)."""

    parsed: Any = None
    raw_text: str = ""
    provider: str
    model: str
    role: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    cost_usd_list: Optional[float] = Field(default=None, description="What this call costs at public list price (None if the model is not in pricing.py).")
    cost_usd_billed: Optional[float] = Field(default=None, description="What we were actually charged (0 on a free tier).")
    cache_hit: bool = False
    prompt_hash: str = ""
    attempts: int = 1
    fallback_used: bool = False


_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?i)(api[-_ ]?key|authorization|bearer)\s*[:=]?\s*[A-Za-z0-9_\-\.]{12,}"),
]


def redact(text: str, secrets: Optional[list] = None) -> str:
    """Remove known secrets and anything that looks like an API key from text destined for logs or errors."""
    out = text
    for secret in secrets or []:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "***")
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub("***", out)
    return out
