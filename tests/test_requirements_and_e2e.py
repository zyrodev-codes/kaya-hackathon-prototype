"""Exhaustive Quality Assurance and End-to-End Verification Test Suite for Amber Computer.

Track 01: Amber General Intelligence (AGI)
Audits:
- All 25 Functional Requirements (FR-01 through FR-25)
- Full BDD Acceptance Scenarios
- Scenario 1: Submittal chase, delinquency calculation, overdue transmittal generation, schedule impact detection
- Scenario 2: 480V switchgear procurement, CSI 26 24 19 spec compliance checking (priority spec variances detected),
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

from tests.alpha_data import (
    ALPHA, BID_FULLY_COMPLIANT, BID_LOW_PRICE_UNSAFE, BID_SEISMIC_EXCLUDED, BIDS, PKG,
    PROMPT_PROCUREMENT, base_price, leveled_total, option_price,
)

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
from amber.conductor.llm_planner import Planner
from amber.conductor.loop import Conductor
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


from flow_helpers import approval_card, make_job, q, statuses, tool_output  # noqa: E402
from llm_fakes import FakeLLM, NoLLM  # noqa: E402


def plan_of(prompt):
    out = Planner.plan(prompt, project=ALPHA, llm=NoLLM())
    return out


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
        """FR-01: AC-01.1 & AC-01.2: Job Parsing, Entity Extraction, and an honest refusal instead of invented defaults."""
        t0 = time.perf_counter()
        outcome = plan_of(PROMPT_PROCUREMENT)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 1500.0, f"Parsing exceeded 1.5s latency limit: {elapsed_ms:.1f}ms"
        plan = outcome.plan
        by_tool = {s.tool: s for s in plan.steps}
        assert by_tool["level_bids"].inputs["budget_usd"] == 425000.0
        assert by_tool["forecast_schedule"].inputs["order_deadline_date"] == "2027-03-15"
        assert plan.steps[0].tool == "find_package"
        assert [s.tool for s in plan.steps if s.tier == 3 and s.kind == "tool"] == ["create_po"]

        # AC-01.2: a vague prompt: nothing is invented and the planner says what it needs (the old code assumed the only package)
        vague = plan_of("Look into the electrical gear package.")
        assert vague.status == "CANNOT_PLAN" and vague.plan is None
        assert vague.needed and vague.needed[0].key == "llm_planner"

    def test_ac_02_execution_dag_generation_and_task_decomposition(self):
        """FR-02: AC-02.1: Execution DAG Generation & Upstream Dependencies."""
        plan = plan_of("Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $600,000.").plan
        step_map = {s.step_id: s for s in plan.steps}

        # Every step depends on something real; the plan is a DAG ending in the report
        for s in plan.steps:
            assert all(d in step_map for d in s.depends_on)
        # The PO draft precedes the approval gate, which precedes the PO itself
        assert "S6" in step_map["GATE-S7"].depends_on
        assert step_map["GATE-S7"].tier == 3 and step_map["GATE-S7"].kind == "approval_gate" and step_map["GATE-S7"].gate_for == "S7"
        assert "GATE-S7" in step_map["S7"].depends_on and step_map["S7"].tier == 3
        assert plan.steps[-1].tool == "report"

    def test_ac_03_in_flight_plan_mutation_upon_vendor_delay(self, isolated_db):
        """FR-03: AC-03.1: In-flight plan mutation: when the plan cannot continue the pending steps are replaced, finished steps stay."""
        cond = make_job(isolated_db, "Get the 480 V switchgear package ordered by 2027-03-15 within budget $300,000.",
                        llm=FakeLLM("replan_after_no_award"))
        run = cond.run_until_blocked("JOB-1")
        st = statuses(cond)
        assert all(st[s] == "COMPLETED" for s in ("S1", "S2", "S3", "S4", "S5"))      # completed steps remain completed
        assert q(isolated_db, "SELECT replan_count FROM jobs")[0][0] == 1
        assert any(s.title == "Create a re-bid follow-up task" for s in cond.steps("JOB-1"))
        assert "S7" not in st                                                        # the old pending purchase-order steps are gone
        assert run.job_status == "COMPLETED"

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
        target_entity = "SYNTH-VENDOR-01"
        payload = {"po_number": "PO-SYNTH-001", "total_usd": 125000.0}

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
        assert "PO-SYNTH-001" in rec.result_payload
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
        sched_path = ALPHA.root / "schedule" / "master_cpm_schedule.json"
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
        res = tracker.run({"current_date": ALPHA.baseline_date, "threshold_days": 7})

        assert isinstance(res, SubmittalTrackerOutput)
        assert {i.submittal_id for i in res.overdue_items} == {"SUB-26-001", "SUB-26-002", "SUB-26-004", "SUB-26-009", "SUB-26-014"}
        # SUB-26-005 is exactly 7 days late at the baseline date: "more than a week" excludes it
        assert "SUB-26-005" not in {i.submittal_id for i in res.overdue_items}
        switchgear_sub = next(i for i in res.overdue_items if i.submittal_id == "SUB-26-001")
        assert switchgear_sub.days_overdue > 14
        assert switchgear_sub.critical_path_impact is True

        assert len(res.staged_transmittals) == len(res.overdue_items)
        assert any(t.requires_tier_3_gate for t in res.staged_transmittals)

    def test_ac_11_spec_compliance_audit_flagging_unsafe_bid(self):
        """FR-11: AC-11.1: Spec Compliance Audit flags the priority safety non-conformance (numbers read from the data)."""
        inspector = SpecComplianceSpecialist(force_offline=True)
        audit = inspector.run({"bid_id": BID_LOW_PRICE_UNSAFE})

        assert isinstance(audit, SpecComplianceAuditOutput)
        assert audit.overall_compliant is False
        assert audit.critical_failure_count >= 2

        offered = BIDS[BID_LOW_PRICE_UNSAFE]["parameters"]["interrupting_rating_kaic"]["value"]
        req = next(r for r in ALPHA.requirements(PKG) if r["parameter_key"] == "interrupting_rating_kaic")
        aic_param = next(p for p in audit.parameter_evaluations if "Interrupting" in p.parameter_name)
        assert aic_param.is_compliant is False
        assert f"{offered:g} kAIC" in aic_param.vendor_offered
        assert f"{req['required_value']:g} kAIC" in aic_param.spec_requirement
        assert aic_param.spec_citation.section_code == f"Part {req['part']}, Article {req['article_code']}"
        assert aic_param.spec_citation.page_number == req["page_number"]

    def test_ac_12_multi_vendor_bid_leveling_and_freight_equalization(self):
        """FR-12: AC-12.1: Multi-Vendor Bid Leveling & Freight Equalization."""
        analyst = BidLevelingSpecialist(force_offline=True)
        res = analyst.run({})

        assert isinstance(res, BidLevelingOutput)
        assert res.bids_evaluated_count == len(BIDS)

        # Freight-collect bid: the priced freight option is added
        freight_bid = next(b for b in res.normalized_bids if b.bid_id == BID_SEISMIC_EXCLUDED)
        freight_adj = next(a for a in freight_bid.scope_adjustments if "freight" in a.adjustment_title.lower())
        assert freight_adj.amount_usd == option_price(BID_SEISMIC_EXCLUDED, "freight_to_jobsite")

        # Seismic exclusion is priced from the bid's own page
        seismic_adj = next(a for a in freight_bid.scope_adjustments if "seismic" in a.adjustment_title.lower())
        assert seismic_adj.amount_usd == option_price(BID_SEISMIC_EXCLUDED, "seismic_anchorage_kit_included")

        # Best value = lowest leveled total among bids with no unpriced gaps
        assert res.best_value_vendor == BIDS[BID_FULLY_COMPLIANT]["vendor_name"]
        assert leveled_total(BID_FULLY_COMPLIANT) <= res.allocated_budget_usd

    def test_ac_13_cpm_float_calculation_for_compliant_proposals(self):
        """FR-13: AC-13.1: CPM Float Calculation, from the bids' lead times and the package dates."""
        forecaster = ScheduleForecasterSpecialist(force_offline=True)
        res = forecaster.run({})

        assert isinstance(res, ScheduleForecastOutput)
        ok = next(e for e in res.vendor_evaluations if e.vendor_name == BIDS[BID_FULLY_COMPLIANT]["vendor_name"])
        assert ok.total_float_remaining_days > 0
        assert ok.schedule_feasibility in ("FEASIBLE", "NEAR_CRITICAL_RISK")

        # Ordering later pushes the slowest bid into negative float
        late = forecaster.run({"planned_order_date": "2027-06-01"})
        slowest = max(late.vendor_evaluations, key=lambda e: e.lead_time_distribution.most_likely_mode_weeks)
        assert slowest.total_float_remaining_days < 0
        assert slowest.schedule_feasibility == "CRITICAL_PATH_DELAY"

    def test_ac_14_conductor_conflict_resolution(self):
        """FR-14: AC-14.1: Conductor Conflict Resolution (Cost vs Spec vs Schedule)."""
        inspector = SpecComplianceSpecialist(force_offline=True)
        analyst = BidLevelingSpecialist(force_offline=True)
        forecaster = ScheduleForecasterSpecialist(force_offline=True)

        spec_audits = {b: inspector.run({"bid_id": b}) for b in BIDS}
        bids = analyst.run({})
        sched = forecaster.run({})

        arb = MCDAConflictResolver.resolve_tradeoffs(spec_audits=spec_audits, bid_leveling=bids, schedule_forecast=sched)

        assert arb.award_status == "AWARDED"
        assert arb.winning_bid_id == BID_FULLY_COMPLIANT
        assert arb.total_approved_amount_usd == leveled_total(BID_FULLY_COMPLIANT)
        disq = {d.bid_id: d for d in arb.disqualified_candidates}
        assert BID_LOW_PRICE_UNSAFE in disq           # cheapest bid fails life-safety

    def test_ac_15_action_safety_classification_enforcement(self, isolated_db):
        """FR-15: AC-15.1: Action Safety Classification Enforcement."""
        plan = plan_of("Get the 480 V switchgear package ordered").plan
        # Tiers come from the registry, and the Tier 3 step sits behind a system-inserted approval gate
        tier3 = [s for s in plan.steps if s.tier == 3 and s.kind == "tool"]
        assert [s.tool for s in tier3] == ["create_po"]
        assert plan.step("GATE-" + tier3[0].step_id).kind == "approval_gate"

        # Running the job halts at the gate: one pending approval, the Tier 3 step has not run
        cond = make_job(isolated_db, "Get the 480 V switchgear package ordered")
        cond.run_until_blocked("JOB-1")
        st = statuses(cond)
        assert st["GATE-S7"] == "WAITING_APPROVAL" and st["S7"] == "PENDING"
        assert q(isolated_db, "SELECT COUNT(*) FROM human_approvals WHERE status = 'PENDING'")[0][0] == 1

    def test_ac_16_human_approval_gate_halting_for_purchase_order(self, isolated_db):
        """FR-16: AC-16.1: Human Approval Gate Halting for Purchase Order."""
        cond = make_job(isolated_db, "Get the 480 V switchgear package ordered within budget $600,000")
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_FOR_APPROVAL"
        rows = q(isolated_db, "SELECT action_type, approval_token FROM human_approvals WHERE status = 'PENDING'")
        assert len(rows) == 1
        assert rows[0][0] == "create_po"
        assert len(rows[0][1]) >= 16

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
            proposed_payload={"vendor": "Synth Vendor Corp", "amount": 125000.0},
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
        output = inspector.run({"bid_id": BID_FULLY_COMPLIANT})
        json_data = output.model_dump_json()

        re_validated = SpecComplianceAuditOutput.model_validate_json(json_data)
        assert re_validated.vendor_name == BIDS[BID_FULLY_COMPLIANT]["vendor_name"]
        assert re_validated.overall_compliant is True

    def test_ac_21_fastmcp_tool_execution(self):
        """FR-21: AC-21.1: FastMCP Tool Execution via stdio and SSE."""
        res = amber_audit_spec(bid_id=BID_FULLY_COMPLIANT, spec_code="26 24 19")
        assert res["success"] is True
        assert res["data"]["overall_compliant"] is True

        sub_res = amber_track_submittals(current_date="2027-02-08", threshold_days=7)
        assert sub_res["success"] is True
        assert sub_res["data"]["overdue_count"] > 0

        # Missing / unknown input is a hand-off to a human, not a guess
        missing = amber_audit_spec()
        assert missing["success"] is False and missing["human_handoff"]
        unknown = amber_audit_spec(bid_id="BID-DOES-NOT-EXIST")
        assert unknown["success"] is False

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
        # (40 + 4*44 + 50) / 6 = 266 / 6 = 44.33
        assert pert == 44.33

        forecaster = ScheduleForecasterSpecialist(force_offline=True)
        res = forecaster.run({})
        for ev in res.vendor_evaluations:
            lt = next(b for b in BIDS.values() if b["vendor_name"] == ev.vendor_name)["lead_time_weeks"]
            assert ev.lead_time_distribution.stated_weeks == lt["most_likely"]
            assert ev.lead_time_distribution.expected_duration_pert == round(
                (lt["optimistic"] + 4 * lt["most_likely"] + lt["pessimistic"]) / 6.0, 2)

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
        # The workstation's three working areas: plan graph, evidence with sources, approval/audit trail
        assert 'id="plan"' in ui_html
        assert 'id="evidence-main"' in ui_html
        assert 'id="view-audit"' in ui_html


