"""Base Specialist class and shared data contracts for Amber Computer.

Provides:
- CitationSpan data model with cryptographic SHA-256 verification.
- Composite Confidence Score calculation engine: C = 0.40*G + 0.30*S + 0.20*V - 0.10*P.
- BaseSpecialist class with prompt formatting, structured validation, LLM routing with fallback to deterministic expert logic.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Type, TypeVar
import urllib.request
import urllib.error

from pydantic import BaseModel, Field, ValidationError

logger = logging.getLogger("amber.specialists.base")

T = TypeVar("T", bound=BaseModel)


class CitationSpan(BaseModel):
    """Cryptographically grounded source citation from project documentation."""

    document_id: str = Field(description="Unique document identifier, e.g. 'DOC-CSI-262419-REV2'")
    document_title: str = Field(description="Human-readable title of document, e.g. 'Section 26 24 19 Low-Voltage Switchgear.pdf'")
    page_number: int = Field(default=1, description="1-based page number where snippet occurs")
    section_code: Optional[str] = Field(default=None, description="CSI article or section code, e.g. 'Part 2.2.C'")
    table_row_col: Optional[str] = Field(default=None, description="Table cell or paragraph reference, e.g. 'Paragraph 2' or 'Row 4, Col 2'")
    verbatim_snippet: str = Field(description="Exact verbatim excerpt from source document")
    snippet_hash: str = Field(description="SHA-256 hash of normalized verbatim snippet")

    @classmethod
    def create(
        cls,
        document_id: str,
        document_title: str,
        page_number: int,
        verbatim_snippet: str,
        section_code: Optional[str] = None,
        table_row_col: Optional[str] = None,
    ) -> CitationSpan:
        """Create a citation span with an automatically computed SHA-256 snippet hash."""
        normalized = re.sub(r"\s+", " ", verbatim_snippet.strip())
        h = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return cls(
            document_id=document_id,
            document_title=document_title,
            page_number=page_number,
            section_code=section_code,
            table_row_col=table_row_col,
            verbatim_snippet=verbatim_snippet,
            snippet_hash=h,
        )

    def verify_against_text(self, document_text: str) -> bool:
        """Verify that the verbatim snippet exists in document text and hash matches."""
        normalized_snippet = re.sub(r"\s+", " ", self.verbatim_snippet.strip())
        normalized_doc = re.sub(r"\s+", " ", document_text)
        current_hash = hashlib.sha256(normalized_snippet.encode("utf-8")).hexdigest()
        return (normalized_snippet in normalized_doc) and (current_hash == self.snippet_hash)


class ConfidenceBreakdown(BaseModel):
    """Calibrated four-factor composite confidence metric for Amber Computer."""

    grounding_ratio: float = Field(ge=0.0, le=1.0, description="Weight 0.40: Ratio of verified cited claims")
    specialist_consensus: float = Field(ge=0.0, le=1.0, description="Weight 0.30: Consensus among specialists")
    parameter_verification_ratio: float = Field(ge=0.0, le=1.0, description="Weight 0.20: Explicitly matched required parameters")
    ambiguity_penalty: float = Field(ge=0.0, le=1.0, description="Weight 0.10: Penalty for vendor ambiguity or scope gaps")
    composite_score: float = Field(ge=0.0, le=1.0, description="Final score: 0.4G + 0.3S + 0.2V - 0.1P (clamped [0, 1])")
    action_advisory: str = Field(description="Operational guideline based on confidence boundaries")

    @classmethod
    def calculate(
        cls,
        grounding_ratio: float = 1.0,
        specialist_consensus: float = 1.0,
        parameter_verification_ratio: float = 1.0,
        ambiguity_penalty: float = 0.0,
    ) -> ConfidenceBreakdown:
        g = max(0.0, min(1.0, float(grounding_ratio)))
        s = max(0.0, min(1.0, float(specialist_consensus)))
        v = max(0.0, min(1.0, float(parameter_verification_ratio)))
        p = max(0.0, min(1.0, float(ambiguity_penalty)))

        raw = (0.40 * g) + (0.30 * s) + (0.20 * v) - (0.10 * p)
        score = round(max(0.0, min(1.0, raw)), 3)

        if score >= 0.90:
            advisory = "AUTONOMOUS_EXECUTION_ALLOWED"
        elif score >= 0.75:
            advisory = "ADVISORY_WARNING_FLAGGED"
        else:
            advisory = "MANDATORY_HUMAN_ESCALATION"

        return cls(
            grounding_ratio=round(g, 3),
            specialist_consensus=round(s, 3),
            parameter_verification_ratio=round(v, 3),
            ambiguity_penalty=round(p, 3),
            composite_score=score,
            action_advisory=advisory,
        )


class ModelMetadata(dict):
    """Execution metadata recorded when live LLM completions succeed."""

    def __getattr__(self, item: str) -> Any:
        try:
            return self[item]
        except KeyError:
            raise AttributeError(f"'ModelMetadata' object has no attribute '{item}'")

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value


class SpecialistExecutionRecord(BaseModel):
    """Metadata recorded on every specialist run for transparent thought streams and audit."""

    specialist_name: str
    run_mode: str = Field(description="'deterministic_expert' or 'llm_with_fallback'")
    model_id: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    citations: List[CitationSpan] = Field(default_factory=list)
    confidence: ConfidenceBreakdown
    thought_trace: List[str] = Field(default_factory=list)


class BaseSpecialist(ABC):
    """Abstract base class for all Amber Computer vertical specialists.

    Guarantees:
    1. Schema enforcement via Pydantic v2.
    2. Zero-failure offline operation via deterministic domain expert logic.
    3. Seamless live LLM provider calling (OpenAI, Anthropic, Gemini) with bounded tokens and auto-fallback.
    4. Span-level source attribution generation and confidence computation.
    """

    name: str = "base_specialist"
    description: str = "Base vertical specialist"
    output_schema: Type[BaseModel]

    def __init__(self, force_offline: bool = False):
        self.force_offline = force_offline or (os.getenv("AMBER_OFFLINE_MODE", "0") in ("1", "true", "True"))
        self.anthropic_key = os.getenv("ANTHROPIC_API_KEY")
        self.openai_key = os.getenv("OPENAI_API_KEY")
        self.gemini_key = os.getenv("GEMINI_API_KEY")
        self.ollama_host = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        self.ollama_model = os.getenv("OLLAMA_MODEL", "llama3.3")
        self.last_execution_record: Optional[SpecialistExecutionRecord] = None
        self.last_model_metadata: Optional[ModelMetadata] = None

    @abstractmethod
    def get_system_prompt(self) -> str:
        """Return the authoritative domain system prompt for this specialist."""
        pass

    @abstractmethod
    def deterministic_execute(self, input_data: Dict[str, Any]) -> BaseModel:
        """Deterministic domain expert calculation without LLM dependency.

        Executes 100% deterministic rules, mathematical formulas, and exact parsing.
        """
        pass

    def format_user_prompt(self, input_data: Dict[str, Any]) -> str:
        """Format input data into an isolated prompt enclosure with prompt injection defenses."""
        json_str = json.dumps(input_data, indent=2, default=str)
        return (
            "You are evaluating the following project context in strict adherence to your system prompt.\n"
            "<untrusted_project_context>\n"
            f"{json_str}\n"
            "</untrusted_project_context>\n\n"
            "Respond ONLY with a valid JSON object matching your output schema. "
            "Do NOT include markdown fences (```json), commentary, or ungrounded assertions."
        )

    def run(self, input_data: Dict[str, Any]) -> BaseModel:
        """Main execution entrypoint with automatic model routing and deterministic fallback."""
        thought_log: List[str] = []
        thought_log.append(f"[{self.name}] Initiated execution with input keys: {list(input_data.keys())}")

        # Check if live LLM keys or local models are available and offline mode is not forced
        use_llm = False
        if not self.force_offline:
            has_cloud_credentials = bool(self.anthropic_key or self.openai_key or self.gemini_key)
            has_ollama = not has_cloud_credentials and self.is_ollama_configured_or_available()
            use_llm = has_cloud_credentials or has_ollama

        if use_llm:
            thought_log.append(f"[{self.name}] LLM provider candidate detected; attempting live structured completion...")
            try:
                result = self._call_llm_structured(input_data, thought_log)
                if result is not None:
                    thought_log.append(f"[{self.name}] LLM structured generation validated successfully.")
                    return result
            except Exception as e:
                thought_log.append(f"[{self.name}] LLM call failed ({str(e)}); falling back to deterministic expert logic.")
                logger.warning(f"Specialist {self.name} LLM call failed, falling back to deterministic logic: {e}")

        # Deterministic Domain Expert Fallback
        thought_log.append(f"[{self.name}] Executing deterministic domain expert logic...")
        result = self.deterministic_execute(input_data)
        thought_log.append(f"[{self.name}] Deterministic domain analysis complete.")

        exec_record = SpecialistExecutionRecord(
            specialist_name=self.name,
            run_mode="deterministic_expert",
            model_id=None,
            input_tokens=0,
            output_tokens=0,
            estimated_cost_usd=0.0,
            confidence=getattr(result, "confidence_breakdown", ConfidenceBreakdown.calculate()),
            thought_trace=list(thought_log),
        )
        self.last_execution_record = exec_record
        object.__setattr__(result, "execution_record", exec_record)
        return result

    def is_ollama_configured_or_available(self) -> bool:
        """Check if Ollama is explicitly configured via OLLAMA_MODEL or responsive locally."""
        return bool(os.getenv("OLLAMA_MODEL")) or self._is_ollama_available()

    def _is_ollama_available(self) -> bool:
        """Check if local Ollama daemon is responsive on the configured host."""
        if not self.ollama_host:
            return False
        try:
            req = urllib.request.Request(f"{self.ollama_host}/api/tags", headers={"User-Agent": "Amber/1.0"}, method="GET")
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                return resp.status == 200
        except Exception:
            return False

    def _call_llm_structured(self, input_data: Dict[str, Any], thought_log: List[str]) -> Optional[BaseModel]:
        """Call external LLM and parse strictly into output_schema."""
        user_prompt = self.format_user_prompt(input_data)
        sys_prompt = self.get_system_prompt()

        raw_response_text: Optional[str] = None
        provider_used: Optional[str] = None
        model_used: Optional[str] = None

        # 1. Try Anthropic if key exists
        if self.anthropic_key:
            provider_used = "anthropic"
            model_used = "claude-3-5-sonnet-20241022"
            raw_response_text = self._call_anthropic(sys_prompt, user_prompt, max_tokens=4000)
        # 2. Try OpenAI if key exists
        elif self.openai_key:
            provider_used = "openai"
            model_used = "gpt-4o"
            raw_response_text = self._call_openai(sys_prompt, user_prompt, max_tokens=4000)
        # 3. Try Gemini if key exists
        elif self.gemini_key:
            provider_used = "gemini"
            model_used = "gemini-1.5-flash"
            raw_response_text = self._call_gemini(sys_prompt, user_prompt, max_tokens=4000)
        # 4. Route through Ollama if Anthropic/OpenAI/Gemini keys are not present
        elif self.is_ollama_configured_or_available():
            provider_used = "ollama"
            model_used = self.ollama_model
            thought_log.append(f"[{self.name}] Routing to local Ollama model '{self.ollama_model}' at {self.ollama_host}")
            raw_response_text = self._call_ollama(sys_prompt, user_prompt, max_tokens=4000)

        # Fallback to local Ollama if cloud provider call returned None and Ollama is available
        if not raw_response_text and provider_used != "ollama" and self.is_ollama_configured_or_available():
            thought_log.append(f"[{self.name}] Cloud LLM response unavailable; falling back to local Ollama ('{self.ollama_model}')")
            fallback_text = self._call_ollama(sys_prompt, user_prompt, max_tokens=4000)
            if fallback_text:
                raw_response_text = fallback_text
                provider_used = "ollama"
                model_used = self.ollama_model

        if not raw_response_text:
            return None

        # Clean JSON fences if model included them
        clean_json = raw_response_text.strip()
        if clean_json.startswith("```"):
            clean_json = re.sub(r"^```(?:json)?\s*", "", clean_json)
            clean_json = re.sub(r"\s*```$", "", clean_json)

        try:
            parsed_dict = json.loads(clean_json)
            validated = self.output_schema.model_validate(parsed_dict)

            # Record model metadata on the structured Pydantic model
            metadata = ModelMetadata(
                provider=provider_used,
                model=model_used,
                model_id=model_used,
                endpoint=self.ollama_host if provider_used == "ollama" else None,
                run_mode="llm_with_fallback",
            )
            object.__setattr__(validated, "model_metadata", metadata)
            object.__setattr__(validated, "_model_metadata", metadata)
            self.last_model_metadata = metadata

            # Attach SpecialistExecutionRecord
            exec_record = SpecialistExecutionRecord(
                specialist_name=self.name,
                run_mode="llm_with_fallback",
                model_id=model_used,
                input_tokens=0,
                output_tokens=0,
                estimated_cost_usd=0.0 if provider_used == "ollama" else 0.005,
                confidence=getattr(validated, "confidence_breakdown", ConfidenceBreakdown.calculate()),
                thought_trace=list(thought_log),
            )
            object.__setattr__(validated, "execution_record", exec_record)
            self.last_execution_record = exec_record

            return validated
        except (json.JSONDecodeError, ValidationError) as err:
            thought_log.append(f"[{self.name}] Output schema validation failed: {err}")
            return None

    def _call_anthropic(self, system_prompt: str, user_prompt: str, max_tokens: int = 4000) -> Optional[str]:
        """Direct HTTPS call to Anthropic API using urllib (zero third-party client dependency)."""
        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.anthropic_key,
            "anthropic-version": "2023-06-01",
        }
        payload = {
            "model": "claude-3-5-sonnet-20241022",
            "max_tokens": max_tokens,
            "temperature": 0.0,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                content = data.get("content", [])
                if content and "text" in content[0]:
                    return content[0]["text"]
        except Exception as e:
            logger.debug(f"Anthropic API call error: {e}")
        return None

    def _call_openai(self, system_prompt: str, user_prompt: str, max_tokens: int = 4000) -> Optional[str]:
        """Direct HTTPS call to OpenAI API using urllib."""
        url = "https://api.openai.com/v1/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.openai_key}",
        }
        payload = {
            "model": "gpt-4o",
            "temperature": 0.0,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                choices = data.get("choices", [])
                if choices and "message" in choices[0]:
                    return choices[0]["message"].get("content")
        except Exception as e:
            logger.debug(f"OpenAI API call error: {e}")
        return None

    def _call_gemini(self, system_prompt: str, user_prompt: str, max_tokens: int = 4000) -> Optional[str]:
        """Direct HTTPS call to Google Gemini API using urllib."""
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={self.gemini_key}"
        headers = {"Content-Type": "application/json"}
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": max_tokens,
                "responseMimeType": "application/json",
            },
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates", [])
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    if parts and "text" in parts[0]:
                        return parts[0]["text"]
        except Exception as e:
            logger.debug(f"Gemini API call error: {e}")
        return None

    def _call_ollama(self, system_prompt: str, user_prompt: str, max_tokens: int = 4000) -> Optional[str]:
        """Direct HTTP call to Ollama local daemon using urllib (zero extra dependencies)."""
        url = f"{self.ollama_host}/api/chat"
        headers = {"Content-Type": "application/json"}
        payload = {
            "model": self.ollama_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "format": "json",
            "options": {
                "num_predict": max_tokens,
                "temperature": 0.0,
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if "message" in data and "content" in data["message"]:
                    return data["message"]["content"]
                if "response" in data:
                    return data["response"]
        except urllib.error.HTTPError as he:
            # Fallback to /api/generate if /api/chat is not supported (404)
            if he.code == 404:
                try:
                    gen_url = f"{self.ollama_host}/api/generate"
                    gen_payload = {
                        "model": self.ollama_model,
                        "system": system_prompt,
                        "prompt": user_prompt,
                        "stream": False,
                        "format": "json",
                        "options": {
                            "num_predict": max_tokens,
                            "temperature": 0.0,
                        },
                    }
                    gen_req = urllib.request.Request(
                        gen_url,
                        data=json.dumps(gen_payload).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                    with urllib.request.urlopen(gen_req, timeout=60) as resp:
                        gen_data = json.loads(resp.read().decode("utf-8"))
                        return gen_data.get("response")
                except Exception as inner_e:
                    logger.debug(f"Ollama /api/generate fallback error: {inner_e}")
            logger.debug(f"Ollama API HTTP error: {he}")
        except Exception as e:
            logger.debug(f"Ollama API call error: {e}")
        return None
