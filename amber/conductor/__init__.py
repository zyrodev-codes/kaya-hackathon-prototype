"""Conductor Orchestration Subsystem for Amber Computer.

Includes:
- JobPlanner: Dynamic DAG decomposition from plain English directives.
- MCDAConflictResolver: Lexicographic multi-criteria decision arbitration.
- AmberConductor: Execution coordinator, Tier 3 action gating, transparent thought traces, and audit logging.
"""

from amber.conductor.planner import JobPlanner, ExecutionPlanDAG, PlanStep
from amber.conductor.mcda import (
    MCDAConflictResolver,
    ConductorArbitrationOutput,
    VendorDisqualificationRecord,
)
from amber.conductor.orchestrator import (
    AmberConductor,
    HumanApprovalPacket,
    HumanEscalationPacket,
    ThoughtStreamEntry,
    ActionAuditRecord,
)

__all__ = [
    "JobPlanner",
    "ExecutionPlanDAG",
    "PlanStep",
    "MCDAConflictResolver",
    "ConductorArbitrationOutput",
    "VendorDisqualificationRecord",
    "AmberConductor",
    "HumanApprovalPacket",
    "HumanEscalationPacket",
    "ThoughtStreamEntry",
    "ActionAuditRecord",
]
