"""Tool registry: the catalogue of everything the agent can do (Execution_Plan 2.2, section 5.4).

The planner chooses tools from this catalogue; the conductor loop runs them and enforces the rules written here:

* the safety TIER of a tool comes from its registration, never from the planner or an LLM;
* a Tier 3 tool (irreversible / external) cannot be invoked without an approval grant that names this exact job, step
  and tool, and it runs at most once per identity (idempotency ledger);
* a tool whose required project data is missing does not run: it returns a MISSING_CONTEXT escalation instead.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Literal, Optional, Type

from pydantic import BaseModel, Field

from amber.core.db import get_db_connection
from amber.data.project_store import MissingItem, ProjectContext
from amber.specialists.base import CitationSpan

logger = logging.getLogger("amber.tools")


class ApprovalRequired(Exception):
    """A Tier 3 tool was invoked without a matching human approval."""


class UnknownTool(KeyError):
    pass


class TransientToolError(Exception):
    """A failure that may clear by itself (timeout, 429, 5xx, an injected failure): the conductor retries the step with backoff.

    `virtual=True` marks a simulated tool: the backoff is counted in virtual time (logged, not slept)."""

    def __init__(self, message: str, virtual: bool = False):
        super().__init__(message)
        self.virtual = virtual


class PermanentToolError(Exception):
    """A failure that retrying cannot fix (invalid input, missing data): the step fails at once and is not retried."""


class EscalationRequest(BaseModel):
    """A tool asks the conductor to stop and ask a human."""

    escalation_type: str = Field(description="MISSING_CONTEXT | NO_AWARD | LOW_CONFIDENCE | DISAGREEMENT | QUESTION | ...")
    blocker: str
    question: str = ""
    options: List[str] = Field(default_factory=list)
    evidence: List[Dict[str, Any]] = Field(default_factory=list)


class ToolResult(BaseModel):
    """What a tool hands back to the conductor. `output` is validated against the tool's output model."""

    output: Dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    confidence: Optional[float] = None
    confidence_breakdown: Optional[Dict[str, Any]] = None
    citations: List[CitationSpan] = Field(default_factory=list)
    escalate: Optional[EscalationRequest] = None
    run_mode: str = "deterministic"
    model_id: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Optional[float] = 0.0
    thoughts: List[str] = Field(default_factory=list)
    already_done: bool = False  # Tier 3: this exact action had been performed before; nothing was repeated
    disagreements: List[Dict[str, Any]] = Field(default_factory=list, description="Open disagreements between two readings of the same value (3.6); the conductor asks a person")
    citation_check: Optional[Dict[str, Any]] = None  # filled by the conductor's citation check: {"total": n, "verified": m, "failed": [...]}


@dataclass(frozen=True)
class ApprovalGrant:
    """Proof that a human approved this exact action (created by the conductor after approve())."""

    approval_id: str
    job_id: str
    step_id: str
    tool_name: str
    approved_by: str


