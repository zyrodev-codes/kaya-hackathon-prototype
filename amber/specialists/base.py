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
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Type, TypeVar

from pydantic import BaseModel, Field

from amber import config
from amber.llm import LLMError, get_llm_client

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
    locator: Optional[str] = Field(default=None, description="Canonical place in the document: '2.2/p1', 'BID-x/p2', 'SUB-26-001', 'ACT-200', 'MSG-001'")
    verified: bool = Field(default=False, description="True only when the quote was found verbatim at the locator in the project's own data")
    verification_note: Optional[str] = Field(default=None, description="Why verification failed (empty when verified)")

    @staticmethod
    def hash_of(verbatim_snippet: str) -> str:
        return hashlib.sha256(re.sub(r"\s+", " ", verbatim_snippet.strip()).encode("utf-8")).hexdigest()

    @classmethod
    def create(
        cls,
        document_id: str,
        document_title: str,
        page_number: int,
        verbatim_snippet: str,
        section_code: Optional[str] = None,
        table_row_col: Optional[str] = None,
        locator: Optional[str] = None,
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
            locator=locator,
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
    signals: Dict[str, Any] = Field(default_factory=dict, description="The measurements behind the four factors (citations verified, checks run, values found, issues)")

    @classmethod
    def calculate(
        cls,
        grounding_ratio: float,
        specialist_consensus: float,
        parameter_verification_ratio: float,
        ambiguity_penalty: float,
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
    estimated_cost_usd: Optional[float] = Field(default=0.0, description="Billed cost in USD; None when unknown. 0 for deterministic runs.")
    citations: List[CitationSpan] = Field(default_factory=list)
    confidence: Optional[ConfidenceBreakdown] = None
    thought_trace: List[str] = Field(default_factory=list)


class BaseSpecialist(ABC):
    """Abstract base class for all Amber Computer vertical specialists.

    Guarantees:
    1. Schema enforcement via Pydantic v2.
    2. Zero-failure offline operation via deterministic domain expert logic.
    3. Optional live LLM completion through the shared `LLMClient` (worker role), with real token/cost recording and
       automatic fallback to the deterministic logic.
    4. Span-level source attribution generation and confidence computation.
    """

    name: str = "base_specialist"
    description: str = "Base vertical specialist"
    output_schema: Type[BaseModel]
    # Specialists whose answer must come only from the project files set this False. The LLM path sends just the raw
    # input (ids), so it cannot ground an answer; it is re-enabled per specialist once a grounded prompt exists (Plan 3.1).
    llm_enabled: bool = True

    def __init__(self, force_offline: bool = False, llm_client: Optional[Any] = None):
        self.force_offline = force_offline or config.is_offline()
        self.llm_client = llm_client
        self.job_id: Optional[str] = None  # set by the caller so LLM usage is attributed to the job and step
        self.step_id: Optional[str] = None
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

    def _client(self) -> Any:
        return self.llm_client or get_llm_client()

    def run(self, input_data: Dict[str, Any]) -> BaseModel:
        """Main execution entrypoint with automatic model routing and deterministic fallback."""
        thought_log: List[str] = []
        thought_log.append(f"[{self.name}] Initiated execution with input keys: {list(input_data.keys())}")

        use_llm = (not self.force_offline) and self.llm_enabled and self._client().enabled

        if use_llm:
            thought_log.append(f"[{self.name}] LLM provider configured; attempting live structured completion...")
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
            confidence=getattr(result, "confidence_breakdown", None),
            thought_trace=list(thought_log),
        )
        self.last_execution_record = exec_record
        object.__setattr__(result, "execution_record", exec_record)
        return result

    def _call_llm_structured(self, input_data: Dict[str, Any], thought_log: List[str]) -> Optional[BaseModel]:
        """Call the LLM (worker role) and parse strictly into output_schema. Returns None if it cannot."""
        client = self._client()
        try:
            res = client.complete_json(
                "worker", self.get_system_prompt(), self.format_user_prompt(input_data), self.output_schema,
                job_id=self.job_id, step_id=self.step_id,
                on_event=lambda kind, message: thought_log.append(f"[{self.name}] {kind}: {message}"),
            )
        except LLMError as err:
            thought_log.append(f"[{self.name}] LLM unavailable ({err.kind}): {err}")
            return None
        return self._finish_llm_run(res.parsed, thought_log, [res])

    def _finish_llm_run(self, validated: BaseModel, thought_log: List[str], results: List[Any]) -> BaseModel:
        """Attach what the model calls of this run cost (tokens, list cost billed, latency, models) to the validated output."""
        models = list(dict.fromkeys(r.model for r in results))
        billed = [r.cost_usd_billed for r in results]
        cost = None if any(c is None for c in billed) else round(sum(billed), 6)
        metadata = ModelMetadata(
            provider=results[0].provider if results else None, model=models[-1] if models else None, model_id=", ".join(models) or None, endpoint=None,
            run_mode="llm_with_fallback", cache_hit=bool(results) and all(r.cache_hit for r in results),
            latency_ms=sum(r.latency_ms for r in results), calls=len(results),
        )
        object.__setattr__(validated, "model_metadata", metadata)
        object.__setattr__(validated, "_model_metadata", metadata)
        self.last_model_metadata = metadata
        exec_record = SpecialistExecutionRecord(
            specialist_name=self.name,
            run_mode="llm_with_fallback",
            model_id=metadata.model_id,
            input_tokens=sum(r.input_tokens for r in results),
            output_tokens=sum(r.output_tokens for r in results),
            estimated_cost_usd=cost,
            confidence=getattr(validated, "confidence_breakdown", None),
            thought_trace=list(thought_log),
        )
        object.__setattr__(validated, "execution_record", exec_record)
        self.last_execution_record = exec_record
        return validated
