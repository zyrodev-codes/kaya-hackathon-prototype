"""Job Planner and Dynamic Task DAG Decomposition Engine for Amber Computer.

Translates plain-English construction management directives into structured,
executable Directed Acyclic Graphs (DAGs) of discrete PlanSteps with strict
dependency topology, assigned vertical specialists, and action safety tiers.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class PlanStep(BaseModel):
    """Discrete executable task in the Conductor's dynamic execution DAG."""

    step_id: str = Field(description="Unique step identifier, e.g., 'STEP-001'")
    step_index: int = Field(description="Zero-indexed execution order")
    title: str = Field(description="Human-readable step title")
    description: str = Field(description="Detailed objective and expected output")
    assigned_specialist: Literal[
        "conductor",
        "submittal_tracker",
        "spec_inspector",
        "bid_procurement_analyst",
        "cpm_schedule_forecaster",
    ]
    action_tier: Literal["TIER_1_READ", "TIER_2_MUTATION", "TIER_3_GATE"]
    dependencies: List[str] = Field(default_factory=list, description="List of prerequisite step_ids")
    status: Literal["PENDING", "RUNNING", "COMPLETED", "WAITING_APPROVAL", "FAILED", "BLOCKED"] = "PENDING"
    output_payload: Optional[Dict[str, Any]] = None
    confidence_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    requires_human_approval: bool = False
    idempotency_key: Optional[str] = None


class ExecutionPlanDAG(BaseModel):
    """Complete Directed Acyclic Graph representing the decomposition of a job prompt."""

    run_id: str
    job_prompt: str
    total_steps: int
    current_step_index: int = 0
    steps: List[PlanStep]
    estimated_duration_days: float
    total_budget_allocated_usd: Optional[float] = None
    projected_total_cost_usd: Optional[float] = None
    plan_confidence_score: float = Field(ge=0.0, le=1.0)
    replan_count: int = 0

    def get_step(self, step_id: str) -> Optional[PlanStep]:
        for s in self.steps:
            if s.step_id == step_id:
                return s
        return None

    def get_executable_steps(self) -> List[PlanStep]:
        """Return steps ready for execution (PENDING or WAITING_APPROVAL) whose prerequisite dependencies are all COMPLETED."""
        completed_ids = {s.step_id for s in self.steps if s.status == "COMPLETED"}
        ready: List[PlanStep] = []
        for s in self.steps:
            if s.status in ("PENDING", "WAITING_APPROVAL"):
                if all(dep in completed_ids for dep in s.dependencies):
                    ready.append(s)
        return ready