@dataclass
class ToolContext:
    job_id: str
    step_id: str
    project: ProjectContext
    virtual_date: str  # ISO timestamp of the job's virtual clock
    db_path: Optional[str] = None
    llm: Any = None
    approval: Optional[ApprovalGrant] = None
    # Completed steps of this job, by step id: {"tool", "output", "summary", "confidence", "citations"}. Filled by the conductor
    # before every call so a tool (for example an approval card or the report) can use real upstream results.
    upstream: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    idempotency_key: Optional[str] = None  # set by the registry for Tier 3 tools
    # Disagreements a person already settled in this job: id -> 'data_files' | 'llm' (filled by the conductor from the answered escalations)
    resolutions: Dict[str, str] = field(default_factory=dict)
    # Tier 3 only: the connection whose open transaction the executor will commit together with the idempotency ledger (4.6)
    tx: Optional[sqlite3.Connection] = None

    @property
    def today(self) -> str:
        return self.virtual_date[:10]

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Connection for writing a side effect. Inside a Tier 3 action it is the executor's connection and nothing is committed here: the side
        effect, the ledger and the audit row are committed together. Elsewhere it opens its own connection and commits on exit."""
        if self.tx is not None:
            yield self.tx
            return
        conn = get_db_connection(self.db_path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()


Handler = Callable[[ToolContext, BaseModel], ToolResult]
ApprovalCard = Callable[[ToolContext, BaseModel], Dict[str, Any]]
Reconcile = Callable[[ToolContext, BaseModel, str], Optional[ToolResult]]


@dataclass
class ToolSpec:
    name: str
    description: str
    tier: Literal[1, 2, 3]
    input_model: Type[BaseModel]
    output_model: Type[BaseModel]
    handler: Handler
    group: str = "read"  # read | specialist | action | control
    specialist: Optional[str] = None
    requires: List[str] = field(default_factory=list)
    idempotency_fields: List[str] = field(default_factory=list)
    approval_card: Optional[ApprovalCard] = None
    # Tier 3: given an IN_PROGRESS key left by a crash, return the result if the side effect is already stored (looking in the tool's own table), else None
    reconcile: Optional[Reconcile] = None

    def describe(self) -> Dict[str, Any]:
        schema = self.input_model.model_json_schema()
        return {
            "name": self.name,
            "tier": self.tier,
            "group": self.group,
            "description": self.description,
            "input_schema": {"properties": schema.get("properties", {}), "required": schema.get("required", []),
                             # nested models (e.g. the messages of draft_email) are only described under $defs; without them the planner guesses the shape
                             **({"$defs": schema["$defs"]} if schema.get("$defs") else {})},
            "output_fields": list(self.output_model.model_fields.keys()),
            "requires": self.requires,
            **({"idempotency_fields": self.idempotency_fields} if self.tier == 3 else {}),
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: Dict[str, ToolSpec] = {}

    # ------------------------------------------------------------------ catalogue
    def register(self, spec: ToolSpec) -> ToolSpec:
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered")
        if spec.tier == 3 and not spec.idempotency_fields:
            raise ValueError(f"Tier 3 tool '{spec.name}' must declare idempotency_fields")
        if spec.tier == 3 and spec.approval_card is None:
            raise ValueError(f"Tier 3 tool '{spec.name}' must provide an approval_card")
        self._tools[spec.name] = spec
        return spec

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError:
            raise UnknownTool(name) from None

    def has(self, name: str) -> bool:
        return name in self._tools

    def names(self) -> List[str]:
        return list(self._tools)

    def all(self) -> List[ToolSpec]:
        return list(self._tools.values())

    def describe_all(self) -> List[Dict[str, Any]]:
        return [t.describe() for t in self._tools.values()]

    def describe_for_planner(self) -> str:
        """Compact JSON digest of the catalogue, for the planner prompt."""
        return json.dumps(self.describe_all(), separators=(",", ":"))

    # ------------------------------------------------------------------ execution
    def missing_for(self, spec: ToolSpec, inputs: Dict[str, Any], project: ProjectContext) -> List[MissingItem]:
        class _Safe(dict):
            def __missing__(self, key: str) -> str:
                return ""

        needs = []
        for template in spec.requires:
            needs.append(template.format_map(_Safe({k: ("" if v is None else v) for k, v in inputs.items()})))
        return project.missing(needs)

    def invoke(self, name: str, ctx: ToolContext, raw_inputs: Dict[str, Any]) -> ToolResult:
        """Validate inputs, enforce tier and data requirements, run the tool, validate its output."""
        spec = self.get(name)
        inp = spec.input_model.model_validate(raw_inputs or {})
        inputs = inp.model_dump(mode="json")

        missing = self.missing_for(spec, inputs, ctx.project)
        if missing:
            return ToolResult(
                output={"status": "MISSING_CONTEXT", "missing": [m.model_dump() for m in missing]},
                summary=f"{name} did not run: " + "; ".join(m.what for m in missing),
                escalate=EscalationRequest(
                    escalation_type="MISSING_CONTEXT",
                    blocker="Required project data is missing: " + "; ".join(m.what for m in missing),
                    question="; ".join(m.why for m in missing),
                    options=sorted({a for m in missing for a in m.suggested_actions}),
                    evidence=[m.model_dump() for m in missing],
                ),
            )

        if spec.tier == 3:
            return self._invoke_tier3(spec, ctx, inp, inputs)
        return self._run(spec, ctx, inp)

    def _run(self, spec: ToolSpec, ctx: ToolContext, inp: BaseModel) -> ToolResult:
        result = spec.handler(ctx, inp)
        if result.escalate is None:
            result.output = spec.output_model.model_validate(result.output).model_dump(mode="json")
        return result

    def _invoke_tier3(self, spec: ToolSpec, ctx: ToolContext, inp: BaseModel, inputs: Dict[str, Any]) -> ToolResult:
        from amber.tools.executor import execute_t3     # imported here: the executor itself imports this module

        return execute_t3(spec, ctx, inp, inputs, run=self._run)


def load_record_updates(db_path: Optional[str], project_id: str) -> List[Dict[str, Any]]:
    """The agent's recorded edits to project records, oldest first (merged into ProjectContext reads)."""
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT record_type, record_id, field_name, old_value, new_value, job_id, created_at FROM project_record_updates "
            "WHERE project_id = ? ORDER BY created_at, rowid", (project_id,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# --------------------------------------------------------------------------------------------- global registry
_REGISTRY: Optional[ToolRegistry] = None


def get_registry() -> ToolRegistry:
    """The process-wide registry with all built-in tools registered."""
    global _REGISTRY
    if _REGISTRY is None:
        registry = ToolRegistry()
        from amber.tools.builtin import register_all

        register_all(registry)
        _REGISTRY = registry
    return _REGISTRY
