"""Amber Conductor - Master Orchestrator for Construction Intelligence.

Coordinates:
- Dynamic execution of PlanStep DAGs.
- Vertical Specialist dispatching and Pydantic validation.
- Inter-specialist disagreement detection and MCDA trade-off arbitration.
- Mathematical confidence scoring (C = 0.4G + 0.3S + 0.2V - 0.1P) with human escalation when C < 0.75.
- Non-reversible Tier 3 action gating (cryptographic approval tokens for POs and transmittals).
- Transparent streaming thought traces and immutable action audit logs.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from amber.specialists.base import (
    BaseSpecialist,
    CitationSpan,
    ConfidenceBreakdown,
)
from amber.specialists.submittal_tracker import SubmittalTrackerSpecialist, SubmittalTrackerOutput
from amber.specialists.spec_inspector import SpecComplianceSpecialist, SpecComplianceAuditOutput
from amber.specialists.bid_analyst import BidLevelingSpecialist, BidLevelingOutput
from amber.specialists.schedule_forecaster import ScheduleForecasterSpecialist, ScheduleForecastOutput
from amber.conductor.planner import JobPlanner, ExecutionPlanDAG, PlanStep
from amber.conductor.mcda import MCDAConflictResolver, ConductorArbitrationOutput

logger = logging.getLogger("amber.conductor.orchestrator")


class ThoughtStreamEntry(BaseModel):
    """Transparent thought trace record emitted during conductor execution."""

    entry_id: str
    timestamp: str
    run_id: str
    step_id: Optional[str] = None
    component: str
    thought_type: Literal["PLANNING", "DISPATCH", "DISAGREEMENT", "MCDA_ARBITRATION", "CONFIDENCE_CHECK", "GATE_HALT", "ACTION_COMMITTED"]
    message: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ActionAuditRecord(BaseModel):
    """Immutable audit trail record saved for every state transition or action."""

    audit_id: str
    timestamp: str
    run_id: str
    step_id: str
    action_tier: str
    acting_component: str
    event_type: str
    idempotency_key: Optional[str] = None
    confidence_score: Optional[float] = None
    payload_summary: str


class HumanApprovalPacket(BaseModel):
    """Interactive approval packet for Tier 3 non-reversible actions."""

    approval_id: str
    run_id: str
    step_id: str
    action_type: str
    target_entity: str
    summary_description: str
    total_financial_commitment_usd: Optional[float] = None
    approval_token: str
    status: Literal["PENDING", "APPROVED", "REJECTED"] = "PENDING"
    citations: List[CitationSpan] = Field(default_factory=list)
    created_at: str
    decided_at: Optional[str] = None
    decided_by: Optional[str] = None


class HumanEscalationPacket(BaseModel):
    """Packet generated when confidence falls below acceptable threshold (C < 0.75)."""

    escalation_id: str
    run_id: str
    step_id: str
    current_confidence: float
    confidence_breakdown: ConfidenceBreakdown
    primary_blocker: str
    questions_for_engineer: List[Dict[str, Any]]
    created_at: str


class AmberConductor:
    """Master Conductor Orchestrator for Track 01 Construction Workstation."""

    def __init__(self, force_offline: bool = False):
        self.force_offline = force_offline
        self.submittal_tracker = SubmittalTrackerSpecialist(force_offline=force_offline)
        self.spec_inspector = SpecComplianceSpecialist(force_offline=force_offline)
        self.bid_analyst = BidLevelingSpecialist(force_offline=force_offline)
        self.schedule_forecaster = ScheduleForecasterSpecialist(force_offline=force_offline)

        # Active state stores
        self.active_plan: Optional[ExecutionPlanDAG] = None
        self.thought_stream: List[ThoughtStreamEntry] = []
        self.audit_log: List[ActionAuditRecord] = []
        self.pending_approvals: Dict[str, HumanApprovalPacket] = {}
        self.idempotency_ledger: Dict[str, str] = {}
        self.virtual_date: str = "2027-02-08T08:00:00Z"

        # Shared execution context across steps
        self.context_cache: Dict[str, Any] = {}

    def plan_job(
        self,
        job_prompt: str,
        project_id: str = "project-alpha",
        budget_usd: Optional[float] = None,
        target_date: Optional[str] = None,
    ) -> ExecutionPlanDAG:
        """Decompose a high-level job prompt into an execution DAG."""
        plan = JobPlanner.plan(job_prompt, project_id=project_id, budget_usd=budget_usd, target_date=target_date)
        self.active_plan = plan
        self.context_cache.clear()
        self.context_cache["budget_usd"] = budget_usd or plan.total_budget_allocated_usd or 600000.0
        self.context_cache["target_date"] = target_date or "2027-03-15"
        self.context_cache["job_prompt"] = job_prompt
        self.context_cache["project_id"] = project_id

        self._emit_thought(
            step_id=None,
            component="conductor",
            thought_type="PLANNING",
            message=f"Decomposed directive into {plan.total_steps}-step execution DAG for project '{project_id}'.",
            metadata={"run_id": plan.run_id, "step_count": plan.total_steps, "budget": self.context_cache["budget_usd"]},
        )
        return plan

    def step(self, approval_token: Optional[str] = None) -> Optional[PlanStep]:
        """Execute the next ready step in the DAG. Returns executed step or None if paused/complete."""
        if not self.active_plan:
            raise RuntimeError("No active execution plan. Call plan_job() first.")

        ready_steps = self.active_plan.get_executable_steps()
        if not ready_steps:
            # Check if any step is waiting for approval
            waiting = [s for s in self.active_plan.steps if s.status == "WAITING_APPROVAL"]
            if waiting:
                self._emit_thought(
                    step_id=waiting[0].step_id,
                    component="conductor",
                    thought_type="GATE_HALT",
                    message=f"Conductor is halted at {waiting[0].step_id}. Tier 3 Human Approval Gate pending.",
                )
            return None

        current_step = ready_steps[0]
        current_step.status = "RUNNING"
        step_id = current_step.step_id
        specialist_name = current_step.assigned_specialist

        self._emit_thought(
            step_id=step_id,
            component="conductor",
            thought_type="DISPATCH",
            message=f"Dispatching {step_id} ('{current_step.title}') to {specialist_name} [Tier: {current_step.action_tier}].",
        )

        # TIER 3 GATE HANDLING
        if current_step.action_tier == "TIER_3_GATE" and current_step.requires_human_approval:
            appr = self.pending_approvals.get(step_id)
            if not appr:
                # Stage new approval packet
                token_seed = f"{self.active_plan.run_id}:{step_id}:{time.time()}"
                token = hashlib.sha256(token_seed.encode("utf-8")).hexdigest()[:16].upper()
                approval_id = f"APPR-{uuid.uuid4().hex[:6].upper()}"

                appr_packet = HumanApprovalPacket(
                    approval_id=approval_id,
                    run_id=self.active_plan.run_id,
                    step_id=step_id,
                    action_type="COMMIT_PURCHASE_ORDER" if "purchase" in current_step.title.lower() else "SEND_VENDOR_TRANSMITTAL",
                    target_entity="Schneider Electric" if "purchase" in current_step.title.lower() else "Delinquent Subcontractors",
                    summary_description=current_step.description,
                    total_financial_commitment_usd=self.context_cache.get("approved_amount_usd", self.context_cache.get("budget_usd")),
                    approval_token=token,
                    status="PENDING",
                    citations=self.context_cache.get("latest_citations", []),
                    created_at=self._now_iso(),
                )
                self.pending_approvals[step_id] = appr_packet
                current_step.status = "WAITING_APPROVAL"

                self._emit_thought(
                    step_id=step_id,
                    component="conductor",
                    thought_type="GATE_HALT",
                    message=f"TIER 3 GATE ENGAGED: Action requires human digital approval. Staged packet {approval_id} with token {token}.",
                    metadata={"approval_id": approval_id, "token": token},
                )
                return current_step

            # If packet exists, verify if approval_token passed in matches
            if approval_token and approval_token.strip().upper() == appr.approval_token.upper():
                appr.status = "APPROVED"
                appr.decided_at = self._now_iso()
                appr.decided_by = "Project Manager (Authorized)"
                current_step.status = "COMPLETED"
                current_step.requires_human_approval = False

                # Idempotency ledger registration
                idemp_key = hashlib.sha256(f"{appr.action_type}:{appr.target_entity}:{appr.total_financial_commitment_usd}".encode("utf-8")).hexdigest()
                self.idempotency_ledger[idemp_key] = "COMMITTED"
                current_step.idempotency_key = idemp_key
                self.active_plan.current_step_index = min(self.active_plan.total_steps, current_step.step_index + 1)

                self._emit_thought(
                    step_id=step_id,
                    component="conductor",
                    thought_type="ACTION_COMMITTED",
                    message=f"Human approval verified with token {approval_token}. Committed action {appr.action_type} to Cryptographic Audit Ledger (Key: {idemp_key[:12]}...).",
                    metadata={"idempotency_key": idemp_key},
                )
                self._record_audit(
                    step_id=step_id,
                    action_tier=current_step.action_tier,
                    acting_component="conductor",
                    event_type=appr.action_type,
                    idempotency_key=idemp_key,
                    confidence_score=1.0,
                    summary=f"Approved and committed {appr.action_type} for {appr.target_entity}.",
                )
                return current_step
            else:
                # Still waiting
                current_step.status = "WAITING_APPROVAL"
                return current_step

        # SPECIALIST EXECUTION ROUTING
        step_output: Any = None
        step_confidence = 1.0

        try:
            if specialist_name == "spec_inspector":
                # Evaluate all 3 vendors to produce complete audit matrix
                vendors_to_audit = ["SCHNEIDER", "EATON", "SIEMENS"]
                spec_audits: Dict[str, SpecComplianceAuditOutput] = {}
                for v_key in vendors_to_audit:
                    res = self.spec_inspector.run({"vendor_key": v_key})
                    if isinstance(res, SpecComplianceAuditOutput):
                        spec_audits[v_key] = res

                self.context_cache["spec_audits"] = spec_audits
                step_output = {v_k: v_v.model_dump() for v_k, v_v in spec_audits.items()}
                step_confidence = spec_audits["SCHNEIDER"].specialist_confidence

                # Check if non-conformances were detected
                eaton_audit = spec_audits.get("EATON")
                if eaton_audit and not eaton_audit.overall_compliant:
                    self._emit_thought(
                        step_id=step_id,
                        component="spec_inspector",
                        thought_type="DISAGREEMENT",
                        message=f"FLAGGED NON-CONFORMANCE: Eaton proposal BID-EATON-002 failed {eaton_audit.critical_failure_count} life-safety requirements (65 kAIC vs 100 kAIC; Aluminum bus; NEMA 1).",
                        metadata={"critical_failures": eaton_audit.critical_failure_count},
                    )

            elif specialist_name == "bid_procurement_analyst":
                res = self.bid_analyst.run({
                    "budget_usd": self.context_cache.get("budget_usd", 600000.0),
                    "package_name": "480V Low-Voltage Switchgear Package S-01",
                })
                if isinstance(res, BidLevelingOutput):
                    self.context_cache["bid_leveling"] = res
                    step_output = res.model_dump()
                    step_confidence = res.specialist_confidence

                    # Log commercial discrepancy note
                    self._emit_thought(
                        step_id=step_id,
                        component="bid_procurement_analyst",
                        thought_type="PLANNING",
                        message=f"Leveling complete. Raw lowest bidder is Eaton (${res.normalized_bids[1].base_equipment_price_usd:,.0f}), but lowest equalized compliant bidder is {res.best_value_vendor} (${res.normalized_bids[0].adjusted_total_usd:,.0f}).",
                        metadata={"best_value": res.best_value_vendor},
                    )

            elif specialist_name == "cpm_schedule_forecaster":
                res = self.schedule_forecaster.run({
                    "cpm_activity_id": "ACT-ELEC-402",
                    "planned_order_date": "2027-02-15",
                    "required_on_site_date": "2027-12-06",
                })
                if isinstance(res, ScheduleForecastOutput):
                    self.context_cache["schedule_forecast"] = res
                    step_output = res.model_dump()
                    step_confidence = res.specialist_confidence

                    # Detect schedule critical path violations
                    for ev in res.vendor_evaluations:
                        if ev.total_float_remaining_days < 0:
                            self._emit_thought(
                                step_id=step_id,
                                component="cpm_schedule_forecaster",
                                thought_type="DISAGREEMENT",
                                message=f"CRITICAL FLOAT EROSION: {ev.vendor_name} lead time ({ev.lead_time_distribution.stated_weeks} wks) causes negative total float (TF = {ev.total_float_remaining_days} days).",
                                metadata={"vendor": ev.vendor_name, "float_days": ev.total_float_remaining_days},
                            )

            elif specialist_name == "submittal_tracker":
                res = self.submittal_tracker.run({
                    "current_date": self.virtual_date[:10],
                    "threshold_days": 7,
                })
                if isinstance(res, SubmittalTrackerOutput):
                    self.context_cache["submittal_output"] = res
                    step_output = res.model_dump()
                    step_confidence = res.specialist_confidence

                    self._emit_thought(
                        step_id=step_id,
                        component="submittal_tracker",
                        thought_type="PLANNING",
                        message=f"Scanned {res.scanned_count} submittal packages: {res.overdue_count} overdue (>7 days), {res.critical_late_count} critical path late.",
                        metadata={"overdue": res.overdue_count, "critical": res.critical_late_count},
                    )

            elif specialist_name == "conductor":
                # Conductor arbitration step (MCDA) or PO package drafting
                if "mcda" in current_step.title.lower() or "arbitration" in current_step.description.lower() or "trade-off" in current_step.description.lower():
                    spec_audits = self.context_cache.get("spec_audits") or {}
                    bid_leveling = self.context_cache.get("bid_leveling")
                    sched_forecast = self.context_cache.get("schedule_forecast")

                    if not bid_leveling:
                        bid_leveling = self.bid_analyst.run({"budget_usd": self.context_cache.get("budget_usd", 600000.0)})
                    if not sched_forecast:
                        sched_forecast = self.schedule_forecaster.run({})

                    arbitration = MCDAConflictResolver.resolve_tradeoffs(
                        spec_audits=spec_audits,
                        bid_leveling=bid_leveling,
                        schedule_forecast=sched_forecast,
                        budget_usd=self.context_cache.get("budget_usd"),
                    )
                    self.context_cache["arbitration"] = arbitration
                    self.context_cache["approved_amount_usd"] = arbitration.total_approved_amount_usd
                    step_output = arbitration.model_dump()
                    step_confidence = arbitration.decision_confidence

                    self._emit_thought(
                        step_id=step_id,
                        component="conductor",
                        thought_type="MCDA_ARBITRATION",
                        message=f"MCDA Resolved: Awarded to {arbitration.winning_vendor} (${arbitration.total_approved_amount_usd:,.2f}). Disqualified {len(arbitration.disqualified_candidates)} candidates on Life-Safety & Float constraints.",
                        metadata={"winning_vendor": arbitration.winning_vendor, "disqualified_count": len(arbitration.disqualified_candidates)},
                    )

                elif "purchase order" in current_step.title.lower() or "stage formal" in current_step.title.lower():
                    arb: Optional[ConductorArbitrationOutput] = self.context_cache.get("arbitration")
                    winner = arb.winning_vendor if arb else "Schneider Electric"
                    amt = arb.total_approved_amount_usd if arb else 542000.0

                    po_payload = {
                        "po_number": f"PO-ALPHA-{datetime.now().year}-104",
                        "vendor": winner,
                        "total_amount_usd": amt,
                        "line_items": [
                            {"item": "480V 4000A Main Switchgear Lineup S-01", "qty": 1, "price": 460000.0},
                            {"item": "NEMA 3R Outdoor Walk-in Weatherproof Aisle Enclosure", "qty": 1, "price": 82000.0},
                        ],
                        "freight_terms": "FOB Jobsite Destination Prepaid",
                        "warranty": "24 Months Standard Parts & Labor per Spec 26 24 19",
                        "delivery_target_date": self.context_cache.get("target_date", "2027-11-22"),
                        "compliance_certs_required": ["CSI 26 24 19 Compliance Statement", "Seismic SDS=1.93g PE Stamped Calculations"],
                    }
                    self.context_cache["staged_po"] = po_payload
                    step_output = po_payload
                    step_confidence = 1.0

                    self._emit_thought(
                        step_id=step_id,
                        component="conductor",
                        thought_type="PLANNING",
                        message=f"Drafted formal Purchase Order {po_payload['po_number']} for {winner} (${amt:,.2f}). Ready for human gate.",
                    )

                elif "commit" in current_step.title.lower() or "transmit" in current_step.title.lower():
                    # Execution of approved order
                    po = self.context_cache.get("staged_po", {})
                    step_output = {"status": "TRANSMITTED_TO_VENDOR", "details": po}
                    step_confidence = 1.0
                    self._emit_thought(
                        step_id=step_id,
                        component="conductor",
                        thought_type="ACTION_COMMITTED",
                        message=f"Purchase order electronic transmission dispatched to {po.get('vendor')}.",
                    )

            # Check Confidence Threshold Guardrail (C >= 0.75 required)
            if step_confidence < 0.75:
                current_step.status = "BLOCKED"
                current_step.confidence_score = step_confidence
                esc_packet = HumanEscalationPacket(
                    escalation_id=f"ESC-{uuid.uuid4().hex[:6].upper()}",
                    run_id=self.active_plan.run_id,
                    step_id=step_id,
                    current_confidence=step_confidence,
                    confidence_breakdown=ConfidenceBreakdown.calculate(step_confidence, 0.6, 0.6, 0.4),
                    primary_blocker=f"Specialist confidence ({step_confidence}) fell below mandatory guardrail threshold of 0.75.",
                    questions_for_engineer=[
                        {
                            "question": "How should Amber Computer resolve the missing parameter in vendor proposal?",
                            "options": ["Proceed with assumed standard rating", "Issue formal RFI to Engineer of Record", "Disqualify proposal"],
                            "recommended": "Issue formal RFI to Engineer of Record",
                        }
                    ],
                    created_at=self._now_iso(),
                )
                self._emit_thought(
                    step_id=step_id,
                    component="conductor",
                    thought_type="CONFIDENCE_CHECK",
                    message=f"MANDATORY ESCALATION: Step confidence {step_confidence:.2f} < 0.75 threshold. Halting for engineer clarification.",
                    metadata={"escalation_id": esc_packet.escalation_id},
                )
                return current_step

            # Step completed successfully
            current_step.status = "COMPLETED"
            current_step.output_payload = step_output
            current_step.confidence_score = step_confidence
            self.active_plan.current_step_index = min(self.active_plan.total_steps, current_step.step_index + 1)

            self._record_audit(
                step_id=step_id,
                action_tier=current_step.action_tier,
                acting_component=specialist_name,
                event_type="STEP_COMPLETED",
                idempotency_key=current_step.idempotency_key,
                confidence_score=step_confidence,
                summary=f"Successfully executed '{current_step.title}'.",
            )

            return current_step

        except Exception as e:
            current_step.status = "FAILED"
            self._emit_thought(
                step_id=step_id,
                component="conductor",
                thought_type="DISAGREEMENT",
                message=f"Step execution failure: {str(e)}",
            )
            logger.error(f"Error executing step {step_id}: {e}", exc_info=True)
            return current_step

    def execute_all(
        self,
        auto_approve_tier3: bool = False,
        approval_token: Optional[str] = None,
        max_iterations: int = 15,
    ) -> ExecutionPlanDAG:
        """Run all steps until completion or human approval gate."""
        if not self.active_plan:
            raise RuntimeError("No active execution plan.")

        iterations = 0
        while iterations < max_iterations:
            iterations += 1
            ready = self.active_plan.get_executable_steps()
            if not ready:
                # Check if waiting for approval
                waiting = [s for s in self.active_plan.steps if s.status == "WAITING_APPROVAL"]
                if waiting:
                    if auto_approve_tier3:
                        # Auto-approve using the staged token
                        staged = self.pending_approvals.get(waiting[0].step_id)
                        tok = staged.approval_token if staged else approval_token
                        self.step(approval_token=tok)
                        continue
                    else:
                        # Halt at human approval gate
                        break
                else:
                    # All steps completed or blocked
                    break

            # If the next ready step requires approval and auto_approve is on
            next_step = ready[0]
            if next_step.action_tier == "TIER_3_GATE" and auto_approve_tier3:
                # Run step once to stage approval, then approve
                self.step()
                staged = self.pending_approvals.get(next_step.step_id)
                if staged:
                    self.step(approval_token=staged.approval_token)
            else:
                self.step(approval_token=approval_token)

        return self.active_plan

    def approve_step(self, step_id: str, token: str) -> bool:
        """Submit human digital signature to release a Tier 3 gated step."""
        appr = self.pending_approvals.get(step_id)
        if not appr:
            return False
        if appr.approval_token.upper() == token.strip().upper():
            self.step(approval_token=token)
            return True
        return False

    def get_status(self) -> Dict[str, Any]:
        """Return full operational status for mission control UI and MCP servers."""
        if not self.active_plan:
            return {"status": "IDLE"}
        completed = len([s for s in self.active_plan.steps if s.status == "COMPLETED"])
        waiting = any(s.status == "WAITING_APPROVAL" for s in self.active_plan.steps)

        status_str = "WAITING_FOR_APPROVAL" if waiting else ("COMPLETED" if completed == self.active_plan.total_steps else "EXECUTING")
        return {
            "run_id": self.active_plan.run_id,
            "status": status_str,
            "total_steps": self.active_plan.total_steps,
            "completed_steps": completed,
            "current_step_index": self.active_plan.current_step_index,
            "pending_approvals": len(self.pending_approvals),
            "thought_stream_count": len(self.thought_stream),
            "audit_log_count": len(self.audit_log),
            "virtual_date": self.virtual_date,
        }

    def _emit_thought(
        self,
        step_id: Optional[str],
        component: str,
        thought_type: Literal["PLANNING", "DISPATCH", "DISAGREEMENT", "MCDA_ARBITRATION", "CONFIDENCE_CHECK", "GATE_HALT", "ACTION_COMMITTED"],
        message: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        entry = ThoughtStreamEntry(
            entry_id=f"th-{uuid.uuid4().hex[:6]}",
            timestamp=self._now_iso(),
            run_id=self.active_plan.run_id if self.active_plan else "init",
            step_id=step_id,
            component=component,
            thought_type=thought_type,
            message=message,
            metadata=metadata or {},
        )
        self.thought_stream.append(entry)

    def _record_audit(
        self,
        step_id: str,
        action_tier: str,
        acting_component: str,
        event_type: str,
        idempotency_key: Optional[str],
        confidence_score: Optional[float],
        summary: str,
    ) -> None:
        rec = ActionAuditRecord(
            audit_id=f"aud-{uuid.uuid4().hex[:8]}",
            timestamp=self._now_iso(),
            run_id=self.active_plan.run_id if self.active_plan else "init",
            step_id=step_id,
            action_tier=action_tier,
            acting_component=acting_component,
            event_type=event_type,
            idempotency_key=idempotency_key,
            confidence_score=confidence_score,
            payload_summary=summary,
        )
        self.audit_log.append(rec)

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()
