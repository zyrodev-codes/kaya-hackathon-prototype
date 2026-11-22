"""Unit tests for local Ollama model integration and structured model metadata routing."""

import io
import json
import os
import unittest
from unittest.mock import MagicMock, patch
import urllib.error

from pydantic import BaseModel, Field

from amber.specialists.base import (
    BaseSpecialist,
    ModelMetadata,
    SpecialistExecutionRecord,
)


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
        return MockAuditOutput(
            vendor_name=input_data.get("vendor_name", "VendorX"),
            overall_compliant=True,
            summary="Deterministic fallback output",
        )


class TestOllamaAndModelRouting(unittest.TestCase):

    def setUp(self):
        self.orig_env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.orig_env)

    def test_01_ollama_default_and_env_configuration(self):
        # Default config
        os.environ.pop("OLLAMA_HOST", None)
        os.environ.pop("OLLAMA_MODEL", None)
        spec = SampleAuditSpecialist(force_offline=True)
        self.assertEqual(spec.ollama_host, "http://localhost:11434")
        self.assertEqual(spec.ollama_model, "llama3.3")

        # Custom config (e.g. qwen2.5 on remote host)
        os.environ["OLLAMA_HOST"] = "http://192.168.1.100:11434/"
        os.environ["OLLAMA_MODEL"] = "qwen2.5"
        spec2 = SampleAuditSpecialist(force_offline=True)
        self.assertEqual(spec2.ollama_host, "http://192.168.1.100:11434")
        self.assertEqual(spec2.ollama_model, "qwen2.5")

    def test_02_model_metadata_dual_access(self):
        meta = ModelMetadata(
            provider="ollama",
            model="llama3.3",
            model_id="llama3.3",
            endpoint="http://localhost:11434",
            run_mode="llm_with_fallback",
        )
        # Test dict access
        self.assertEqual(meta["provider"], "ollama")
        self.assertEqual(meta["model"], "llama3.3")
        # Test attribute access
        self.assertEqual(meta.provider, "ollama")
        self.assertEqual(meta.model, "llama3.3")
        self.assertEqual(meta.endpoint, "http://localhost:11434")
        # Attribute error on unknown
        with self.assertRaises(AttributeError):
            _ = meta.non_existent_key

    @patch("urllib.request.urlopen")
    def test_03_call_ollama_chat_success(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({
            "model": "llama3.3",
            "message": {
                "role": "assistant",
                "content": '{"vendor_name": "Schneider", "overall_compliant": true, "summary": "Compliant"}',
            },
            "done": True,
        }).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        spec = SampleAuditSpecialist(force_offline=False)
        res = spec._call_ollama("Sys prompt", "User prompt", max_tokens=2048)

        self.assertIsNotNone(res)
        self.assertIn("Schneider", res)

        # Verify urllib.request was called with /api/chat and proper JSON body
        args, kwargs = mock_urlopen.call_args
        req = args[0]
        self.assertEqual(req.full_url, "http://localhost:11434/api/chat")
        self.assertEqual(req.method, "POST")
        payload = json.loads(req.data.decode("utf-8"))
        self.assertEqual(payload["model"], "llama3.3")
        self.assertEqual(payload["format"], "json")
        self.assertEqual(payload["options"]["num_predict"], 2048)

    @patch("urllib.request.urlopen")
    def test_04_call_ollama_fallback_to_generate_on_404(self, mock_urlopen):
        # First call to /api/chat raises 404 HTTPError, second to /api/generate succeeds
        http_404 = urllib.error.HTTPError(
            url="http://localhost:11434/api/chat",
            code=404,
            msg="Not Found",
            hdrs={},
            fp=io.BytesIO(b""),
        )
        mock_resp_gen = MagicMock()
        mock_resp_gen.read.return_value = json.dumps({
            "model": "llama3.3",
            "response": '{"vendor_name": "Eaton", "overall_compliant": false, "summary": "Failed"}',
        }).encode("utf-8")

        mock_urlopen.side_effect = [
            http_404,
            MagicMock(__enter__=MagicMock(return_value=mock_resp_gen)),
        ]

        spec = SampleAuditSpecialist(force_offline=False)
        res = spec._call_ollama("Sys prompt", "User prompt", max_tokens=1000)

        self.assertIsNotNone(res)
        self.assertIn("Eaton", res)
        self.assertEqual(mock_urlopen.call_count, 2)

    @patch("urllib.request.urlopen")
    def test_05_structured_call_routes_to_ollama_and_attaches_metadata(self, mock_urlopen):
        # Clear cloud keys, set OLLAMA_MODEL
        os.environ.pop("ANTHROPIC_API_KEY", None)
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ["OLLAMA_MODEL"] = "qwen2.5"

        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({
            "model": "qwen2.5",
            "message": {
                "role": "assistant",
                "content": '{"vendor_name": "Siemens", "overall_compliant": true, "summary": "Passed audit"}',
            },
        }).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        spec = SampleAuditSpecialist(force_offline=False)
        result = spec.run({"vendor_name": "Siemens"})

        self.assertIsInstance(result, MockAuditOutput)
        self.assertEqual(result.vendor_name, "Siemens")
        self.assertTrue(result.overall_compliant)

        # Check metadata attached to returned model
        self.assertTrue(hasattr(result, "model_metadata"))
        meta = result.model_metadata
        self.assertEqual(meta["provider"], "ollama")
        self.assertEqual(meta["model"], "qwen2.5")
        self.assertEqual(meta.provider, "ollama")
        self.assertEqual(meta.model, "qwen2.5")

        # Check execution record attached
        self.assertTrue(hasattr(result, "execution_record"))
        self.assertIsInstance(result.execution_record, SpecialistExecutionRecord)
        self.assertEqual(result.execution_record.run_mode, "llm_with_fallback")
        self.assertEqual(result.execution_record.model_id, "qwen2.5")

        # Check specialist recorded last_execution_record
        self.assertIsNotNone(spec.last_execution_record)
        self.assertEqual(spec.last_execution_record.model_id, "qwen2.5")

    @patch("urllib.request.urlopen")
    def test_06_cloud_keys_priority_over_ollama(self, mock_urlopen):
        # When OpenAI key is present, OpenAI should be called first
        os.environ["OPENAI_API_KEY"] = "sk-mock-key"
        os.environ["OLLAMA_MODEL"] = "llama3.3"

        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({
            "choices": [{"message": {"content": '{"vendor_name": "Schneider", "overall_compliant": true, "summary": "Via OpenAI"}'}}],
        }).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        spec = SampleAuditSpecialist(force_offline=False)
        result = spec.run({"vendor_name": "Schneider"})

        self.assertIsInstance(result, MockAuditOutput)
        self.assertEqual(result.model_metadata.provider, "openai")
        self.assertEqual(result.model_metadata.model, "gpt-4o")

    def test_07_offline_mode_bypasses_all_llm_and_executes_deterministic(self):
        os.environ["OLLAMA_MODEL"] = "llama3.3"
        spec = SampleAuditSpecialist(force_offline=True)
        result = spec.run({"vendor_name": "Titan"})

        self.assertIsInstance(result, MockAuditOutput)
        self.assertEqual(result.summary, "Deterministic fallback output")
        self.assertEqual(spec.last_execution_record.run_mode, "deterministic_expert")


if __name__ == "__main__":
    unittest.main()
