"""Conductor subsystem for Amber Computer.

- ``Planner``: request -> validated plan (LLM, data-driven template, or an honest CANNOT_PLAN).
- ``Conductor``: the generic loop that runs any plan with all state in SQLite, gating Tier 3 actions behind human approval.
- ``MCDAConflictResolver``: lexicographic multi-criteria vendor selection (exposed as the ``select_vendor`` tool).
"""

from amber.conductor.mcda import (
    MCDAConflictResolver,
    ConductorArbitrationOutput,
    VendorDisqualificationRecord,
)
from amber.conductor.plan_models import PlanSpec, PlanStepSpec, PlanningOutcome, MissingContextItem

__all__ = [
    "MCDAConflictResolver",
    "ConductorArbitrationOutput",
    "VendorDisqualificationRecord",
    "PlanSpec",
    "PlanStepSpec",
    "PlanningOutcome",
    "MissingContextItem",
]
