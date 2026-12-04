"""Specialist LLM routing through the shared LLM client, using a local Ollama model (HTTP mocked)."""

from __future__ import annotations

import json
import sqlite3

import httpx
import pytest
from pydantic import BaseModel, Field

from amber.core.db import init_db
from amber.llm import LLMClient
from amber.llm.providers.ollama import OllamaProvider
from amber.specialists.base import BaseSpecialist, ModelMetadata, SpecialistExecutionRecord


class MockAuditOutput(BaseModel):
    vendor_name: str
    overall_compliant: bool
    summary: str = Field(default="Audit complete")


class SampleAuditSpecialist(BaseSpecialist):
    name: str = "sample_audit"
    description: str = "Sample specialist for testing model routing"
    output_schema = MockAuditOutput

    def get_system_prompt(self) -> str:
        return "You are an audit specialist. Return JSON adhering to schema."

    def deterministic_execute(self, input_data: dict) -> MockAuditOutput:
        return MockAuditOutput(vendor_name=input_data.get("vendor_name", "VendorX"), overall_compliant=True,
                               summary="Deterministic fallback output")


@pytest.fixture()
def live(monkeypatch, tmp_path):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")
    monkeypatch.setenv("OLLAMA_MODEL", "qwen-test")
    db = str(tmp_path / "r.db")
    init_db(db)
    return db


def ollama_client(db, handler) -> LLMClient:
    return LLMClient(OllamaProvider(http=httpx.Client(transport=httpx.MockTransport(handler))), db_path=db, sleep=lambda s: None)


def test_model_metadata_dual_access():
    meta = ModelMetadata(provider="ollama", model="m", model_id="m", endpoint="http://localhost:11434", run_mode="llm_with_fallback")
    assert meta["provider"] == meta.provider == "ollama"
    with pytest.raises(AttributeError):
        _ = meta.non_existent_key


def test_structured_call_routes_through_client_and_attaches_real_usage(live):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        assert json.loads(request.content)["model"] == "qwen-test"
        return httpx.Response(200, json={"model": "qwen-test", "prompt_eval_count": 21, "eval_count": 8,
                                         "message": {"content": '{"vendor_name": "Acme", "overall_compliant": true, "summary": "Passed"}'}})

    spec = SampleAuditSpecialist(force_offline=False, llm_client=ollama_client(live, handler))
    result = spec.run({"vendor_name": "Acme"})

    assert isinstance(result, MockAuditOutput) and result.summary == "Passed"
    assert result.model_metadata.provider == "ollama" and result.model_metadata.model == "qwen-test"
    record = result.execution_record
    assert isinstance(record, SpecialistExecutionRecord) and record.run_mode == "llm_with_fallback"
    assert (record.input_tokens, record.output_tokens, record.estimated_cost_usd) == (21, 8, 0.0)
    conn = sqlite3.connect(live)
    assert conn.execute("SELECT provider, input_tokens, output_tokens FROM llm_calls").fetchall() == [("ollama", 21, 8)]


def test_llm_failure_falls_back_to_deterministic_logic(live):
    spec = SampleAuditSpecialist(force_offline=False, llm_client=ollama_client(live, lambda r: httpx.Response(500, text="boom")))
    result = spec.run({"vendor_name": "Titan"})
    assert result.summary == "Deterministic fallback output"
    assert spec.last_execution_record.run_mode == "deterministic_expert"
    assert any("LLM unavailable" in line for line in spec.last_execution_record.thought_trace)


def test_specialist_with_llm_disabled_never_calls_the_model(live):
    class Grounded(SampleAuditSpecialist):
        llm_enabled = False

    def handler(request):
        raise AssertionError("the model must not be called")

    result = Grounded(force_offline=False, llm_client=ollama_client(live, handler)).run({"vendor_name": "Titan"})
    assert result.summary == "Deterministic fallback output"


def test_offline_mode_bypasses_all_llm(live, monkeypatch):
    monkeypatch.setenv("AMBER_OFFLINE_MODE", "1")

    def handler(request):
        raise AssertionError("offline mode must not call the model")

    spec = SampleAuditSpecialist(force_offline=False, llm_client=ollama_client(live, handler))
    assert spec.run({"vendor_name": "Titan"}).summary == "Deterministic fallback output"
    assert spec.last_execution_record.run_mode == "deterministic_expert"