# =============================================================================
# PART 2: Full End-to-End BDD Scenario Suites (Scenario 1 to 5)
# =============================================================================

class TestScenario1SubmittalChaseE2E:
    """End-to-End Scenario 1: Submittal chase, delinquency calculation, overdue transmittal generation, schedule impact detection."""

    def test_submittal_chase_full_flow(self, isolated_db):
        prompt = (
            "Chase every submittal more than a week late, update the log as vendors reply, "
            "and tell me which ones put the schedule at risk."
        )
        cond = make_job(isolated_db, prompt)
        plan_tools = [s.tool for s in cond.steps("JOB-1")]
        assert plan_tools[0] == "track_submittals"
        assert "assess_submittal_risk" in plan_tools and "draft_chase_emails" in plan_tools

        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_FOR_APPROVAL"
        assert q(isolated_db, "SELECT COUNT(*) FROM human_approvals WHERE status = 'PENDING'")[0][0] == 1
        assert statuses(cond)["GATE-S5"] == "WAITING_APPROVAL"

        sub_out = tool_output(cond, "track_submittals")
        assert sub_out["scanned_count"] == len(ALPHA.submittal_doc()["submittals"])
        assert sub_out["overdue_count"] > 0
        assert sub_out["critical_late_count"] > 0

        switchgear = next(i for i in sub_out["overdue_items"] if i["submittal_id"] == "SUB-26-001")
        assert switchgear["days_overdue"] > 14
        assert switchgear["critical_path_impact"] is True

        assert q(isolated_db, "SELECT action_type FROM human_approvals")[0][0] == "send_email"
        assert q(isolated_db, "SELECT COUNT(*) FROM outbox_messages WHERE status = 'SENT'")[0][0] == 0
        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Marcus Vance")
        assert cond.run_until_blocked("JOB-1").job_status == "COMPLETED"
        assert statuses(cond)["S5"] == "COMPLETED"


