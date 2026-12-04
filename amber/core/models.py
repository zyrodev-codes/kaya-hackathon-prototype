"""Pydantic v2 domain data models for Amber Computer.

Defines schemas matching docs/DATABASE.md and docs/API_CONTRACT.md:
- Job
- PlanStep
- SpecialistExecution
- IdempotencyRecord
- ActionAuditLog
- ProjectArtifact
- VirtualClockEvent
- HumanApprovalRequest
- CitationRecord (alias for CitationSpan)
- ConfidenceBreakdown
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import BaseModel, Field, field_validator

from amber.specialists.base import CitationSpan, ConfidenceBreakdown

# Convenient alias
CitationRecord = CitationSpan

JobStatus = Literal[
    "PLANNING",
    "EXECUTING",
    "WAITING_FOR_APPROVAL",
    "WAITING_HUMAN",
    "WAITING_EVENT",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
]

StepStatus = Literal[
    "PENDING",
    "RUNNING",
    "COMPLETED",
    "WAITING_APPROVAL",
    "WAITING_HUMAN",
    "WAITING_EVENT",
    "BLOCKED",
    "FAILED",
    "SKIPPED",
]

# Specialist / tool names are free text (the tool registry validates them in Phase 2).
SpecialistName = str

ActionTier = Literal[1, 2, 3]

ActorType = Literal[
    "CONDUCTOR",
    "SPECIALIST",
    "HUMAN_USER",
    "SYSTEM",
]

ApprovalStatus = Literal[
    "PENDING",
    "APPROVED",
    "REJECTED",
    "MODIFIED",
    "EXPIRED",
    "INVALIDATED",
]

RiskLevel = Literal[
    "LOW",
    "MEDIUM",
    "HIGH",
    "CRITICAL",
]

IdempotencyStatus = Literal[
    "IN_PROGRESS",
    "COMMITTED",
    "FAILED",
]

ArtifactType = str  # validated in Python, not by a DB CHECK

ClockEventType = str  # extendable event types (see Execution_Plan 4.1/4.2)


def current_iso_time() -> str:
    """Return current UTC time in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"


# ============================================================================
# Core Domain Entity Models
# ============================================================================

class Job(BaseModel):
    """Orchestration entity for high-level construction management jobs."""

    job_id: str
    job_prompt: str
    project_id: str = "project-alpha"
    current_phase: str = "INGESTION"
    status: JobStatus = "PLANNING"
    virtual_clock_date: str = Field(default_factory=current_iso_time)
    plan_version: int = 1
    replan_count: int = 0
    total_tokens_consumed: int = 0
    total_cost_usd: float = 0.0
    created_at: str = Field(default_factory=current_iso_time)
    updated_at: str = Field(default_factory=current_iso_time)

    model_config = {"from_attributes": True}


class PlanStep(BaseModel):
    """Discrete step within The Conductor's dynamic task DAG."""

    step_id: str
    job_id: str
    step_index: int
    title: str
    description: Optional[str] = None
    assigned_specialist: SpecialistName
    tool_name: Optional[str] = None
    status: StepStatus = "PENDING"
    dependencies_json: str = "[]"
    inputs_json: Optional[str] = None
    output_json: Optional[str] = None
    confidence_score: Optional[float] = None
    error_message: Optional[str] = None
    retry_count: int = 0
    duration_ms: Optional[int] = None
    summary: Optional[str] = None
    meta_json: Optional[str] = None
    started_at: Optional[str] = None
    created_at: str = Field(default_factory=current_iso_time)
    completed_at: Optional[str] = None

    @property
    def dependencies(self) -> List[str]:
        """Parse dependencies JSON string into list of step IDs."""
        try:
            return json.loads(self.dependencies_json)
        except Exception:
            return []

    @property
    def parsed_output(self) -> Optional[Dict[str, Any]]:
        """Parse output JSON string into Python dictionary."""
        if not self.output_json:
            return None
        try:
            return json.loads(self.output_json)
        except Exception:
            return None

    model_config = {"from_attributes": True}


class SpecialistExecution(BaseModel):
    """Granular execution trace and citations from a domain specialist."""

    execution_id: str
    job_id: str = ""
    step_id: str
    specialist_name: str
    tool_name: Optional[str] = None
    input_payload: str
    output_payload: str
    citations_json: str = "[]"
    confidence_score: Optional[float] = None
    duration_ms: Optional[int] = None
    model_id: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Optional[float] = None
    created_at: str = Field(default_factory=current_iso_time)

    @property
    def citations(self) -> List[CitationSpan]:
        """Parse citations JSON string into CitationSpan objects."""
        try:
            data = json.loads(self.citations_json)
            return [CitationSpan(**c) if isinstance(c, dict) else c for c in data]
        except Exception:
            return []

    model_config = {"from_attributes": True}