class JobPlanner:
    """Natural Language Construction Job Planner."""

    @classmethod
    def plan(
        cls,
        prompt: str,
        project_id: str = "project-alpha",
        budget_usd: Optional[float] = None,
        target_date: Optional[str] = None,
    ) -> ExecutionPlanDAG:
        run_id = f"run-{uuid.uuid4().hex[:8]}"
        lower_prompt = prompt.lower()

        # Extract budget if mentioned in prompt (e.g., "$600,000" or "600k")
        if budget_usd is None:
            budget_match = re.search(r"\$\s*(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+k|\d+m)", lower_prompt)
            if budget_match:
                raw_b = budget_match.group(1).replace(",", "")
                if "k" in raw_b:
                    budget_usd = float(raw_b.replace("k", "")) * 1000.0
                elif "m" in raw_b:
                    budget_usd = float(raw_b.replace("m", "")) * 1000000.0
                else:
                    budget_usd = float(raw_b)
            else:
                budget_usd = 600000.0

        # Extract date if mentioned (e.g., "2027-03-15")
        if target_date is None:
            date_match = re.search(r"\b(202\d-\d{2}-\d{2})\b", prompt)
            if date_match:
                target_date = date_match.group(1)
            else:
                target_date = "2027-03-15"

        # Scenario Classification
        is_submittal_job = any(k in lower_prompt for k in ["submittal", "chase", "overdue", "week late", "delinquent"])
        is_order_or_buyout = any(k in lower_prompt for k in ["ordered by", "order by", "buyout", "procure the", "award", "level the bids", "level bids", "within budget"])

        if is_submittal_job and not is_order_or_buyout:
            return cls._build_submittal_tracking_dag(run_id, prompt, target_date)
        else:
            return cls._build_procurement_dag(run_id, prompt, budget_usd, target_date)

    @classmethod
    def _build_procurement_dag(
        cls,
        run_id: str,
        prompt: str,
        budget_usd: float,
        target_date: str,
    ) -> ExecutionPlanDAG:
        steps = [
            PlanStep(
                step_id="STEP-001",
                step_index=0,
                title="Audit Specification & Life-Safety Compliance",
                description="Extract CSI Section 26 24 19 requirements (100 kAIC, copper busbar, NEMA 3R) and perform clause-by-clause audit of Schneider, Eaton, and Siemens cut-sheets.",
                assigned_specialist="spec_inspector",
                action_tier="TIER_1_READ",
                dependencies=[],
            ),
            PlanStep(
                step_id="STEP-002",
                step_index=1,
                title="Normalize Multi-Vendor Bids & Scope Leveling",
                description=f"Equalize Schneider, Eaton, and Siemens bids to FOB Jobsite, quantify missing scope exclusions (e.g. Siemens $18k seismic kit), and evaluate against ${budget_usd:,.2f} budget.",
                assigned_specialist="bid_procurement_analyst",
                action_tier="TIER_1_READ",
                dependencies=["STEP-001"],
            ),
            PlanStep(
                step_id="STEP-003",
                step_index=2,
                title="Evaluate PERT Lead Times & CPM Schedule Float",
                description=f"Model 3-point lead time uncertainty (min, mode, max) against target on-site delivery date {target_date} and calculate Total Float (TF) erosion on P6 critical path.",
                assigned_specialist="cpm_schedule_forecaster",
                action_tier="TIER_1_READ",
                dependencies=["STEP-002"],
            ),
            PlanStep(
                step_id="STEP-004",
                step_index=3,
                title="Lexicographic Multi-Criteria Decision Analysis (MCDA)",
                description="Resolve specialist trade-offs enforcing Priority 1: Life-Safety (Spec Inspector) > Priority 2: Schedule Float (CPM Forecaster) > Priority 3: Commercial Cost (Bid Analyst).",
                assigned_specialist="conductor",
                action_tier="TIER_1_READ",
                dependencies=["STEP-001", "STEP-002", "STEP-003"],
            ),
            PlanStep(
                step_id="STEP-005",
                step_index=4,
                title="Stage Formal Purchase Order Package & Scope Alignment",
                description="Generate itemized purchase order draft for winning vendor (Schneider Electric) including warranty clauses, delivery milestones, and spec compliance certificates.",
                assigned_specialist="conductor",
                action_tier="TIER_2_MUTATION",
                dependencies=["STEP-004"],
            ),
            PlanStep(
                step_id="STEP-006",
                step_index=5,
                title="Human Approval Gate for Purchase Order Execution",
                description="Halt execution and present interactive approval modal to Project Manager for cryptographic digital signature before committing contractual funds.",
                assigned_specialist="conductor",
                action_tier="TIER_3_GATE",
                requires_human_approval=True,
                dependencies=["STEP-005"],
            ),
            PlanStep(
                step_id="STEP-007",
                step_index=6,
                title="Commit Purchase Order & Transmit to Vendor",
                description="Upon verified human approval, register executed PO in verified project ledger and dispatch electronic transmittal to vendor.",
                assigned_specialist="conductor",
                action_tier="TIER_3_GATE",
                dependencies=["STEP-006"],
            ),
        ]

        return ExecutionPlanDAG(
            run_id=run_id,
            job_prompt=prompt,
            total_steps=len(steps),
            current_step_index=0,
            steps=steps,
            estimated_duration_days=5.0,
            total_budget_allocated_usd=budget_usd,
            projected_total_cost_usd=542000.0,
            plan_confidence_score=0.96,
            replan_count=0,
        )

    @classmethod
    def _build_submittal_tracking_dag(
        cls,
        run_id: str,
        prompt: str,
        target_date: str,
    ) -> ExecutionPlanDAG:
        steps = [
            PlanStep(
                step_id="STEP-001",
                step_index=0,
                title="Scan Submittal Register for Delinquent Packages",
                description="Scan master submittal register, compare scheduled submission dates against current virtual clock, and flag packages delinquent by > 7 calendar days.",
                assigned_specialist="submittal_tracker",
                action_tier="TIER_1_READ",
                dependencies=[],
            ),
            PlanStep(
                step_id="STEP-002",
                step_index=1,
                title="Correlate Incoming Subcontractor Correspondence",
                description="Analyze simulated project mailbox events, match incoming subcontractor emails/attachments, and determine if partial shop drawings have been transmitted.",
                assigned_specialist="submittal_tracker",
                action_tier="TIER_1_READ",
                dependencies=["STEP-001"],
            ),
            PlanStep(
                step_id="STEP-003",
                step_index=2,
                title="Assess CPM Critical Path Schedule Exposure",
                description="Feed delinquent submittals into Primavera P6 network to calculate Total Float (TF) erosion and identify packages that delay successor milestones.",
                assigned_specialist="cpm_schedule_forecaster",
                action_tier="TIER_1_READ",
                dependencies=["STEP-001", "STEP-002"],
            ),
            PlanStep(
                step_id="STEP-004",
                step_index=3,
                title="Stage Formal Vendor Chase Transmittals",
                description="Draft itemized, legally binding follow-up transmittals addressed to delinquent vendors citing exact contract delivery dates and schedule impacts.",
                assigned_specialist="submittal_tracker",
                action_tier="TIER_2_MUTATION",
                dependencies=["STEP-003"],
            ),
            PlanStep(
                step_id="STEP-005",
                step_index=4,
                title="Human Approval Gate to Dispatch External Transmittals",
                description="Halt execution and present transmittal draft to Project Engineer for review and approval prior to external vendor transmission.",
                assigned_specialist="conductor",
                action_tier="TIER_3_GATE",
                requires_human_approval=True,
                dependencies=["STEP-004"],
            ),
        ]

        return ExecutionPlanDAG(
            run_id=run_id,
            job_prompt=prompt,
            total_steps=len(steps),
            current_step_index=0,
            steps=steps,
            estimated_duration_days=2.0,
            total_budget_allocated_usd=None,
            projected_total_cost_usd=None,
            plan_confidence_score=0.98,
            replan_count=0,
        )
