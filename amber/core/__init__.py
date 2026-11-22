"""Amber Computer core infrastructure modules.

Contains:
- db: SQLite connection, WAL mode, foreign keys, schema migrations.
- models: Pydantic v2 data models matching schema and API contract.
- idempotency: Cryptographic SHA-256 idempotency key generation & atomic ledger.
- cpm_engine: NetworkX-based Critical Path Method engine.
- source_attribution: Verifiable span citation verification and hash matching.
- confidence: Composite confidence scoring formula C = 0.40G + 0.30S + 0.20V - 0.10P.
- simulator: Multi-Day Discrete Event Simulator and virtual clock.
- state_machine: Durable state machine, crash recovery, and rollback.
"""

from amber.core.db import (
    get_db_connection,
    init_db,
    run_wal_checkpoint,
    verify_db_integrity,
)
from amber.core.models import (
    ActionAuditLog,
    CitationRecord,
    ConfidenceBreakdown,
    HumanApprovalRequest,
    IdempotencyRecord,
    Job,
    PlanStep,
    SpecialistExecution,
    VirtualClockEvent,
)
from amber.core.idempotency import (
    compute_idempotency_key,
    check_idempotency,
    claim_idempotency_slot,
    commit_idempotency,
)
from amber.core.cpm_engine import (
    CPMEngine,
    CPMActivity,
    CPMScheduleResult,
)
from amber.core.source_attribution import (
    SourceAttributionEngine,
    CitationVerificationResult,
)
from amber.core.confidence import (
    calculate_composite_confidence,
    ConfidenceScore,
    ConfidenceThreshold,
)
from amber.core.simulator import (
    DiscreteEventSimulator,
    SimulatedClockEvent,
)
from amber.core.state_machine import (
    JobStateMachine,
    JobStatus,
    StepStatus,
)

__all__ = [
    "get_db_connection",
    "init_db",
    "run_wal_checkpoint",
    "verify_db_integrity",
    "Job",
    "PlanStep",
    "SpecialistExecution",
    "IdempotencyRecord",
    "ActionAuditLog",
    "VirtualClockEvent",
    "HumanApprovalRequest",
    "CitationRecord",
    "ConfidenceBreakdown",
    "compute_idempotency_key",
    "check_idempotency",
    "claim_idempotency_slot",
    "commit_idempotency",
    "CPMEngine",
    "CPMActivity",
    "CPMScheduleResult",
    "SourceAttributionEngine",
    "CitationVerificationResult",
    "calculate_composite_confidence",
    "ConfidenceScore",
    "ConfidenceThreshold",
    "DiscreteEventSimulator",
    "SimulatedClockEvent",
    "JobStateMachine",
    "JobStatus",
    "StepStatus",
]