class IdempotencyRecord(BaseModel):
    """Cryptographic ledger entry preventing duplicate non-reversible actions."""

    idempotency_key: str
    job_id: str
    action_type: str
    target_entity_id: str
    payload_hash: str
    status: IdempotencyStatus
    result_payload: Optional[str] = None
    executed_at: str = Field(default_factory=current_iso_time)

    model_config = {"from_attributes": True}


class ActionAuditLog(BaseModel):
    """Immutable, append-only compliance audit trail record."""

    log_id: Optional[int] = None
    job_id: str
    event_type: str
    action_tier: ActionTier
    actor_type: ActorType
    actor_id: str
    event_data: str
    virtual_date: str
    created_at: str = Field(default_factory=current_iso_time)

    @property
    def parsed_event_data(self) -> Dict[str, Any]:
        """Parse JSON event payload."""
        try:
            return json.loads(self.event_data)
        except Exception:
            return {}

    model_config = {"from_attributes": True}


class ProjectArtifact(BaseModel):
    """Deliverable generated during job execution (bid matrix, PO, transmittal)."""

    artifact_id: str
    job_id: str
    step_id: Optional[str] = None
    artifact_type: ArtifactType
    title: str
    file_path: Optional[str] = None
    content_json: str
    mime_type: str = "application/json"
    sha256_hash: str
    created_at: str = Field(default_factory=current_iso_time)

    model_config = {"from_attributes": True}


class VirtualClockEvent(BaseModel):
    """Discrete timeline event queued for future simulated timestamps."""

    event_id: str
    job_id: str
    scheduled_virtual_time: str
    event_type: ClockEventType
    payload_json: str
    status: Literal["PENDING", "PROCESSED", "CANCELLED"] = "PENDING"
    processed_at: Optional[str] = None
    created_at: str = Field(default_factory=current_iso_time)

    @property
    def parsed_payload(self) -> Dict[str, Any]:
        try:
            return json.loads(self.payload_json)
        except Exception:
            return {}

    model_config = {"from_attributes": True}


class HumanApprovalRequest(BaseModel):
    """Mandatory gate for Tier 3 non-reversible contractual actions."""

    approval_id: str
    job_id: str
    step_id: str
    action_type: str
    action_tier: int = 3
    proposed_payload_json: str
    risk_level: RiskLevel
    status: ApprovalStatus = "PENDING"
    approval_token: str
    decided_by: Optional[str] = None
    decision_reason: Optional[str] = None
    decided_at: Optional[str] = None
    created_at: str = Field(default_factory=current_iso_time)

    @property
    def parsed_payload(self) -> Dict[str, Any]:
        try:
            return json.loads(self.proposed_payload_json)
        except Exception:
            return {}

    model_config = {"from_attributes": True}


# ============================================================================
# API Request / Response Schemas
# ============================================================================

class StandardResponse(BaseModel):
    """Unified success response envelope conforming to docs/API_CONTRACT.md."""

    success: bool = True
    data: Any
    meta: Dict[str, Any] = Field(default_factory=dict)


class RFC7807Error(BaseModel):
    """RFC 7807 compliant structured error format."""

    type: str
    title: str
    status: int
    code: str
    detail: str
    instance: Optional[str] = None
    invalid_params: List[Dict[str, Any]] = Field(default_factory=list)
    remediation: Optional[str] = None


class ErrorResponse(BaseModel):
    """Unified error response envelope."""

    success: bool = False
    error: RFC7807Error


class JobCreateRequest(BaseModel):
    """Request payload to create a new autonomous construction job."""

    prompt: str = Field(min_length=5, description="High-level construction directive")
    project_id: str = Field(default="project-alpha")
    initial_virtual_date: Optional[str] = None
    autonomous_mode: bool = False


class SimulationAdvanceRequest(BaseModel):
    """Request to advance virtual simulation clock."""

    days_to_advance: int = Field(ge=1, le=365, description="Simulated calendar days to step forward")


class HumanApprovalActionRequest(BaseModel):
    """User submission for human-in-the-loop approval gate."""

    action: Literal["APPROVE", "REJECT", "MODIFY"]
    approval_token: str
    user_id: str
    decision_reason: str
    modified_payload: Optional[Dict[str, Any]] = None
