"""LLM client: one entry point for every model call (Execution_Plan 2.7, section 5.8).

    result = client.complete_json(role="planner", system=..., user=..., schema=SomePydanticModel, job_id=..., step_id=...)

Guarantees
- model ids come only from the environment (AMBER_PLANNER_MODEL / AMBER_WORKER_MODEL), never from code;
- every provider call writes an `llm_calls` row (tokens, latency, list cost, billed cost, prompt hash, cache hit, error)
  and adds the real tokens and billed cost to the job totals;
- 429 / 5xx / timeouts are retried with exponential backoff and jitter (max 3 retries), then an optional fallback
  provider is tried and the fallback is reported through `on_event`; after that the caller gets an LLMError and is
  expected to fall back to its deterministic path;
- API keys are never logged or placed in URLs.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Type, Union

import httpx
from pydantic import BaseModel, ValidationError

from amber import config
from amber.llm.cache import ResponseCache, prompt_hash
from amber.llm.pricing import list_cost
from amber.llm.providers import build_provider
from amber.llm.providers.base import Provider
from amber.llm.types import LLMError, LLMResult, ProviderResponse, redact

logger = logging.getLogger("amber.llm")

MAX_RETRIES = 3
Schema = Union[Type[BaseModel], Dict[str, Any], None]


class RateLimiter:
    """Client-side requests-per-minute limiter (keeps a free tier from returning 429)."""

    def __init__(self, rpm: Optional[float], clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.interval = 60.0 / rpm if rpm and rpm > 0 else 0.0
        self._clock, self._sleep = clock, sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        if not self.interval:
            return
        with self._lock:
            now = self._clock()
            delay = self._next - now
            self._next = max(now, self._next) + self.interval
        if delay > 0:
            self._sleep(delay)


def _schema_text(schema: Schema) -> str:
    if schema is None:
        return ""
    if isinstance(schema, dict):
        return json.dumps(schema, sort_keys=True)
    return json.dumps(schema.model_json_schema(), sort_keys=True)


def _strip_fences(text: str) -> str:
    clean = text.strip()
    if clean.startswith("```"):
        clean = re.sub(r"^```(?:json)?\s*", "", clean)
        clean = re.sub(r"\s*```$", "", clean)
    return clean


class LLMClient:
    def __init__(
        self,
        provider: Optional[Provider] = None,
        *,
        db_path: Optional[str] = None,
        cache: Optional[ResponseCache] = None,
        rpm: Optional[float] = None,
        fallback: Optional[Provider] = None,
        billing: Optional[str] = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.provider = provider
        self.fallback = fallback
        self.db_path = db_path
        self.cache = cache or ResponseCache(config.cache_mode())
        self.limiter = RateLimiter(rpm, clock=clock, sleep=sleep)
        # "free": billed cost is 0 (a free tier); "paid": billed equals list cost.
        self.billing = (billing or os.getenv("AMBER_LLM_BILLING") or ("free" if provider and provider.name in ("gemini", "ollama") else "paid")).lower()
        self._sleep = sleep

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_env(cls, db_path: Optional[str] = None, http: Optional[httpx.Client] = None) -> "LLMClient":
        name = config.llm_provider()
        provider = build_provider(name, http=http) if name != "none" else None
        rpm_raw = os.getenv("AMBER_LLM_RPM", "").strip()
        fallback = None
        fb_name = os.getenv("AMBER_LLM_FALLBACK_PROVIDER", "").strip().lower()
        if provider and fb_name and fb_name != name:
            try:
                fallback = build_provider(fb_name, http=http)
            except LLMError:
                fallback = None
        return cls(provider, db_path=db_path, rpm=float(rpm_raw) if rpm_raw else None, fallback=fallback)

    @property
    def enabled(self) -> bool:
        return self.provider is not None and not config.is_offline()

    # ------------------------------------------------------------------ model resolution
    def model_for(self, role: str, provider: Optional[Provider] = None) -> str:
        provider = provider or self.provider
        model = config.planner_model() if role == "planner" else config.worker_model()
        if not model and provider is not None and provider.name == "ollama":
            model = os.getenv("OLLAMA_MODEL", "").strip() or None
        if not model:
            var = "AMBER_PLANNER_MODEL" if role == "planner" else "AMBER_WORKER_MODEL"
            raise LLMError("config", f"{var} is not set. Run `python -m amber.llm.list_models` and put a model id in .env")
        return model

    # ------------------------------------------------------------------ main entry point
    def complete_json(
        self,
        role: str,
        system: str,
        user: str,
        schema: Schema = None,
        *,
        job_id: Optional[str] = None,
        step_id: Optional[str] = None,
        max_tokens: int = 4096,
        temperature: float = 0.0,
        model: Optional[str] = None,
        on_event: Optional[Callable[[str, str], None]] = None,
    ) -> LLMResult:
        if not self.enabled:
            raise LLMError("config", "no LLM provider is configured (deterministic mode)")
        user_notify = on_event or (lambda kind, message: None)

        def notify(kind: str, message: str) -> None:
            if kind in ("LLM_FALLBACK", "LLM_MODEL_FALLBACK"):
                self._audit_fallback(job_id, step_id, kind, message)    # a switch to another model or provider is part of the job's record
            user_notify(kind, message)

        schema_text = _schema_text(schema)
        full_user = user
        if schema_text:
            full_user += (
                "\n\nReturn ONLY one JSON object (no markdown fences, no commentary) that validates against this JSON Schema:\n"
                + schema_text
            )

        provider = self.provider
        chain = self._model_chain(role, provider, model)
        used_model = chain[0]

        # A cached answer from any model in the chain is as good as a new call (and works when every model is down).
        for candidate in chain:
            ckey = prompt_hash(provider.name, candidate, system, full_user, schema_text, temperature)
            cached = self.cache.get(ckey)
            if cached is None:
                continue
            result = self._result_from_cache(cached, role, provider.name, candidate, ckey)
            parsed = self._parse(result.raw_text, schema)
            if parsed is not None:
                result.parsed = parsed
                self._record(job_id, step_id, result, error=None)
                notify("LLM_CACHE_HIT", f"{role}: served from response cache")
                return result

        result = None
        last_error: Optional[LLMError] = None
        for i, candidate in enumerate(chain):
            key = prompt_hash(provider.name, candidate, system, full_user, schema_text, temperature)
            # With another model to fall back to, a model that is down gets one retry, not three: fail over fast.
            retries = MAX_RETRIES if i == len(chain) - 1 else 1
            try:
                result = self._call_with_retries(provider, role, candidate, system, full_user, max_tokens, temperature, key, job_id, step_id, notify,
                                                 max_retries=retries)
                break
            except LLMError as exc:
                if not self._can_fail_over(exc):
                    raise
                last_error = exc
                if i + 1 < len(chain):
                    notify("LLM_MODEL_FALLBACK", f"{candidate} failed ({exc.kind}); trying {chain[i + 1]}")
        if result is None:
            if self.fallback is None:
                raise last_error  # type: ignore[misc]
            notify("LLM_FALLBACK", f"{provider.name} failed ({last_error.kind if last_error else 'error'}); trying fallback provider {self.fallback.name}")
            fb_model = self.model_for(role, self.fallback)
            key = prompt_hash(self.fallback.name, fb_model, system, full_user, schema_text, temperature)
            result = self._call_with_retries(self.fallback, role, fb_model, system, full_user, max_tokens, temperature, key, job_id, step_id, notify)
            result.fallback_used = True

        parsed, error = self._parse_or_error(result.raw_text, schema)
        if parsed is None:
            # one repair attempt: show the model what was wrong
            notify("LLM_REPAIR", f"{role}: output did not validate ({error}); asking once for a corrected answer")
            repair_user = (
                full_user
                + "\n\nYour previous answer was rejected:\n"
                + error
                + "\nReturn a corrected JSON object only."
            )
            active = self.fallback if result.fallback_used else provider
            result = self._call_with_retries(active, role, result.model, system, repair_user, max_tokens, temperature,
                                             prompt_hash(active.name, result.model, system, repair_user, schema_text, temperature),
                                             job_id, step_id, notify)
            parsed, error = self._parse_or_error(result.raw_text, schema)
            if parsed is None:
                raise LLMError("parse", f"model output did not validate after one repair attempt: {error}")
        result.parsed = parsed
        self.cache.put(result.prompt_hash, {"raw_text": result.raw_text, "provider": result.provider, "model": result.model,
                                            "input_tokens": result.input_tokens, "output_tokens": result.output_tokens})
        return result

    # ------------------------------------------------------------------ internals
    def _model_chain(self, role: str, provider: Provider, model: Optional[str]) -> List[str]:
        """The model to use first, then AMBER_LLM_FALLBACK_MODELS (same provider), without repeats."""
        chain = [model or self.model_for(role, provider)]
        for m in config.fallback_models():
            if m not in chain:
                chain.append(m)
        return chain

    @staticmethod
    def _can_fail_over(exc: LLMError) -> bool:
        """Another model can help when this one is overloaded, slow, gone (404) or answered nothing; not for bad keys or bad requests."""
        return exc.retryable or exc.status == 404 or exc.kind == "empty"

    def _call_with_retries(self, provider: Provider, role: str, model: str, system: str, user: str, max_tokens: int,
                           temperature: float, key: str, job_id: Optional[str], step_id: Optional[str],
                           notify: Callable[[str, str], None], max_retries: int = MAX_RETRIES) -> LLMResult:
        attempt = 0
        while True:
            attempt += 1
            self.limiter.wait()
            started = time.perf_counter()
            try:
                resp = provider.complete(model=model, system=system, user=user, max_tokens=max_tokens, temperature=temperature)
            except LLMError as exc:
                latency = int((time.perf_counter() - started) * 1000)
                self._record_error(job_id, step_id, role, provider.name, model, key, latency, exc, provider.api_key)
                if exc.retryable and attempt <= max_retries:
                    delay = min(30.0, (2 ** (attempt - 1)) + random.uniform(0, 0.5))
                    notify("LLM_RETRY", f"{provider.name}: {exc.kind}; retry {attempt}/{max_retries} in {delay:.1f}s")
                    self._sleep(delay)
                    continue
                raise
            latency = int((time.perf_counter() - started) * 1000)
            result = self._result_from_response(resp, role, provider.name, model, key, latency, attempt)
            self._record(job_id, step_id, result, error=None)
            return result

    def _result_from_response(self, resp: ProviderResponse, role: str, provider_name: str, model: str, key: str,
                              latency_ms: int, attempts: int) -> LLMResult:
        tin, tout = resp.input_tokens, resp.output_tokens
        list_cost_usd = list_cost(model, tin, tout) if tin is not None and tout is not None else None
        if provider_name == "ollama":
            list_cost_usd = 0.0
        if self.billing == "free":
            billed: Optional[float] = 0.0
        else:
            billed = list_cost_usd
        return LLMResult(raw_text=resp.text, provider=provider_name, model=model, role=role,
                         input_tokens=tin or 0, output_tokens=tout or 0, latency_ms=latency_ms,
                         cost_usd_list=list_cost_usd, cost_usd_billed=billed, cache_hit=False, prompt_hash=key, attempts=attempts)

    def _result_from_cache(self, entry: Dict[str, Any], role: str, provider_name: str, model: str, key: str) -> LLMResult:
        return LLMResult(raw_text=entry.get("raw_text", ""), provider=provider_name, model=model, role=role,
                         input_tokens=0, output_tokens=0, latency_ms=0, cost_usd_list=0.0, cost_usd_billed=0.0,
                         cache_hit=True, prompt_hash=key)

    def _parse(self, raw: str, schema: Schema) -> Any:
        parsed, _ = self._parse_or_error(raw, schema)
        return parsed

    @staticmethod
    def _parse_or_error(raw: str, schema: Schema):
        try:
            data = json.loads(_strip_fences(raw))
        except json.JSONDecodeError as exc:
            return None, f"not valid JSON ({exc})"
        if schema is None or isinstance(schema, dict):
            return data, ""
        try:
            return schema.model_validate(data), ""
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:8])
            return None, f"schema validation failed: {problems}"

    # ------------------------------------------------------------------ persistence of every call
    def _audit_fallback(self, job_id: Optional[str], step_id: Optional[str], kind: str, message: str) -> None:
        """Write an LLM_FALLBACK row to the job's audit log (only when the call belongs to a job). Never raises."""
        if not job_id:
            return
        try:
            from amber.core.db import get_db_connection

            conn = get_db_connection(self.db_path)
            try:
                with conn:
                    job = conn.execute("SELECT virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                    if job is None:
                        return
                    conn.execute(
                        "INSERT INTO action_audit_log (job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at) "
                        "VALUES (?, 'LLM_FALLBACK', 1, 'SYSTEM', 'LLM_CLIENT', ?, ?, STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW'))",
                        (job_id, json.dumps({"step_id": step_id, "kind": kind, "message": redact(message, [])}), job["virtual_clock_date"]),
                    )
            finally:
                conn.close()
        except Exception as exc:
            logger.error("could not write LLM_FALLBACK audit row: %s", exc)

    def _record(self, job_id: Optional[str], step_id: Optional[str], result: LLMResult, error: Optional[str]) -> None:
        self._insert(job_id, step_id, result.role, result.provider, result.model, result.input_tokens, result.output_tokens,
                     result.latency_ms, result.cost_usd_list, result.cost_usd_billed, result.prompt_hash, result.cache_hit, error)

    def _record_error(self, job_id, step_id, role, provider, model, key, latency, exc: LLMError, api_key: Optional[str]) -> None:
        self._insert(job_id, step_id, role, provider, model, None, None, latency, None, None, key, False,
                     redact(f"{exc.kind}: {exc}", [api_key or ""]))

    def _insert(self, job_id, step_id, role, provider, model, tin, tout, latency, cost_list, cost_billed, key, cache_hit, error) -> None:
        try:
            from amber.core.db import get_db_connection  # lazy: amber.core imports the specialists, which import this package

            conn = get_db_connection(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO llm_calls (call_id, job_id, step_id, role, provider, model, input_tokens, output_tokens, latency_ms, "
                    "cost_usd_list, cost_usd_billed, prompt_hash, cache_hit, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"LLM-{uuid.uuid4().hex[:12]}", job_id, step_id, role, provider, model, tin, tout, latency,
                     cost_list, cost_billed, key, 1 if cache_hit else 0, error),
                )
                if job_id and error is None:
                    conn.execute(
                        "UPDATE jobs SET total_tokens_consumed = total_tokens_consumed + ?, total_cost_usd = total_cost_usd + ?, "
                        "updated_at = STRFTIME('%Y-%m-%dT%H:%M:%fZ', 'NOW') WHERE job_id = ?",
                        ((tin or 0) + (tout or 0), cost_billed or 0.0, job_id),
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:  # recording must never break the job, but it must not be silent either
            logger.error("could not record llm call: %s", redact(str(exc)))


_client: Optional[LLMClient] = None


def get_llm_client(db_path: Optional[str] = None) -> LLMClient:
    """Process-wide client built from the environment."""
    global _client
    if _client is None:
        _client = LLMClient.from_env(db_path=db_path)
    return _client


def reset_llm_client() -> None:
    global _client
    _client = None