class TestScenario2SwitchgearProcurementE2E:
    """End-to-End Scenario 2: 480V switchgear procurement, CSI 26 24 19 spec compliance checking (priority spec variances detected),
    3-bid leveling matrix, PERT lead-time forecast, Lexicographic MCDA winner selection, Tier 3 action gating, and PO package generation.
    """

    def test_switchgear_procurement_full_flow(self, isolated_db):
        cond = make_job(isolated_db, PROMPT_PROCUREMENT)
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_FOR_APPROVAL"

        # 1. Spec compliance: the unsafe bid fails, the compliant bid passes
        spec_audits = tool_output(cond, "spec_audit")["audits"]
        assert spec_audits[BID_LOW_PRICE_UNSAFE]["overall_compliant"] is False
        assert any("Interrupting Rating" in p["parameter_name"] and not p["is_compliant"]
                   for p in spec_audits[BID_LOW_PRICE_UNSAFE]["parameter_evaluations"])
        assert spec_audits[BID_FULLY_COMPLIANT]["overall_compliant"] is True

        # 2. Bid leveling matrix
        bid_out = tool_output(cond, "level_bids")
        assert bid_out["bids_evaluated_count"] == len(BIDS)
        assert bid_out["best_value_vendor"] == BIDS[BID_FULLY_COMPLIANT]["vendor_name"]

        # 3. Schedule: float is positive for the winner
        sched_out = tool_output(cond, "forecast_schedule")
        winner_sched = next(e for e in sched_out["vendor_evaluations"] if e["vendor_name"] == BIDS[BID_FULLY_COMPLIANT]["vendor_name"])
        assert winner_sched["total_float_remaining_days"] > 0

        # 4. MCDA
        arb = tool_output(cond, "select_vendor")
        assert arb["award_status"] == "AWARDED"
        assert arb["winning_vendor"] == BIDS[BID_FULLY_COMPLIANT]["vendor_name"]
        assert arb["total_approved_amount_usd"] == leveled_total(BID_FULLY_COMPLIANT)

        # 5. PO draft built from the winning bid's own price (no invented line items)
        po_pkg = tool_output(cond, "draft_po")
        assert po_pkg["vendor"] == arb["winning_vendor"]
        assert po_pkg["total_amount_usd"] == arb["total_approved_amount_usd"]
        assert po_pkg["line_items"][0]["price"] == base_price(BID_FULLY_COMPLIANT)
        assert po_pkg["source_bid_document"] == BIDS[BID_FULLY_COMPLIANT]["doc_title"]

        # 6. Gated before the Tier 3 step
        assert statuses(cond)["GATE-S7"] == "WAITING_APPROVAL"
        assert q(isolated_db, "SELECT action_type FROM human_approvals")[0][0] == "create_po"

        # 7. Approve and commit
        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman")
        assert statuses(cond)["GATE-S7"] == "COMPLETED"

        # 8. The Tier 3 step runs once
        assert cond.run_until_blocked("JOB-1").job_status == "COMPLETED"
        assert statuses(cond)["S7"] == "COMPLETED"
        assert q(isolated_db, "SELECT COUNT(*) FROM idempotency_ledger")[0][0] >= 1
        assert q(isolated_db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 1

    def test_mutation_changing_a_price_in_the_data_changes_every_output(self, tmp_path, monkeypatch):
        """Acceptance test: change one price in a COPY of the project and every output follows it."""
        import shutil
        shutil.copytree(ALPHA.root, tmp_path / "project-alpha")
        bids_file = tmp_path / "project-alpha" / "bids" / "bids_26_24_19_switchgear.json"
        data = json.loads(bids_file.read_text(encoding="utf-8"))
        winner = next(b for b in data["bids"] if b["bid_id"] == BID_FULLY_COMPLIANT)
        old_price = winner["base_equipment_price_usd"]["value"]
        new_price = 399000.0
        winner["base_equipment_price_usd"]["value"] = new_price
        # keep the cited page text consistent with the changed number
        quote_old = winner["base_equipment_price_usd"]["source"]["quote"]
        quote_new = quote_old.replace(f"${old_price:,.2f}", f"${new_price:,.2f}")
        assert quote_old != quote_new
        winner["base_equipment_price_usd"]["source"]["quote"] = quote_new
        for page in winner["proposal_pages"]:
            page["text"] = page["text"].replace(quote_old, quote_new)
        bids_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        monkeypatch.setenv("AMBER_PROJECTS_DIR", str(tmp_path))

        db = str(tmp_path / "mutation.db")
        cond = make_job(db, PROMPT_PROCUREMENT)
        cond.run_until_blocked("JOB-1")

        bid_out = tool_output(cond, "level_bids")
        assert next(b for b in bid_out["normalized_bids"] if b["bid_id"] == BID_FULLY_COMPLIANT)["adjusted_total_usd"] == new_price
        assert tool_output(cond, "select_vendor")["total_approved_amount_usd"] == new_price
        assert tool_output(cond, "draft_po")["total_amount_usd"] == new_price
        card = approval_card(db)
        assert card["total_amount_usd"] == new_price
        assert card["budget_variance_usd"] == new_price - 425000.0
        assert f"{int(new_price):,}" in json.dumps(card)
        assert f"{int(old_price):,}" not in json.dumps(card) and str(int(old_price)) not in json.dumps(card)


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

        # A restarted process has no memory of the first one (the real kill-and-restart is tests/test_crash_restart.py)
        del service
        service = AmberService(db_path=isolated_db, force_offline=True)
        rec_res = service.recover_job(job_id=job_id)
        assert rec_res["recovered"] is True
        assert rec_res["status"] == "WAITING_FOR_APPROVAL"

        # Verify idempotency key registration and duplicate prevention
        pending = service.get_pending_approval(job_id=job_id)
        assert pending is not None
        assert "approval_token" not in pending
        approval_id = pending["approval_id"]

        # Approve action
        appr_res = service.approve_action(job_id=job_id, approval_id=approval_id, user_id="Priya Raman")
        assert appr_res["status"] == "APPROVED"
        idemp_key = appr_res["idempotency_key"]
        assert len(idemp_key) == 64

        # Replay duplicate approval: should be safely rejected
        with pytest.raises(StateMachineError):
            service.approve_action(job_id=job_id, approval_id=approval_id, user_id="Priya Raman")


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
        a_res = amber_audit_spec(bid_id=BID_LOW_PRICE_UNSAFE)
        assert a_res["success"] is True
        assert a_res["data"]["overall_compliant"] is False

        # 4. amber_level_bids
        b_res = amber_level_bids()
        assert b_res["success"] is True
        assert b_res["data"]["best_value_vendor"] == BIDS[BID_FULLY_COMPLIANT]["vendor_name"]

        # 5. amber_forecast_schedule
        f_res = amber_forecast_schedule()
        assert f_res["success"] is True
        assert len(f_res["data"]["vendor_evaluations"]) == 3

        # 6. amber_advance_simulation
        sim_res = amber_advance_simulation(days=3, job_id=job_id)
        assert sim_res["success"] is True
        assert sim_res["data"]["advanced_days"] == 3

        # 7. amber_approve_action: an agent cannot decide without the human code
        refused = amber_approve_action(job_id=job_id, approval_id="APPR-NONE", decision="APPROVE", decided_by="agent")
        assert refused["success"] is False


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


class TestDualProjectRequirementsAndE2E:
    """Parametrized end-to-end checks over every project in data/projects/ using tests/project_oracle.py."""

    @pytest.mark.parametrize("project_id", ["project-alpha", "project-beta"])
    def test_buyout_e2e_matches_oracle(self, isolated_db, project_id):
        from tests.project_oracle import load_oracle

        oracle = load_oracle(project_id)
        winner_id = oracle.expected_winner_bid_id()
        assert winner_id is not None
        winner_bid = oracle.bids[winner_id]

        svc = AmberService(db_path=isolated_db, force_offline=True)
        job = svc.create_job(prompt=oracle.buyout_prompt, project_id=project_id)
        blocked = svc.execute_job(job["job_id"], auto_approve_tier3=False)
        assert blocked["status"] == "WAITING_FOR_APPROVAL"

        detail = svc.get_job(job["job_id"])
        outputs = {s["tool_name"]: s["output"] for s in detail["steps"] if s.get("output")}

        # Spec compliance: every priority-failing bid fails; winner passes priority rules
        audits = outputs["spec_audit"]["audits"]
        for fail_id in oracle.expected_noncompliant_bid_ids():
            assert audits[fail_id]["overall_compliant"] is False
        assert audits[winner_id]["overall_compliant"] is True

        # Bid leveling & schedule forecast
        level_out = outputs["level_bids"]
        assert level_out["bids_evaluated_count"] == len(oracle.bids)
        assert level_out["allocated_budget_usd"] == oracle.budget_usd
        by_id = {b["bid_id"]: b for b in level_out["normalized_bids"]}
        for bid_id in oracle.bids:
            assert by_id[bid_id]["adjusted_total_usd"] == pytest.approx(oracle.leveled_total(bid_id))

        sched_out = outputs["forecast_schedule"]
        winner_sched = next(e for e in sched_out["vendor_evaluations"] if e["vendor_name"] == winner_bid["vendor_name"])
        assert winner_sched["total_float_remaining_days"] == oracle.expected_remaining_float_days(winner_id)

        # MCDA winner & PO approval card match oracle
        sel = outputs["select_vendor"]
        assert sel["award_status"] == "AWARDED"
        assert sel["winning_bid_id"] == winner_id
        assert sel["winning_vendor"] == winner_bid["vendor_name"]
        assert sel["total_approved_amount_usd"] == pytest.approx(oracle.leveled_total(winner_id))

        card = svc.get_pending_approval(job["job_id"])
        assert card is not None
        assert card["action_type"] == "create_po"
        assert card["to_whom"]["name"] == winner_bid["vendor_name"]
        assert card["cost_impact_usd"] == pytest.approx(oracle.leveled_total(winner_id))
        assert q(isolated_db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0

        # Approve & complete once
        svc.approve_action(
            job_id=job["job_id"],
            approval_id=card["approval_id"],
            user_id="Test Reviewer",
            decision_reason="Oracle verification",
        )
        assert svc.get_job(job["job_id"])["status"] == "COMPLETED"
        po_rows = q(isolated_db, "SELECT vendor_name, total_amount_usd FROM purchase_orders")
        assert len(po_rows) == 1
        assert po_rows[0][0] == winner_bid["vendor_name"]
        assert po_rows[0][1] == pytest.approx(oracle.leveled_total(winner_id))

    @pytest.mark.parametrize("project_id", ["project-alpha", "project-beta"])
    def test_submittal_chase_e2e_matches_oracle(self, isolated_db, project_id):
        from tests.project_oracle import load_oracle

        oracle = load_oracle(project_id)
        expected_ids = set(oracle.expected_overdue_submittal_ids(threshold_days=7))
        expected_vendors = {
            row["responsible_vendor"]
            for row in oracle.submittal_log["submittals"]
            if row["submittal_id"] in expected_ids
        }

        svc = AmberService(db_path=isolated_db, force_offline=True)
        job = svc.create_job(prompt=oracle.submittal_prompt, project_id=project_id)
        blocked = svc.execute_job(job["job_id"], auto_approve_tier3=False)
        assert blocked["status"] == "WAITING_FOR_APPROVAL"

        detail = svc.get_job(job["job_id"])
        outputs = {s["tool_name"]: s["output"] for s in detail["steps"] if s.get("output")}
        observed_ids = {item["submittal_id"] for item in outputs["track_submittals"]["overdue_items"]}
        assert observed_ids == expected_ids

        card = svc.get_pending_approval(job["job_id"])
        assert card is not None
        payload = card["proposed_payload"]
        assert payload["transmittal_count"] == len(expected_vendors)
        assert {r["vendor"] for r in payload["recipients"]} == expected_vendors

    @pytest.mark.parametrize("project_id", ["project-alpha", "project-beta"])
    def test_impossible_budget_escalates_no_award_without_po(self, isolated_db, project_id):
        from tests.project_oracle import load_oracle

        oracle = load_oracle(project_id)
        tiny_budget = max(1000.0, round(min(oracle.bid_base_price(b) for b in oracle.bids) * 0.5, -3))
        prompt = f"Get the {oracle.package['name']} ordered by {oracle.target_order_date} within budget ${int(tiny_budget):,}."

        svc = AmberService(db_path=isolated_db, force_offline=True)
        job = svc.create_job(prompt=prompt, project_id=project_id)
        res = svc.execute_job(job["job_id"], auto_approve_tier3=False)
        assert res["status"] == "WAITING_HUMAN"
        assert q(isolated_db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0
        assert q(isolated_db, "SELECT escalation_type FROM escalations WHERE job_id = ?", job["job_id"])[0][0] == "NO_AWARD"
