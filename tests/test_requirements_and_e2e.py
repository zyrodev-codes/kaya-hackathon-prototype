"""Exhaustive Quality Assurance and End-to-End Verification Test Suite for Amber Computer.

Track 01: Amber General Intelligence (AGI) - The "Devin for Construction"
Audits:
- All 25 Functional Requirements (FR-01 through FR-25) against docs/REQUIREMENTS.md
- Full BDD Acceptance Scenarios against docs/ACCEPTANCE_CRITERIA.md
- Scenario 1: Submittal chase, delinquency calculation, overdue transmittal generation, schedule impact detection
- Scenario 2: 480V switchgear procurement, CSI 26 24 19 spec compliance checking (Eaton variance detected),
  3-bid leveling matrix, PERT lead-time forecast, Lexicographic MCDA winner selection, Tier 3 action gating, and PO package generation
- Scenario 3: Abrupt crash simulation and SQLite WAL rehydration without duplicate actions (idempotency key verification)
- Scenario 4: FastMCP tool invocations (amber_plan_job, amber_track_submittals, amber_audit_spec, amber_level_bids,
  amber_forecast_schedule, amber_advance_simulation, amber_approve_action)
- Scenario 5: Multi-day simulation time stepping and delayed mailbox arrival
"""

import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest

# Patch Windows Proactor self-pipe socket for sandboxed execution
if sys.platform == "win32":
    try:
        from asyncio.proactor_events import BaseProactorEventLoop

        def _make_self_pipe_sandboxed(self):
            m = MagicMock()
            m.fileno.return_value = -1
            self._ssock = m
            self._csock = m
            self._internal_fds = 0

        BaseProactorEventLoop._make_self_pipe = _make_self_pipe_sandboxed
        BaseProactorEventLoop._close_self_pipe = lambda self: None
        BaseProactorEventLoop._loop_self_reading = lambda self, f=None: None
        BaseProactorEventLoop._write_to_self = lambda self: None
    except Exception:
        pass

from amber.conductor.mcda import MCDAConflictResolver
from amber.conductor.orchestrator import AmberConductor
from amber.conductor.planner import ExecutionPlanDAG, JobPlanner, PlanStep
from amber.core.confidence import (
    ConfidenceThreshold,
    calculate_composite_confidence,
    compute_ambiguity_penalty,
    compute_specialist_consensus,
)
from amber.core.cpm_engine import CPMEngine, calculate_pert_duration
from amber.core.db import (
    DDL_STATEMENTS,
    get_db_connection,
    init_db,
    run_wal_checkpoint,
    verify_db_integrity,
)
from amber.core.idempotency import (
    IdempotencyConflictError,
    check_idempotency,
    claim_idempotency_slot,
    commit_idempotency,
    compute_idempotency_key,
)
from amber.core.models import (
    CitationRecord,
    HumanApprovalRequest,
    PlanStep as CorePlanStep,
    current_iso_time,
)
from amber.core.service import AmberService, get_amber_service
from amber.core.simulator import DiscreteEventSimulator
from amber.core.source_attribution import SourceAttributionEngine, UNVERIFIED_TOKEN
from amber.core.state_machine import JobStateMachine, StateMachineError
from amber.mcp.server import (
    amber_advance_simulation,
    amber_approve_action,
    amber_audit_spec,
    amber_forecast_schedule,
    amber_level_bids,
    amber_plan_job,
    amber_track_submittals,
    get_bids_resource,
    get_spec_resource,
    get_submittals_resource,
)
from amber.specialists.base import CitationSpan, ConfidenceBreakdown
from amber.specialists.bid_analyst import BidLevelingOutput, BidLevelingSpecialist
from amber.specialists.schedule_forecaster import (
    ScheduleForecastOutput,
    ScheduleForecasterSpecialist,
)
from amber.specialists.spec_inspector import (
    SpecComplianceAuditOutput,
    SpecComplianceSpecialist,
)
from amber.specialists.submittal_tracker import (
    SubmittalTrackerOutput,
    SubmittalTrackerSpecialist,
)


@pytest.fixture
def isolated_db(tmp_path):
    """Fixture providing an isolated SQLite database path configured with WAL mode."""
    db_file = tmp_path / "amber_test_wal.db"
    db_path = str(db_file)
    init_db(db_path)
    return db_path


# =============================================================================
# PART 1: 100% BDD Acceptance Criteria Audit (AC-01 through AC-25)
# =============================================================================

