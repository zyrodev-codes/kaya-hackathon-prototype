"""LLM client: real usage recorded, retries, cache, fallback, key hygiene (Execution_Plan 2.7). No network."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date

import httpx
import pytest
from pydantic import BaseModel

from amber.core.db import init_db
from amber.llm import LLMClient, LLMError
from amber.llm.cache import ResponseCache
from amber.llm.pricing import list_cost, price_for
from amber.llm.providers.anthropic import AnthropicProvider
from amber.llm.providers.gemini import GeminiProvider
from amber.llm.providers.ollama import OllamaProvider
from amber.llm.providers.openai_compatible import OpenAICompatibleProvider

SECRET = "AIzaSyFAKE_KEY_FOR_TESTS_0123456789"


class Answer(BaseModel):
    verdict: str
    score: int


def gemini_body(text: str, prompt_tokens: int = 100, total_tokens: int = 160, model: str = "gemini-3.8-flash") -> dict:
    return {
        "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": prompt_tokens, "candidatesTokenCount": 40, "thoughtsTokenCount": 20, "totalTokenCount": total_tokens},
        "modelVersion": model,
    }


def http_with(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture()
def db(tmp_path):
    path = str(tmp_path / "llm.db")
    init_db(path)
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO jobs (job_id, job_prompt, status) VALUES ('JOB-1', 'p', 'PLANNING')")
    conn.commit()
    conn.close()
    return path


@pytest.fixture(autouse=True)
def _live_env(monkeypatch):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")
    monkeypatch.setenv("AMBER_PLANNER_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("AMBER_WORKER_MODEL", "gemini-3.8-flash")
    monkeypatch.delenv("AMBER_LLM_BILLING", raising=False)


def rows(db_path: str):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM llm_calls ORDER BY created_at, rowid")]
    finally:
        conn.close()


def job_totals(db_path: str):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT total_tokens_consumed, total_cost_usd FROM jobs WHERE job_id='JOB-1'").fetchone()
    finally:
        conn.close()


def make_client(db, handler, **kw) -> LLMClient:
    provider = GeminiProvider(api_key=SECRET, http=http_with(handler))
    kw.setdefault("sleep", lambda s: None)
    return LLMClient(provider, db_path=db, **kw)


def test_gemini_call_records_real_tokens_latency_and_costs(db):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["headers"], seen["body"] = str(request.url), request.headers, json.loads(request.content)
        return httpx.Response(200, json=gemini_body('{"verdict": "ok", "score": 3}'))

    client = make_client(db, handler)
    result = client.complete_json("planner", "sys", "user", Answer, job_id="JOB-1", step_id="PLAN")

    assert result.parsed == Answer(verdict="ok", score=3)
    assert (result.input_tokens, result.output_tokens) == (100, 60)  # output = total - prompt (answer + thinking)
    assert result.provider == "gemini" and result.model == "gemini-3.8-flash"
    # key travels in a header, never in the URL
    assert seen["headers"]["x-goog-api-key"] == SECRET and SECRET not in seen["url"]
    assert seen["url"].endswith("/models/gemini-3.8-flash:generateContent")
    assert seen["body"]["generationConfig"]["responseMimeType"] == "application/json"
    # list price from pricing.py; free tier means billed is 0
    expected = list_cost("gemini-3.8-flash", 100, 60)
    assert result.cost_usd_list == expected and expected is not None
    assert result.cost_usd_billed == 0.0
    row = rows(db)[0]
    assert (row["job_id"], row["step_id"], row["role"], row["provider"]) == ("JOB-1", "PLAN", "planner", "gemini")
    assert (row["input_tokens"], row["output_tokens"], row["cache_hit"]) == (100, 60, 0)
    assert row["latency_ms"] >= 0 and len(row["prompt_hash"]) == 64 and row["error"] is None
    assert tuple(job_totals(db)) == (160, 0.0)


def test_paid_billing_charges_list_price_and_unknown_model_has_no_price(db, monkeypatch):
    monkeypatch.setenv("AMBER_LLM_BILLING", "paid")
    client = make_client(db, lambda r: httpx.Response(200, json=gemini_body('{"verdict": "a", "score": 1}')))
    res = client.complete_json("worker", "s", "u", Answer, job_id="JOB-1")
    assert res.cost_usd_billed == res.cost_usd_list > 0
    assert job_totals(db)[1] == pytest.approx(res.cost_usd_billed)

    monkeypatch.setenv("AMBER_WORKER_MODEL", "some-model-we-have-no-price-for")
    res2 = client.complete_json("worker", "s", "u2", Answer)
    assert res2.cost_usd_list is None and res2.cost_usd_billed is None  # unknown, not 0


def test_missing_model_env_is_a_clear_config_error(db, monkeypatch):
    monkeypatch.delenv("AMBER_PLANNER_MODEL")
    client = make_client(db, lambda r: httpx.Response(200, json=gemini_body("{}")))
    with pytest.raises(LLMError) as err:
        client.complete_json("planner", "s", "u")
    assert err.value.kind == "config" and "AMBER_PLANNER_MODEL" in str(err.value)


def test_429_then_success_retries_with_backoff(db):
    calls = {"n": 0}
    sleeps = []

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": {"message": "quota"}})
        return httpx.Response(200, json=gemini_body('{"verdict": "ok", "score": 1}'))

    client = make_client(db, handler, sleep=sleeps.append)
    events = []
    result = client.complete_json("worker", "s", "u", Answer, job_id="JOB-1", on_event=lambda k, m: events.append(k))
    assert calls["n"] == 2 and result.attempts == 2
    assert len(sleeps) == 1 and sleeps[0] >= 1.0
    assert "LLM_RETRY" in events
    logged = rows(db)
    assert [r["error"] is not None for r in logged] == [True, False]  # the failed attempt is recorded too
    assert tuple(job_totals(db))[0] == 160  # only the successful call adds tokens


def test_retries_are_bounded_and_then_the_caller_gets_an_error(db):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(503, text="overloaded")

    client = make_client(db, handler)
    with pytest.raises(LLMError) as err:
        client.complete_json("worker", "s", "u")
    assert err.value.kind == "server"
    assert calls["n"] == 4  # first try + 3 retries


def test_non_retryable_client_error_is_not_retried(db):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(400, json={"error": "bad model"})

    client = make_client(db, handler)
    with pytest.raises(LLMError):
        client.complete_json("worker", "s", "u")
    assert calls["n"] == 1


def test_fallback_provider_is_used_and_reported(db, monkeypatch):
    primary = GeminiProvider(api_key=SECRET, http=http_with(lambda r: httpx.Response(500, text="down")))
    fallback = OllamaProvider(http=http_with(lambda r: httpx.Response(200, json={
        "model": "local-model", "message": {"content": '{"verdict": "fb", "score": 2}'}, "prompt_eval_count": 7, "eval_count": 9})))
    monkeypatch.setenv("OLLAMA_MODEL", "local-model")
    client = LLMClient(primary, fallback=fallback, db_path=db, sleep=lambda s: None)
    events = []
    result = client.complete_json("worker", "s", "u", Answer, job_id="JOB-1", on_event=lambda k, m: events.append((k, m)))
    assert result.fallback_used and result.provider == "ollama" and result.parsed.verdict == "fb"
    assert result.cost_usd_list == 0.0
    assert any(k == "LLM_FALLBACK" for k, _ in events)


def test_invalid_json_gets_one_repair_attempt(db):
    replies = iter(['{"verdict": "no score"}', '{"verdict": "fixed", "score": 5}'])
    seen_prompts = []

    def handler(request):
        seen_prompts.append(json.loads(request.content)["contents"][0]["parts"][0]["text"])
        return httpx.Response(200, json=gemini_body(next(replies)))

    client = make_client(db, handler)
    result = client.complete_json("worker", "s", "u", Answer, job_id="JOB-1")
    assert result.parsed == Answer(verdict="fixed", score=5)
    assert "rejected" in seen_prompts[1] and "score" in seen_prompts[1]
    assert len(rows(db)) == 2

    always_bad = make_client(db, lambda r: httpx.Response(200, json=gemini_body("not json at all")))
    with pytest.raises(LLMError) as err:
        always_bad.complete_json("worker", "s", "different", Answer)
    assert err.value.kind == "parse"


def test_response_cache_read_write_and_off(db, tmp_path):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(200, json=gemini_body('{"verdict": "ok", "score": 1}'))

    cache_dir = str(tmp_path / "cache")
    client = make_client(db, handler, cache=ResponseCache("readwrite", cache_dir))
    first = client.complete_json("worker", "s", "u", Answer, job_id="JOB-1")
    second = client.complete_json("worker", "s", "u", Answer, job_id="JOB-1")
    assert calls["n"] == 1 and not first.cache_hit and second.cache_hit
    assert second.parsed == first.parsed and second.input_tokens == 0 and second.cost_usd_billed == 0.0
    assert [r["cache_hit"] for r in rows(db)] == [0, 1]
    assert tuple(job_totals(db))[0] == 160  # the cache hit consumed no tokens

    # 'read' mode uses entries but never writes new ones; 'off' ignores the cache
    read_only = make_client(db, handler, cache=ResponseCache("read", cache_dir))
    read_only.complete_json("worker", "s", "another prompt", Answer)
    assert calls["n"] == 2 and len(list((tmp_path / "cache").glob("*.json"))) == 1
    off = make_client(db, handler, cache=ResponseCache("off", cache_dir))
    off.complete_json("worker", "s", "u", Answer)
    assert calls["n"] == 3


def test_api_key_never_appears_in_errors_or_logs(db, caplog):
    def handler(request):
        return httpx.Response(400, text=f"API key not valid: {SECRET}")

    client = make_client(db, handler)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(LLMError) as err:
            client.complete_json("worker", "s", "u")
    assert SECRET not in str(err.value) and SECRET not in caplog.text
    assert all(SECRET not in (r["error"] or "") for r in rows(db))


def test_rate_limiter_spaces_calls(db):
    sleeps = []
    now = {"t": 100.0}
    client = make_client(db, lambda r: httpx.Response(200, json=gemini_body('{"verdict": "a", "score": 1}')),
                         rpm=30, sleep=sleeps.append, clock=lambda: now["t"])
    client.complete_json("worker", "s", "one", Answer)
    client.complete_json("worker", "s", "two", Answer)
    assert sleeps and sleeps[0] == pytest.approx(2.0)  # 30 per minute = one call every 2 s


def test_disabled_client_refuses_instead_of_guessing(db, monkeypatch):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "1")
    client = make_client(db, lambda r: httpx.Response(200, json={}))
    assert client.enabled is False
    with pytest.raises(LLMError):
        client.complete_json("worker", "s", "u")
    assert LLMClient(None, db_path=db).enabled is False


# ----------------------------------------------------------------------------- providers
def test_gemini_list_models_filters_and_paginates():
    pages = {
        None: {"models": [{"name": "models/a-model", "supportedGenerationMethods": ["generateContent"]},
                          {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]}], "nextPageToken": "T2"},
        "T2": {"models": [{"name": "models/b-model", "supportedGenerationMethods": ["generateContent"]}]},
    }

    def handler(request):
        assert request.headers["x-goog-api-key"] == SECRET
        return httpx.Response(200, json=pages[request.url.params.get("pageToken")])

    assert GeminiProvider(api_key=SECRET, http=http_with(handler)).list_models() == ["a-model", "b-model"]


def test_openai_compatible_request_shape_and_usage():
    seen = {}

    def handler(request):
        seen["url"], seen["auth"], seen["body"] = str(request.url), request.headers["authorization"], json.loads(request.content)
        return httpx.Response(200, json={"model": "m1", "choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 11, "completion_tokens": 5}})

    p = OpenAICompatibleProvider(api_key="sk-testtesttesttesttest", base_url="https://example.invalid/v1/", http=http_with(handler))
    r = p.complete(model="m1", system="s", user="u", max_tokens=50, temperature=0.0)
    assert (r.input_tokens, r.output_tokens) == (11, 5)
    assert seen["url"] == "https://example.invalid/v1/chat/completions" and seen["auth"].startswith("Bearer ")
    assert seen["body"]["response_format"] == {"type": "json_object"}


def test_anthropic_request_shape_and_usage():
    seen = {}

    def handler(request):
        seen["headers"], seen["body"] = request.headers, json.loads(request.content)
        return httpx.Response(200, json={"model": "m2", "content": [{"type": "text", "text": "{}"}], "usage": {"input_tokens": 3, "output_tokens": 4}})

    r = AnthropicProvider(api_key="sk-ant-testtesttesttest", http=http_with(handler)).complete(model="m2", system="s", user="u", max_tokens=10, temperature=0.0)
    assert (r.input_tokens, r.output_tokens) == (3, 4)
    assert seen["headers"]["x-api-key"] and seen["headers"]["anthropic-version"] and seen["body"]["system"] == "s"


def test_ollama_falls_back_to_generate_on_404():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/api/chat":
            return httpx.Response(404, text="not found")
        return httpx.Response(200, json={"model": "q", "response": "{}", "prompt_eval_count": 2, "eval_count": 3})

    r = OllamaProvider(http=http_with(handler)).complete(model="q", system="s", user="u", max_tokens=10, temperature=0.0)
    assert paths == ["/api/chat", "/api/generate"] and (r.input_tokens, r.output_tokens) == (2, 3)


# ----------------------------------------------------------------------------- pricing
def test_pricing_windows_and_unknown_models():
    assert price_for("gemini-3.8-flash", date(2026, 12, 3)).usd_per_1m_in == 0.75
    assert price_for("gemini-3.8-flash", date(2027, 1, 2)).usd_per_1m_in == 1.50  # dated price change on the source page
    assert price_for("gemini-3.8-flash", date(2026, 12, 3)).source_url.startswith("https://")
    assert list_cost("not-a-real-model", 1000, 1000) is None
    assert list_cost("gemini-3.5-flash-lite", 1_000_000, 1_000_000, date(2026, 12, 3)) == pytest.approx(2.80)


# ------------------------------------------------------------------ same-provider model fallback chain and timeout
def _model_in(request: httpx.Request) -> str:
    return str(request.url).split("/models/")[1].split(":")[0]


def test_an_overloaded_model_fails_over_to_the_next_model_quickly(db, monkeypatch):
    monkeypatch.setenv("AMBER_WORKER_MODEL", "big-model")
    monkeypatch.setenv("AMBER_LLM_FALLBACK_MODELS", "small-model")
    seen = []

    def handler(request):
        seen.append(_model_in(request))
        if _model_in(request) == "big-model":
            return httpx.Response(503, text="high demand")
        return httpx.Response(200, json=gemini_body('{"verdict": "from-small", "score": 1}', model="small-model"))

    events = []
    result = make_client(db, handler).complete_json("worker", "s", "u", Answer, on_event=lambda k, m: events.append(k))
    assert result.parsed.verdict == "from-small" and result.model == "small-model"
    assert seen == ["big-model", "big-model", "small-model"]          # one retry on the busy model, then the next model
    assert "LLM_MODEL_FALLBACK" in events


def test_a_model_that_is_gone_404_also_fails_over(db, monkeypatch):
    monkeypatch.setenv("AMBER_WORKER_MODEL", "old-model")
    monkeypatch.setenv("AMBER_LLM_FALLBACK_MODELS", "new-model")

    def handler(request):
        if _model_in(request) == "old-model":
            return httpx.Response(404, json={"error": {"message": "no longer available"}})
        return httpx.Response(200, json=gemini_body('{"verdict": "ok", "score": 1}'))

    assert make_client(db, handler).complete_json("worker", "s", "u", Answer).parsed.verdict == "ok"


def test_a_bad_key_does_not_fail_over(db, monkeypatch):
    monkeypatch.setenv("AMBER_WORKER_MODEL", "big-model")
    monkeypatch.setenv("AMBER_LLM_FALLBACK_MODELS", "small-model")
    seen = []

    def handler(request):
        seen.append(_model_in(request))
        return httpx.Response(403, json={"error": "API key not valid"})

    with pytest.raises(LLMError):
        make_client(db, handler).complete_json("worker", "s", "u", Answer)
    assert seen == ["big-model"]


def test_all_models_down_raises_and_a_cached_answer_still_works(db, monkeypatch, tmp_path):
    monkeypatch.setenv("AMBER_WORKER_MODEL", "big-model")
    monkeypatch.setenv("AMBER_LLM_FALLBACK_MODELS", "small-model")
    cache = ResponseCache("readwrite", directory=str(tmp_path / "cache"))
    ok = make_client(db, lambda r: httpx.Response(200, json=gemini_body('{"verdict": "cached", "score": 1}')), cache=cache)
    assert ok.complete_json("worker", "s", "u", Answer).parsed.verdict == "cached"

    down = make_client(db, lambda r: httpx.Response(503, text="down"), cache=cache)
    assert down.complete_json("worker", "s", "u", Answer).cache_hit is True        # served although every model is down
    with pytest.raises(LLMError):
        down.complete_json("worker", "s", "a different prompt", Answer)


def test_request_timeout_is_configurable_and_short_by_default(monkeypatch):
    monkeypatch.delenv("AMBER_LLM_TIMEOUT_S", raising=False)
    assert GeminiProvider(api_key=SECRET).timeout == 45.0
    monkeypatch.setenv("AMBER_LLM_TIMEOUT_S", "20")
    assert GeminiProvider(api_key=SECRET).timeout == 20.0
    monkeypatch.setenv("AMBER_LLM_TIMEOUT_S", "nonsense")
    assert GeminiProvider(api_key=SECRET).timeout == 45.0
