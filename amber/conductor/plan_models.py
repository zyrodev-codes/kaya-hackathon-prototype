"""Plan data model (Execution_Plan section 5.5).

`PlannerResponse` is what the LLM is asked to return. `PlanSpec` is the validated plan the system stores and
executes: tiers come from the tool registry and approval gates are inserted by the system, never by the LLM.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_STEPS = 20
GATE_TOOL = "approval_gate"


class MissingContextItem(BaseModel):
    """Something the job needs that neither the request nor the project data provides."""

    key: str = ""
    what: str
    why: str = ""
    question: str = ""
    suggested_actions: List[str] = Field(default_factory=list)

    @classmethod
    def coerce(cls, value: Any) -> "MissingContextItem":
        if isinstance(value, MissingContextItem):
            return value
        if isinstance(value, str):
            return cls(what=value)
        if isinstance(value, dict):
            data = dict(value)
            if "what" not in data:
                data["what"] = str(data.get("item") or data.get("description") or data.get("key") or "unspecified item")
            return cls(**{k: v for k, v in data.items() if k in cls.model_fields})
        return cls(what=str(value))


class LLMPlanStep(BaseModel):
    """A step as the LLM writes it. Unknown fields (a tier, a status ...) are ignored on purpose."""

    model_config = ConfigDict(extra="ignore")

    step_id: str
    title: str = ""
    tool: str
    inputs: Dict[str, Any] = Field(default_factory=dict)
    depends_on: List[str] = Field(default_factory=list)
    why: str = ""


class PlannerResponse(BaseModel):
    """The JSON the planner prompt asks for."""

    model_config = ConfigDict(extra="ignore")

    cannot_plan: bool = False
    reason: str = ""
    goal_summary: str = ""
    parsed_constraints: Dict[str, Any] = Field(default_factory=dict)
    assumptions: List[str] = Field(default_factory=list)
    missing_context: List[MissingContextItem] = Field(default_factory=list)
    steps: List[LLMPlanStep] = Field(default_factory=list)

    @field_validator("missing_context", mode="before")
    @classmethod
    def _coerce_missing(cls, value: Any) -> Any:
        if value is None:
            return []
        return [MissingContextItem.coerce(v) for v in value]


class PlanStepSpec(BaseModel):
    step_id: str
    title: str
    tool: str
    inputs: Dict[str, Any] = Field(default_factory=dict)
    depends_on: List[str] = Field(default_factory=list)
    why: str = ""
    tier: Literal[1, 2, 3] = 1  # assigned from the registry
    kind: Literal["tool", "approval_gate"] = "tool"
    gate_for: Optional[str] = None  # for a gate: the Tier 3 step it guards
    added_by_system: bool = False


class PlanSpec(BaseModel):
    goal_summary: str = ""
    parsed_constraints: Dict[str, Any] = Field(default_factory=dict)
    assumptions: List[str] = Field(default_factory=list)
    missing_context: List[MissingContextItem] = Field(default_factory=list)
    steps: List[PlanStepSpec]
    source: Literal["llm", "template"] = "llm"
    template: Optional[str] = None
    version: int = 1

    def step(self, step_id: str) -> Optional[PlanStepSpec]:
        return next((s for s in self.steps if s.step_id == step_id), None)


class PlanningOutcome(BaseModel):
    """Result of planning: a plan, or an honest "I cannot plan this" with exactly what is needed."""

    status: Literal["PLANNED", "CANNOT_PLAN"]
    plan: Optional[PlanSpec] = None
    reason: str = ""
    needed: List[MissingContextItem] = Field(default_factory=list)
    source: Literal["llm", "template", "none"] = "none"
    model_id: Optional[str] = None
    notes: List[str] = Field(default_factory=list)  # e.g. "LLM planner failed (timeout); used the built-in template"