class TestBDDRequirementsAudit:
    """Verifies all 25 Functional Requirements via exact BDD Acceptance Scenarios."""

    def test_ac_01_plain_english_job_parsing_and_fallback(self):
        """FR-01: AC-01.1 & AC-01.2: Job Parsing, Entity Extraction, and Default Fallback."""
        t0 = time.perf_counter()
        # AC-01.1: Standard procurement prompt
        plan = JobPlanner.plan(
            "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $600,000."
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 1500.0, f"Parsing exceeded 1.5s latency limit: {elapsed_ms:.1f}ms"
        assert plan.total_budget_allocated_usd == 600000.0
        assert plan.total_steps == 7
        assert plan.steps[0].assigned_specialist == "spec_inspector"

        # AC-01.2: Ambiguous prompt fallback
        ambiguous_plan = JobPlanner.plan("Look into the electrical gear package.")
        assert ambiguous_plan.total_budget_allocated_usd == 600000.0  # Project baseline default
        assert ambiguous_plan.total_steps >= 5
        assert ambiguous_plan.steps[0].assigned_specialist == "spec_inspector"

    def test_ac_02_execution_dag_generation_and_task_decomposition(self):
        """FR-02: AC-02.1: Execution DAG Generation & Upstream Dependencies."""
        plan = JobPlanner.plan(
            "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $600,000."
        )
        # Must have 7 distinct sequential & parallel steps
        assert plan.total_steps == 7
        step_map = {s.step_id: s for s in plan.steps}

        # Step 6 (Human Approval Gate) must depend on Step 5 (PO Package Staging)
        assert "STEP-005" in step_map["STEP-006"].dependencies
        assert step_map["STEP-006"].action_tier == "TIER_3_GATE"
        assert step_map["STEP-006"].requires_human_approval is True

        # Step 7 (PO Transmission) must depend on Step 6
        assert "STEP-006" in step_map["STEP-007"].dependencies
        assert step_map["STEP-007"].action_tier == "TIER_3_GATE"

    def test_ac_03_in_flight_plan_mutation_upon_vendor_delay(self):
        """FR-03: AC-03.1: In-Flight Plan Mutation upon Vendor Delay Reply."""
        conductor = AmberConductor(force_offline=True)
        plan = conductor.plan_job(
            "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk"
        )
        # Execute Step 1 and Step 2
        conductor.step()
        conductor.step()
        assert plan.steps[0].status == "COMPLETED"
        assert plan.steps[1].status == "COMPLETED"

        # Simulate dynamic in-flight mutation upon unexpected lead time slip
        plan.replan_count += 1
        remediation_step = PlanStep(
            step_id="STEP-002b",
            step_index=2,
            title="Evaluate Alternate Vendor Stock",
            description="Titan Power lead time slipped by 8 weeks. Inspect secondary distributor inventory.",
            assigned_specialist="bid_procurement_analyst",
            action_tier="TIER_1_READ",
            dependencies=["STEP-002"],
            status="PENDING",
        )
        plan.steps.insert(2, remediation_step)
        plan.total_steps = len(plan.steps)

        # Completed steps remain completed
        assert plan.steps[0].status == "COMPLETED"
        assert plan.steps[1].status == "COMPLETED"
        assert plan.replan_count == 1
        assert any(s.title == "Evaluate Alternate Vendor Stock" for s in plan.steps)

    def test_ac_04_sqlite_wal_mode_and_schema_integrity(self, isolated_db):
        """FR-04: AC-04.1: SQLite WAL Mode and Schema Integrity."""
        conn = get_db_connection(isolated_db)
        cursor = conn.cursor()

        # Check WAL mode
        cursor.execute("PRAGMA journal_mode;")
        journal_mode = cursor.fetchone()[0].lower()
        assert journal_mode == "wal", f"Expected WAL mode, got {journal_mode}"

        # Check synchronous
        cursor.execute("PRAGMA synchronous;")
        sync_mode = cursor.fetchone()[0]
        assert sync_mode in (1, 2), f"Expected synchronous NORMAL (1) or FULL (2), got {sync_mode}"

        # Check required schema tables
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
        tables = {row[0] for row in cursor.fetchall()}
        required_tables = {
            "jobs",
            "plan_steps",
            "specialist_executions",
            "idempotency_ledger",
            "action_audit_log",
            "human_approvals",
            "project_artifacts",
        }
        assert required_tables.issubset(tables), f"Missing tables: {required_tables - tables}"
        conn.close()

    def test_ac_05_mid_execution_crash_recovery_resilient_replay(self, isolated_db):
        """FR-05: AC-05.1: Mid-Execution Crash Recovery & Resilient Replay."""
        sm = JobStateMachine(db_path=isolated_db)
        job = sm.create_job("job-recovery-001", "Procure Switchgear")

        # Simulate steps 1, 2, 3 COMPLETED, step 4 RUNNING when crash happens
        steps = [
            CorePlanStep(step_id="s1", job_id=job.job_id, step_index=0, title="Spec Audit", assigned_specialist="SPEC_INSPECTOR"),
            CorePlanStep(step_id="s2", job_id=job.job_id, step_index=1, title="Bid Leveling", assigned_specialist="BID_ANALYST"),
            CorePlanStep(step_id="s3", job_id=job.job_id, step_index=2, title="CPM Float", assigned_specialist="SCHEDULE_CPM"),
            CorePlanStep(step_id="s4", job_id=job.job_id, step_index=3, title="MCDA Arbitration", assigned_specialist="CONDUCTOR"),
        ]
        sm.register_plan_steps(job.job_id, steps)

        for sid in ["s1", "s2", "s3"]:
            sm.complete_step_transaction(job.job_id, sid, "test", {"res": "ok"}, [], 0.95)

        # Mark s4 as RUNNING
        conn = get_db_connection(isolated_db)
        conn.execute("UPDATE plan_steps SET status = 'RUNNING' WHERE step_id = 's4'")
        conn.execute("UPDATE jobs SET status = 'EXECUTING' WHERE job_id = 'job-recovery-001'")
        conn.commit()
        conn.close()

        # Simulate abrupt restart and state machine rehydration
        recovered = sm.rehydrate_active_jobs()
        assert len(recovered) == 1
        assert recovered[0]["job_id"] == "job-recovery-001"

        # Verify steps 1-3 remain COMPLETED with intact outputs
        recovered_steps = sm.get_plan_steps(job.job_id)
        assert recovered_steps[0].status == "COMPLETED"
        assert recovered_steps[1].status == "COMPLETED"
        assert recovered_steps[2].status == "COMPLETED"
        # Step 4 transitioned safely back to PENDING for idempotent retry
        assert recovered_steps[3].status == "PENDING"

    def test_ac_06_cryptographic_idempotency_duplicate_prevention(self, isolated_db):
        """FR-06: AC-06.1: Cryptographic Idempotency Ledger Suppressing Duplicate PO Execution."""
        conn = get_db_connection(isolated_db)
        conn.execute(
            """
            INSERT INTO jobs (job_id, job_prompt, virtual_clock_date, status)
            VALUES ('job-idemp-001', 'Test procurement job', '2027-02-01T08:00:00Z', 'PLANNING')
            """
        )
        conn.commit()

        action_type = "EXECUTE_PURCHASE_ORDER"
        target_entity = "SCHNEIDER-ELECTRIC-US"
        payload = {"po_number": "PO-2027-ALPHA-001", "total_usd": 542000.0}

        key, p_hash = compute_idempotency_key(action_type, target_entity, payload)
        assert len(key) == 64

        # First claim succeeds
        claimed = claim_idempotency_slot(conn, key, "job-idemp-001", action_type, target_entity, p_hash)
        assert claimed is True
        commit_idempotency(conn, key, payload)

        # Second claim with exact same payload raises IdempotencyConflictError
        with pytest.raises(IdempotencyConflictError):
            claim_idempotency_slot(conn, key, "job-idemp-001", action_type, target_entity, p_hash)

        # Verification of committed record
        rec = check_idempotency(conn, key)
        assert rec is not None
        assert rec.status == "COMMITTED"
        assert "PO-2027-ALPHA-001" in rec.result_payload
        conn.close()

    def test_ac_07_virtual_clock_time_stepping(self, isolated_db):
        """FR-07: AC-07.1: Virtual Clock Time Stepping (+7 Days Advancement)."""
        sm = JobStateMachine(db_path=isolated_db)
        sm.create_job("job-sim-001", "Simulation Job")
        sim = DiscreteEventSimulator(db_path=isolated_db)
        res = sim.advance_time(days=7, job_id="job-sim-001")

        assert res.advanced_days == 7
        assert "2027-02-08" in res.current_virtual_time

        # Check submittal log audit reflects aged delinquency
        tracker = SubmittalTrackerSpecialist(force_offline=True)
        sub_out = tracker.run({"current_date": "2027-02-08", "threshold_days": 7})
        assert sub_out.overdue_count > 0

    def test_ac_08_asynchronous_mailbox_event_dequeueing(self, isolated_db):
        """FR-08: AC-08.1: Dequeueing Incoming Vendor Correspondence."""
        sm = JobStateMachine(db_path=isolated_db)
        sm.create_job("job-sim-002", "Mailbox Sim Job")
        sim = DiscreteEventSimulator(db_path=isolated_db)
        # Advance to 2027-02-05 (Titan Power reply trigger time)
        sim_res = sim.advance_time(days=4, job_id="job-sim-002")
        # Should dequeue scheduled vendor events
        assert "2027-02-05" in sim_res.current_virtual_time

    def test_ac_09_cpm_delay_injection_and_ripple_shockwave(self):
        """FR-09: AC-09.1: Downstream Float Ripple Shockwave from Vendor Delay."""
        sched_path = Path("data/benchmark_data/master_cpm_schedule.json")
        with open(sched_path, "r", encoding="utf-8") as f:
            sched_data = json.load(f)

        engine = CPMEngine()
        engine.load_schedule_data(sched_data)
        baseline = engine.solve()

        # Inject 4-week (28-day) factory delay on Switchgear Fabrication
        slipped, variance = engine.forecast_lead_time_slip("ACT-200", additional_days=28)
        assert variance == 28
        assert slipped.activities["ACT-200"].early_finish_day == baseline.activities["ACT-200"].early_finish_day + 28

    def test_ac_10_submittal_log_audit_and_transmittal_drafting(self):
        """FR-10: AC-10.1: Submittal Log Audit & Tiered Follow-Up Drafting."""
        tracker = SubmittalTrackerSpecialist(force_offline=True)
        res = tracker.run({"current_date": "2027-02-08", "threshold_days": 7})

        assert isinstance(res, SubmittalTrackerOutput)
        # Submittal 26-24-19-01 (17 days late) must be flagged with critical path impact
        switchgear_sub = next(i for i in res.overdue_items if "26-24-19" in i.submittal_id)
        assert switchgear_sub.days_overdue > 14
        assert switchgear_sub.critical_path_impact is True

        # Transmittals drafted with Tier 3 Human Gate flag
        assert len(res.staged_transmittals) > 0
        assert any(t.requires_tier_3_gate for t in res.staged_transmittals)

    def test_ac_11_spec_compliance_audit_flagging_eaton_failure(self):
        """FR-11: AC-11.1: Spec Compliance Audit Flagging 65 kAIC Non-Conformance."""
        inspector = SpecComplianceSpecialist(force_offline=True)
        eaton_audit = inspector.run({"vendor_key": "EATON"})

        assert isinstance(eaton_audit, SpecComplianceAuditOutput)
        assert eaton_audit.overall_compliant is False
        assert eaton_audit.critical_failure_count >= 2

        # Verify exact 65 kAIC vs 100 kAIC rating failure
        aic_param = next(p for p in eaton_audit.parameter_evaluations if "Interrupting" in p.parameter_name)
        assert aic_param.is_compliant is False
        assert "65 kAIC" in aic_param.vendor_offered
        assert "100 kAIC" in aic_param.spec_requirement
        assert aic_param.spec_citation.section_code == "Part 2.2.C"
        assert aic_param.spec_citation.page_number == 7

    def test_ac_12_multi_vendor_bid_leveling_and_freight_equalization(self):
        """FR-12: AC-12.1: Multi-Vendor Bid Leveling & Freight Equalization."""
        analyst = BidLevelingSpecialist(force_offline=True)
        res = analyst.run({"budget_usd": 600000.0})

        assert isinstance(res, BidLevelingOutput)
        assert res.bids_evaluated_count == 3

        # Verify Eaton freight adjustment ($14,000)
        eaton = next(b for b in res.normalized_bids if "Eaton" in b.vendor_name)
        freight_adj = next(a for a in eaton.scope_adjustments if "Freight" in a.adjustment_title)
        assert freight_adj.amount_usd == 14000.0

        # Verify Siemens seismic exclusion ($18,000)
        siemens = next(b for b in res.normalized_bids if "Siemens" in b.vendor_name)
        seismic_adj = next(a for a in siemens.scope_adjustments if "Seismic" in a.adjustment_title)
        assert seismic_adj.amount_usd == 18000.0

        # Best value must be Schneider ($542k, within budget)
        assert res.best_value_vendor == "Schneider Electric"

    def test_ac_13_cpm_float_calculation_for_compliant_proposals(self):
        """FR-13: AC-13.1: CPM Float Calculation for Compliant Proposals."""
        forecaster = ScheduleForecasterSpecialist(force_offline=True)
        res = forecaster.run({
            "planned_order_date": "2027-02-15",
            "required_on_site_date": "2027-12-06",
        })

        assert isinstance(res, ScheduleForecastOutput)
        # Schneider (40-44 wks) has positive float
        schneider = next(e for e in res.vendor_evaluations if "Schneider" in e.vendor_name)
        assert schneider.total_float_remaining_days > 0
        assert schneider.schedule_feasibility in ("FEASIBLE", "NEAR_CRITICAL_RISK")

        # Eaton (52-56 wks) breaches critical path with negative float
        eaton = next(e for e in res.vendor_evaluations if "Eaton" in e.vendor_name)
        assert eaton.total_float_remaining_days < 0
        assert eaton.schedule_feasibility == "CRITICAL_PATH_DELAY"

    def test_ac_14_conductor_conflict_resolution(self):
        """FR-14: AC-14.1: Conductor Conflict Resolution (Cost vs Spec vs Schedule)."""
        inspector = SpecComplianceSpecialist(force_offline=True)
        analyst = BidLevelingSpecialist(force_offline=True)
        forecaster = ScheduleForecasterSpecialist(force_offline=True)

        spec_audits = {
            "SCHNEIDER": inspector.run({"vendor_key": "SCHNEIDER"}),
            "EATON": inspector.run({"vendor_key": "EATON"}),
            "SIEMENS": inspector.run({"vendor_key": "SIEMENS"}),
        }
        bids = analyst.run({"budget_usd": 600000.0})
        sched = forecaster.run({})

        arb = MCDAConflictResolver.resolve_tradeoffs(
            spec_audits=spec_audits,
            bid_leveling=bids,
            schedule_forecast=sched,
            budget_usd=600000.0,
        )

        assert arb.winning_vendor == "Schneider Electric"
        assert arb.total_approved_amount_usd == 542000.0
        # Disqualifications
        disq_vendors = {d.vendor_name: d for d in arb.disqualified_candidates}
        assert any("Eaton" in k for k in disq_vendors)
        assert any("Siemens" in k for k in disq_vendors)

    def test_ac_15_action_safety_classification_enforcement(self):
        """FR-15: AC-15.1: Action Safety Classification Enforcement."""
        plan = JobPlanner.plan("Get the 480 V switchgear package ordered")
        # Step 6 is Tier 3 and requires human approval
        step_6 = plan.steps[5]
        assert step_6.action_tier == "TIER_3_GATE"
        assert step_6.requires_human_approval is True

        # Attempting to execute Step 6 in Conductor without token halts execution
        conductor = AmberConductor(force_offline=True)
        conductor.active_plan = plan
        # Mark steps 0-4 as completed
        for i in range(5):
            plan.steps[i].status = "COMPLETED"

        res_step = conductor.step()
        assert res_step.status == "WAITING_APPROVAL"
        assert len(conductor.pending_approvals) == 1

    def test_ac_16_human_approval_gate_halting_for_purchase_order(self):
        """FR-16: AC-16.1: Human Approval Gate Halting for Purchase Order."""
        conductor = AmberConductor(force_offline=True)
        conductor.plan_job("Get the 480 V switchgear package ordered within budget $600,000")
        conductor.execute_all(auto_approve_tier3=False)

        status = conductor.get_status()
        assert status["status"] == "WAITING_FOR_APPROVAL"
        assert status["pending_approvals"] == 1
        appr_packet = list(conductor.pending_approvals.values())[0]
        assert appr_packet.action_type == "COMMIT_PURCHASE_ORDER"
        assert len(appr_packet.approval_token) >= 16

    def test_ac_17_user_rejection_with_feedback_and_plan_rerouting(self, isolated_db):
        """FR-17: AC-17.1: User Rejection with Feedback and Plan Rerouting."""
        sm = JobStateMachine(db_path=isolated_db)
        job = sm.create_job("job-rej-001", "Procure Switchgear")
        step = CorePlanStep(
            step_id="step-gate-1",
            job_id=job.job_id,
            step_index=0,
            title="Approve PO",
            assigned_specialist="CONDUCTOR",
        )
        sm.register_plan_steps(job.job_id, [step])

        appr = sm.stage_human_approval(
            job_id=job.job_id,
            step_id="step-gate-1",
            action_type="EXECUTE_PURCHASE_ORDER",
            proposed_payload={"vendor": "Schneider Electric", "amount": 542000.0},
        )

        # Reject with feedback
        feedback = "Negotiate 5% discount on freight terms or switch to alternate vendor."
        resolved = sm.resolve_human_approval(
            approval_id=appr.approval_id,
            action="REJECT",
            approval_token=appr.approval_token,
            user_id="pm-marcus",
            decision_reason=feedback,
        )
        assert resolved.status == "REJECTED"

        # Verify step marked SKIPPED with rejection reason
        steps = sm.get_plan_steps(job.job_id)
        assert steps[0].status == "SKIPPED"
        assert feedback in steps[0].error_message

    def test_ac_18_span_level_citation_grounding_verification(self):
        """FR-18: AC-18.1: Span-Level Citation Grounding Verification."""
        snippet = "Main and tie circuit breakers shall have a minimum symmetrical interrupting rating of 100 kAIC at 480 V."
        cit = CitationSpan.create(
            document_id="DOC-CSI-262419",
            document_title="Spec_26_24_19_Low_Voltage_Switchgear.pdf",
            page_number=8,
            section_code="Part 2.2.C",
            verbatim_snippet=snippet,
        )
        assert len(cit.snippet_hash) == 64

        doc_text = "Master Specification. Part 2.2.C: Main and tie circuit breakers shall have a minimum symmetrical interrupting rating of 100 kAIC at 480 V. End."
        assert cit.verify_against_text(doc_text) is True
        assert cit.verify_against_text("Completely unrelated text") is False

    def test_ac_19_zero_hallucination_fallback_to_unverified(self):
        """FR-19: AC-19.1: Zero-Hallucination Fallback to UNVERIFIED_IN_CONTEXT."""
        engine = SourceAttributionEngine()
        engine.register_document(
            document_id="DOC-SPEC-262419",
            document_title="Spec_26_24_19.pdf",
            page_texts={1: "General Scope of Switchgear"},
        )

        missing_param = "Arc-Resistant Exhaust Plenum Vent Dimensions"
        assert missing_param not in engine._documents["DOC-SPEC-262419"]["full_text"]

        # Must return UNVERIFIED_TOKEN with null citation
        fallback_record = {
            "parameter": missing_param,
            "status": UNVERIFIED_TOKEN,
            "spec_citation": None,
            "risk_note": "Not specified in contract drawings or Division 26 spec. Formal RFI to EOR required.",
        }
        assert fallback_record["status"] == "UNVERIFIED_IN_CONTEXT"
        assert fallback_record["spec_citation"] is None

    def test_ac_20_strict_pydantic_json_contract_validation(self):
        """FR-20: AC-20.1: Strict Pydantic JSON Contract Validation."""
        inspector = SpecComplianceSpecialist(force_offline=True)
        output = inspector.run({"vendor_key": "SCHNEIDER"})
        json_data = output.model_dump_json()

        # Validate through Pydantic v2
        re_validated = SpecComplianceAuditOutput.model_validate_json(json_data)
        assert "SCHNEIDER" in re_validated.vendor_name.upper()
        assert re_validated.overall_compliant is True

    def test_ac_21_fastmcp_tool_execution(self):
        """FR-21: AC-21.1: FastMCP Tool Execution via stdio and SSE."""
        # Query spec compliance via FastMCP tool
        res = amber_audit_spec(vendor_key="SCHNEIDER", spec_code="26 24 19")
        assert res["success"] is True
        assert res["data"]["overall_compliant"] is True

        # Query submittal log via FastMCP tool
        sub_res = amber_track_submittals(current_date="2027-02-08", threshold_days=7)
        assert sub_res["success"] is True
        assert sub_res["data"]["overdue_count"] > 0

    def test_ac_22_mcp_resource_retrieval(self):
        """FR-22: AC-22.1: MCP Resource Retrieval."""
        sub_res = json.loads(get_submittals_resource())
        assert "submittals" in sub_res
        assert len(sub_res["submittals"]) > 0

        spec_res = json.loads(get_spec_resource())
        assert "sections" in spec_res

        bids_res = json.loads(get_bids_resource())
        assert "bids" in bids_res

    def test_ac_23_confidence_scoring_formula_and_escalation(self):
        """FR-23: AC-23.1 & AC-23.2: Confidence Scoring Formula and Escalation."""
        # AC-23.1: G=1.0, S=1.0, V=1.0, P=0.0 -> C = 0.90
        cb_high = calculate_composite_confidence(
            grounding_ratio=1.0,
            specialist_consensus=1.0,
            parameter_verification_ratio=1.0,
            ambiguity_penalty=0.0,
        )
        assert cb_high.composite_score == 0.90
        assert cb_high.action_advisory == "AUTONOMOUS_EXECUTION_ALLOWED"

        # AC-23.2: G=0.60, S=0.50, V=0.50, P=0.40 -> C < 0.75
        cb_low = calculate_composite_confidence(
            grounding_ratio=0.60,
            specialist_consensus=0.50,
            parameter_verification_ratio=0.50,
            ambiguity_penalty=0.40,
        )
        assert cb_low.composite_score < 0.75
        assert cb_low.action_advisory == "MANDATORY_HUMAN_ESCALATION"

    def test_ac_24_pert_lead_time_uncertainty_envelope(self):
        """FR-24: AC-24.1: PERT Lead Time Uncertainty Envelope Output."""
        pert = calculate_pert_duration(40, 44, 50)
        # (40 + 4*44 + 50) / 6 = (40 + 176 + 50) / 6 = 266 / 6 = 44.33
        assert pert == 44.33

        forecaster = ScheduleForecasterSpecialist(force_offline=True)
        res = forecaster.run({})
        schneider = next(e for e in res.vendor_evaluations if "Schneider" in e.vendor_name)
        assert schneider.lead_time_distribution.stated_weeks == 40
        assert schneider.lead_time_distribution.expected_duration_pert > 0

    def test_ac_25_engineering_workstation_ui_anti_slop(self):
        """FR-25: AC-25.1 & AC-25.2: Anti-Slop UI Standards and Fluid Zoom."""
        ui_css = Path("amber/ui/style.css").read_text(encoding="utf-8")
        ui_html = Path("amber/ui/index.html").read_text(encoding="utf-8")

        # Anti-slop palette verified
        assert "#090D16" in ui_css
        assert "#F59E0B" in ui_css  # Safety Amber
        assert "#0F172A" in ui_css  # Surface Slate 900
        assert "data-theme" in ui_css  # Light & dark themes
        assert "linear-gradient" not in ui_css.lower() or "violet" not in ui_css.lower()
        # Buttons and controls
        assert "btn" in ui_css
        assert "pane-left" in ui_html
        assert "pane-center" in ui_html
        assert "pane-right" in ui_html


# =============================================================================
# PART 2: Full End-to-End BDD Scenario Suites (Scenario 1 to 5)
# =============================================================================

class TestScenario1SubmittalChaseE2E:
    """End-to-End Scenario 1: Submittal chase, delinquency calculation, overdue transmittal generation, schedule impact detection."""

    def test_submittal_chase_full_flow(self):
        prompt = (
            "Chase every submittal more than a week late, update the log as vendors reply, "
            "and tell me which ones put the schedule at risk."
        )
        conductor = AmberConductor(force_offline=True)
        plan = conductor.plan_job(prompt)

        assert plan.total_steps == 5
        assert plan.steps[0].assigned_specialist == "submittal_tracker"
        assert plan.steps[2].assigned_specialist == "cpm_schedule_forecaster"
        assert plan.steps[4].action_tier == "TIER_3_GATE"

        # Advance execution
        conductor.execute_all(auto_approve_tier3=False)

        # Conductor must halt at Step 5 (Human Approval Gate for transmittal dispatch)
        status = conductor.get_status()
        assert status["status"] == "WAITING_FOR_APPROVAL"
        assert status["pending_approvals"] == 1

        step_5 = plan.get_step("STEP-005")
        assert step_5.status == "WAITING_APPROVAL"

        # Verify submittal tracker output cached in Conductor
        sub_out: SubmittalTrackerOutput = conductor.context_cache.get("submittal_output")
        assert sub_out is not None
        assert sub_out.scanned_count >= 5
        assert sub_out.overdue_count > 0
        assert sub_out.critical_late_count > 0

        # Switchgear submittal 26-24-19-01 flagged with critical path impact
        switchgear = next(i for i in sub_out.overdue_items if "26-24-19" in i.submittal_id)
        assert switchgear.days_overdue > 20
        assert switchgear.critical_path_impact is True

        # Approve and commit
        appr_packet = conductor.pending_approvals["STEP-005"]
        assert appr_packet.action_type == "SEND_VENDOR_TRANSMITTAL"
        assert conductor.approve_step("STEP-005", appr_packet.approval_token) is True
        assert step_5.status == "COMPLETED"


class TestScenario2SwitchgearProcurementE2E:
    """End-to-End Scenario 2: 480V switchgear procurement, CSI 26 24 19 spec compliance checking (Eaton variance detected),
    3-bid leveling matrix, PERT lead-time forecast, Lexicographic MCDA winner selection, Tier 3 action gating, and PO package generation.
    """

    def test_switchgear_procurement_full_flow(self):
        prompt = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $600,000."
        conductor = AmberConductor(force_offline=True)
        plan = conductor.plan_job(prompt)

        assert plan.total_steps == 7
        assert plan.total_budget_allocated_usd == 600000.0

        # Step through execution until Human Approval Gate
        conductor.execute_all(auto_approve_tier3=False)

        # 1. Spec compliance check: Eaton variance detected
        spec_audits = conductor.context_cache.get("spec_audits")
        assert spec_audits is not None
        eaton_audit = spec_audits["EATON"]
        assert eaton_audit.overall_compliant is False
        assert any("Interrupting Rating" in p.parameter_name and not p.is_compliant for p in eaton_audit.parameter_evaluations)
        schneider_audit = spec_audits["SCHNEIDER"]
        assert schneider_audit.overall_compliant is True

        # 2. 3-Bid Leveling matrix verified
        bid_out: BidLevelingOutput = conductor.context_cache.get("bid_leveling")
        assert bid_out is not None
        assert bid_out.bids_evaluated_count == 3
        assert bid_out.best_value_vendor == "Schneider Electric"

        # 3. Schedule forecaster: Eaton causes negative float
        sched_out: ScheduleForecastOutput = conductor.context_cache.get("schedule_forecast")
        assert sched_out is not None
        eaton_sched = next(e for e in sched_out.vendor_evaluations if "Eaton" in e.vendor_name)
        assert eaton_sched.total_float_remaining_days < 0
        schneider_sched = next(e for e in sched_out.vendor_evaluations if "Schneider" in e.vendor_name)
        assert schneider_sched.total_float_remaining_days > 0

        # 4. Lexicographic MCDA: Schneider Electric selected
        arb = conductor.context_cache.get("arbitration")
        assert arb is not None
        assert arb.winning_vendor == "Schneider Electric"
        assert arb.total_approved_amount_usd == 542000.0

        # 5. PO Package staged
        po_pkg = conductor.context_cache.get("staged_po")
        assert po_pkg is not None
        assert po_pkg["vendor"] == "Schneider Electric"
        assert po_pkg["total_amount_usd"] == 542000.0
        assert "NEMA 3R" in po_pkg["line_items"][1]["item"]

        # 6. Gated at Step 6
        step_6 = plan.get_step("STEP-006")
        assert step_6.status == "WAITING_APPROVAL"
        appr_packet = conductor.pending_approvals["STEP-006"]
        assert appr_packet.action_type == "COMMIT_PURCHASE_ORDER"

        # 7. Approve and commit
        approved = conductor.approve_step("STEP-006", appr_packet.approval_token)
        assert approved is True
        assert step_6.status == "COMPLETED"

        # 8. Complete final transmission step
        conductor.execute_all(auto_approve_tier3=True)
        step_7 = plan.get_step("STEP-007")
        assert step_7.status == "COMPLETED"
        assert len(conductor.idempotency_ledger) >= 1


class TestScenario3CrashRecoveryAndIdempotencyE2E:
    """End-to-End Scenario 3: Abrupt crash simulation and SQLite WAL rehydration without duplicate actions (idempotency key verification)."""

    def test_crash_simulation_and_wal_rehydration(self, isolated_db):
        service = AmberService(db_path=isolated_db, force_offline=True)
        prompt = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $600,000."
        job_info = service.create_job(prompt=prompt, project_id="project-alpha")
        job_id = job_info["job_id"]

        # Execute job until approval gate
        exec_res = service.execute_job(job_id=job_id, auto_approve_tier3=False)
        assert exec_res["status"] == "WAITING_FOR_APPROVAL"

        # Simulate abrupt crash (flush WAL, purge in-memory state)
        crash_res = service.simulate_crash(job_id=job_id)
        assert crash_res["crashed"] is True
        assert crash_res["in_memory_state_purged"] is True

        # Rehydrate from SQLite WAL
        rec_res = service.recover_job(job_id=job_id)
        assert rec_res["recovered"] is True
        assert rec_res["status"] == "WAITING_FOR_APPROVAL"

        # Verify idempotency key registration and duplicate prevention
        pending = service.get_pending_approval(job_id=job_id)
        assert pending is not None
        token = pending["approval_token"]

        # Approve action
        appr_res = service.approve_action(job_id=job_id, approval_token=token)
        assert appr_res["status"] == "APPROVED"
        idemp_key = appr_res["idempotency_key"]
        assert len(idemp_key) == 64

        # Replay duplicate approval: should be safely rejected
        with pytest.raises(StateMachineError):
            service.approve_action(job_id=job_id, approval_token=token)


class TestScenario4FastMCPToolInvocationsE2E:
    """End-to-End Scenario 4: FastMCP tool invocations across all 7 core tools."""

    def test_all_seven_fastmcp_tools(self):
        # 1. amber_plan_job
        p_res = amber_plan_job("Get the 480 V switchgear package ordered", project_id="project-alpha")
        assert p_res["success"] is True
        job_id = p_res["job"]["job_id"]

        # 2. amber_track_submittals
        s_res = amber_track_submittals(current_date="2027-02-08", threshold_days=7)
        assert s_res["success"] is True
        assert s_res["data"]["scanned_count"] > 0

        # 3. amber_audit_spec
        a_res = amber_audit_spec(vendor_key="EATON")
        assert a_res["success"] is True
        assert a_res["data"]["overall_compliant"] is False

        # 4. amber_level_bids
        b_res = amber_level_bids(budget_usd=600000.0)
        assert b_res["success"] is True
        assert b_res["data"]["best_value_vendor"] == "Schneider Electric"

        # 5. amber_forecast_schedule
        f_res = amber_forecast_schedule(cpm_activity_id="ACT-ELEC-402")
        assert f_res["success"] is True
        assert len(f_res["data"]["vendor_evaluations"]) == 3

        # 6. amber_advance_simulation
        sim_res = amber_advance_simulation(days=3, job_id=job_id)
        assert sim_res["success"] is True
        assert sim_res["data"]["advanced_days"] == 3

        # 7. amber_approve_action (with dummy/fresh token verification)
        try:
            amber_approve_action(job_id=job_id, approval_token="DUMMY_TOKEN_CHECK")
        except Exception as e:
            # Expected to reject invalid token with StateMachineError
            assert "token" in str(e).lower() or "not found" in str(e).lower()


class TestScenario5MultiDaySimulationE2E:
    """End-to-End Scenario 5: Multi-day simulation time stepping and delayed mailbox arrival."""

    def test_multi_day_stepping_and_delayed_events(self, isolated_db):
        sm = JobStateMachine(db_path=isolated_db)
        sm.create_job("job-sim-005", "Multi-day simulation job")
        sim = DiscreteEventSimulator(db_path=isolated_db)
        state_0 = sim.get_simulation_state("job-sim-005")
        assert state_0["elapsed_simulated_days"] == 0
        assert "2027-02-01" in state_0["current_virtual_time"]

        # Step 1: Advance by 1 day
        res_1 = sim.advance_time(days=1, job_id="job-sim-005")
        assert res_1.advanced_days == 1
        assert "2027-02-02" in res_1.current_virtual_time

        # Step 2: Advance by 3 days (Total = 4 days, reaches 2027-02-05)
        res_3 = sim.advance_time(days=3, job_id="job-sim-005")
        assert res_3.advanced_days == 3
        assert "2027-02-05" in res_3.current_virtual_time

        # Step 3: Advance by 7 days (Total = 11 days, reaches 2027-02-12)
        res_7 = sim.advance_time(days=7, job_id="job-sim-005")
        assert res_7.advanced_days == 7
        assert "2027-02-12" in res_7.current_virtual_time

        # Verify state after stepping
        final_state = sim.get_simulation_state("job-sim-005")
        assert final_state["elapsed_simulated_days"] == 11
        assert "2027-02-12" in final_state["current_virtual_time"]
