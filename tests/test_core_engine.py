"""Unit tests for Amber Computer core infrastructure, CPM engine, simulator, and state machine."""

import json
import sqlite3
import pytest
from pathlib import Path

from amber.core.db import (
    get_db_connection,
    init_db,
    run_wal_checkpoint,
    verify_db_integrity,
)
from amber.core.models import (
    Job,
    PlanStep,
    SpecialistExecution,
    IdempotencyRecord,
    ActionAuditLog,
    HumanApprovalRequest,
    CitationRecord,
    ConfidenceBreakdown,
)
from amber.core.idempotency import (
    compute_idempotency_key,
    check_idempotency,
    claim_idempotency_slot,
    commit_idempotency,
    IdempotencyConflictError,
)
from amber.core.cpm_engine import (
    CPMEngine,
    calculate_pert_duration,
)
from amber.core.source_attribution import (
    SourceAttributionEngine,
    UNVERIFIED_TOKEN,
)
from amber.core.confidence import (
    calculate_composite_confidence,
    compute_ambiguity_penalty,
    compute_specialist_consensus,
    ConfidenceThreshold,
)
from amber.core.simulator import (
    DiscreteEventSimulator,
)
from amber.core.state_machine import (
    JobStateMachine,
    StateMachineError,
)


@pytest.fixture
def memory_db():
    """Create a temporary in-memory SQLite database initialized with schema."""
    conn = get_db_connection(":memory:")
    from amber.core.db import DDL_STATEMENTS
    conn.executescript(DDL_STATEMENTS)
    conn.commit()
    yield conn
    conn.close()


# ============================================================================
# 1. Database & Models Tests
# ============================================================================

def test_database_initialization(tmp_path):
    db_file = tmp_path / "test_amber.db"
    init_db(str(db_file))
    assert db_file.exists()
    assert verify_db_integrity(str(db_file)) is True
    assert run_wal_checkpoint(str(db_file)) is True


def test_models_serialization():
    job = Job(
        job_id="job-test-001",
        job_prompt="Procure 480V switchgear lineup",
        virtual_clock_date="2027-02-01T08:00:00Z",
    )
    assert job.status == "PLANNING"
    assert job.total_tokens_consumed == 0

    step = PlanStep(
        step_id="step-01",
        job_id="job-test-001",
        step_index=0,
        title="Extract Specification Requirements",
        assigned_specialist="SPEC_INSPECTOR",
        dependencies_json='["step-00"]',
    )
    assert step.dependencies == ["step-00"]
    assert step.status == "PENDING"


# ============================================================================
# 2. Idempotency Ledger Tests
# ============================================================================

def test_idempotency_lifecycle(memory_db):
    # Insert required parent job row to satisfy foreign key constraint
    memory_db.execute(
        """
        INSERT INTO jobs (job_id, job_prompt, virtual_clock_date, status)
        VALUES ('job-test-001', 'Test procurement job', '2027-02-01T08:00:00Z', 'PLANNING')
        """
    )
    memory_db.commit()

    action = "EXECUTE_PURCHASE_ORDER"
    target = "PO-SYNTH-001"
    payload = {"vendor": "Synth Vendor Corp", "amount": 125000.0}

    key, p_hash = compute_idempotency_key(action, target, payload)
    assert len(key) == 64
    assert len(p_hash) == 64

    # Initial check should be None
    assert check_idempotency(memory_db, key) is None

    # Step 1: Claim slot
    claimed = claim_idempotency_slot(memory_db, key, "job-test-001", action, target, p_hash)
    assert claimed is True

    record = check_idempotency(memory_db, key)
    assert record is not None
    assert record.status == "IN_PROGRESS"

    # Step 2: Duplicate claim while in progress must raise IdempotencyConflictError
    with pytest.raises(IdempotencyConflictError):
        claim_idempotency_slot(memory_db, key, "job-test-001", action, target, p_hash)

    # Step 3: Commit
    result_data = {"po_number": "PO-2027-001", "status": "ISSUED"}
    commit_idempotency(memory_db, key, result_data)

    committed = check_idempotency(memory_db, key)
    assert committed.status == "COMMITTED"
    assert "PO-2027-001" in committed.result_payload

    # Duplicate claim after commit must raise IdempotencyConflictError
    with pytest.raises(IdempotencyConflictError):
        claim_idempotency_slot(memory_db, key, "job-test-001", action, target, p_hash)


# ============================================================================
# 3. CPM Engine Tests
# ============================================================================

def test_cpm_engine_baseline():
    engine = CPMEngine(base_start_date="2027-02-01")
    # A -> B -> C
    engine.add_activity("A", "Activity A", 5)
    engine.add_activity("B", "Activity B", 10, predecessors=["A"])
    engine.add_activity("C", "Activity C", 5, predecessors=["B"])

    result = engine.solve()
    assert result.project_duration_days == 20
    assert result.activities["A"].early_start_day == 0
    assert result.activities["A"].early_finish_day == 5
    assert result.activities["B"].early_start_day == 5
    assert result.activities["B"].early_finish_day == 15
    assert result.activities["C"].early_start_day == 15
    assert result.activities["C"].early_finish_day == 20
    assert result.critical_path == ["A", "B", "C"]
    assert result.has_negative_float is False


def test_cpm_engine_with_benchmark_schedule():
    sched_path = Path("data/projects/project-alpha/schedule/master_cpm_schedule.json")
    with open(sched_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    engine = CPMEngine()
    engine.load_schedule_data(data)
    result = engine.solve()

    assert "ACT-100" in result.activities
    assert "ACT-200" in result.activities
    assert result.project_duration_days > 200

    # Test lead time slippage: +42 days (+6 weeks scenario)
    slipped_result, variance = engine.forecast_lead_time_slip("ACT-200", additional_days=42)
    assert variance == 42
    # Switchgear path should now see eroded float or negative float if tight
    assert slipped_result.activities["ACT-200"].early_finish_day > result.activities["ACT-200"].early_finish_day


def test_pert_calculation():
    # Min: 18 wks, Mode: 20 wks, Max: 23 wks
    pert = calculate_pert_duration(18, 20, 23)
    # (18 + 4*20 + 23) / 6 = 121 / 6 = 20.17
    assert pert == 20.17


# ============================================================================
# 4. Source Attribution Engine Tests
# ============================================================================

def test_source_attribution_verification():
    engine = SourceAttributionEngine()
    engine.register_document(
        document_id="DOC-TEST-01",
        document_title="Test Specification.pdf",
        page_texts={
            1: "General Scope and Requirements",
            7: "All main and feeder circuit breakers shall have a minimum symmetrical interrupting capacity of 100 kAIC at 480 volts.",
        },
    )

    valid_snippet = "minimum symmetrical interrupting capacity of 100 kAIC at 480 volts"
    cit = CitationRecord.create(
        document_id="DOC-TEST-01",
        document_title="Test Specification.pdf",
        page_number=7,
        verbatim_snippet=valid_snippet,
        section_code="Part 2.2.C",
    )

    res = engine.verify_citation(cit)
    assert res.is_valid is True
    assert res.text_found is True
    assert res.hash_matched is True

    # Ungrounded hallucination test
    fake_cit = CitationRecord.create(
        document_id="DOC-TEST-01",
        document_title="Test Specification.pdf",
        page_number=7,
        verbatim_snippet="Aluminum busbars are permitted with special waiver",
    )
    fake_res = engine.verify_citation(fake_cit)
    assert fake_res.is_valid is False
    assert fake_res.text_found is False

    # Grounding ratio test
    ratio = engine.calculate_grounding_ratio([cit, fake_cit])
    assert ratio == 0.5


def test_source_attribution_with_benchmark_data():
    engine = SourceAttributionEngine()
    spec_id = engine.load_benchmark_spec("data/projects/project-alpha/specs/spec_26_24_19_switchgear.json")
    assert spec_id == "DOC-CSI-262419-REV2"

    cit = CitationRecord.create(
        document_id="DOC-CSI-262419-REV2",
        document_title="Section 26 24 19 Low-Voltage Switchgear.pdf",
        page_number=6,
        verbatim_snippet="Main bus shall be rated for 4000 A continuous duty with 100% rated neutral.",
    )
    res = engine.verify_citation(cit)
    assert res.is_valid is True


# ============================================================================
# 5. Composite Confidence Scoring Tests
# ============================================================================

def test_composite_confidence_formula():
    # Perfect grounding & consensus: C = 0.4(1.0) + 0.3(1.0) + 0.2(1.0) - 0.1(0.0) = 0.90
    c1 = calculate_composite_confidence(
        grounding_ratio=1.0,
        specialist_consensus=1.0,
        parameter_verification_ratio=1.0,
        ambiguity_penalty=0.0,
        action_tier=1,
    )
    assert c1.composite_score == 0.90
    assert c1.action_advisory == ConfidenceThreshold.AUTONOMOUS.value

    # Advisory range (0.75 <= C < 0.90)
    c2 = calculate_composite_confidence(
        grounding_ratio=0.95,
        specialist_consensus=0.80,
        parameter_verification_ratio=0.90,
        ambiguity_penalty=0.10,
        action_tier=1,
    )
    assert 0.75 <= c2.composite_score < 0.90
    assert c2.action_advisory == ConfidenceThreshold.ADVISORY.value

    # Escalate range (C < 0.75) due to low grounding / ambiguity
    c3 = calculate_composite_confidence(
        grounding_ratio=0.70,  # below 0.85 threshold, triggers severe penalty
        specialist_consensus=0.50,
        parameter_verification_ratio=0.60,
        ambiguity_penalty=0.40,
        action_tier=1,
    )
    assert c3.composite_score < 0.75
    assert c3.action_advisory == ConfidenceThreshold.ESCALATE.value

    # Tier 3 Action must ALWAYS trigger mandatory human gate override
    c4 = calculate_composite_confidence(
        grounding_ratio=1.0,
        specialist_consensus=1.0,
        parameter_verification_ratio=1.0,
        ambiguity_penalty=0.0,
        action_tier=3,
    )
    assert c4.action_advisory == "TIER_3_MANDATORY_HUMAN_APPROVAL_GATE"


# ============================================================================
# 6. Discrete Event Simulator Tests
# ============================================================================

def test_simulator_advance_time(memory_db):
    sim = DiscreteEventSimulator(db_conn=memory_db, initial_virtual_time="2027-02-01T08:00:00Z")

    # Seed job in database
    memory_db.execute(
        """
        INSERT INTO jobs (job_id, job_prompt, virtual_clock_date, status)
        VALUES ('job-sim-01', 'Test simulation job', '2027-02-01T08:00:00Z', 'EXECUTING')
        """
    )
    memory_db.commit()

    # Schedule event 3 days in the future
    sim.schedule_event(
        event_id="EVT-01",
        scheduled_virtual_time="2027-02-04T10:00:00Z",
        event_type="VENDOR_EMAIL_RECEIVED",
        payload={"from": "dave@se.com", "subject": "Drawings"},
        job_id="job-sim-01",
    )

    state = sim.get_simulation_state("job-sim-01")
    assert state["pending_events_count"] == 1

    # Advance time by 2 days (event not yet due)
    adv1 = sim.advance_time(days=2, job_id="job-sim-01")
    assert len(adv1.dequeued_events) == 0
    assert adv1.current_virtual_time == "2027-02-03T08:00:00Z"

    # Advance time by 2 more days (reaches Feb 5, event is dequeued)
    adv2 = sim.advance_time(days=2, job_id="job-sim-01")
    assert len(adv2.dequeued_events) == 1
    assert adv2.dequeued_events[0].event_id == "EVT-01"
    assert adv2.current_virtual_time == "2027-02-05T08:00:00Z"

    # State now has 0 pending events
    state2 = sim.get_simulation_state("job-sim-01")
    assert state2["pending_events_count"] == 0


# ============================================================================
# 7. Durable State Machine & Crash Recovery Tests
# ============================================================================

def test_state_machine_lifecycle_and_approval(memory_db):
    sm = JobStateMachine(db_conn=memory_db)

    # 1. Create job
    job = sm.create_job("job-sm-001", "Procure Switchgear")
    assert job.status == "PLANNING"

    # 2. Register steps
    steps = [
        PlanStep(
            step_id="step-1",
            job_id="job-sm-001",
            step_index=0,
            title="Parse Specs",
            assigned_specialist="SPEC_INSPECTOR",
        ),
        PlanStep(
            step_id="step-2",
            job_id="job-sm-001",
            step_index=1,
            title="PO Approval Gate",
            assigned_specialist="CONDUCTOR",
            dependencies_json='["step-1"]',
        ),
    ]
    sm.register_plan_steps("job-sm-001", steps)

    reloaded_job = sm.get_job("job-sm-001")
    assert reloaded_job.status == "EXECUTING"

    # 3. Complete Step 1
    sm.complete_step_transaction(
        job_id="job-sm-001",
        step_id="step-1",
        specialist_name="SPEC_INSPECTOR",
        output_payload={"spec_found": "26 24 19"},
        citations=[],
        confidence_score=0.98,
        tokens_consumed=1500,
        cost_usd=0.03,
    )
    s1 = sm.get_plan_steps("job-sm-001")[0]
    assert s1.status == "COMPLETED"

    # 4. Stage Tier 3 Approval for Step 2
    appr = sm.stage_human_approval(
        job_id="job-sm-001",
        step_id="step-2",
        action_type="EXECUTE_PURCHASE_ORDER",
        proposed_payload={"vendor": "Synth Vendor Corp", "amount": 125000.0},
    )
    assert appr.status == "PENDING"
    assert sm.get_job("job-sm-001").status == "WAITING_FOR_APPROVAL"

    # 5. Resolve Approval
    resolved = sm.resolve_human_approval(
        approval_id=appr.approval_id,
        action="APPROVE",
        approval_token=appr.approval_token,
        user_id="pe-marcus-vance",
        decision_reason="All technical criteria satisfied.",
    )
    assert resolved.status == "APPROVED"
    assert sm.get_job("job-sm-001").status == "EXECUTING"


def test_crash_recovery_rehydration(memory_db):
    sm = JobStateMachine(db_conn=memory_db)
    job = sm.create_job("job-crash-001", "Crash recovery test job")

    # Insert a step left RUNNING during simulated sudden crash
    memory_db.execute(
        """
        INSERT INTO plan_steps (
            step_id, job_id, step_index, title, assigned_specialist, status, created_at
        ) VALUES ('step-crash-1', 'job-crash-001', 0, 'In flight step', 'CONDUCTOR', 'RUNNING', '2027-02-01T08:00:00Z')
        """
    )
    # Insert an uncommitted idempotency action left IN_PROGRESS
    memory_db.execute(
        """
        INSERT INTO idempotency_ledger (
            idempotency_key, job_id, action_type, target_entity_id, payload_hash, status, executed_at
        ) VALUES ('key-dangling-01', 'job-crash-001', 'SEND_EMAIL', 'dave@se.com', 'abc123hash', 'IN_PROGRESS', '2027-02-01T08:00:00Z')
        """
    )
    # Set job status to EXECUTING
    memory_db.execute("UPDATE jobs SET status = 'EXECUTING' WHERE job_id = 'job-crash-001'")
    memory_db.commit()

    # Run rehydration
    recovered = sm.rehydrate_active_jobs()
    assert len(recovered) == 1
    assert recovered[0]["job_id"] == "job-crash-001"
    assert recovered[0]["dangling_actions_recovered"] == 1

    # The dangling action is reported and LEFT IN_PROGRESS: when its step runs again the Tier 3 executor looks for the side effect and
    # either marks the action done or takes the claim over (4.5 / 4.6); marking it FAILED here would throw that evidence away.
    cur = memory_db.cursor()
    cur.execute("SELECT status FROM idempotency_ledger WHERE idempotency_key = 'key-dangling-01'")
    assert cur.fetchone()["status"] == "IN_PROGRESS"

    # Verify that in-flight step was reset to PENDING
    cur.execute("SELECT status, retry_count FROM plan_steps WHERE step_id = 'step-crash-1'")
    step_row = cur.fetchone()
    assert step_row["status"] == "PENDING" and step_row["retry_count"] == 1, "the interruption is counted"
    cur.execute("SELECT COUNT(*) FROM action_audit_log WHERE job_id = 'job-crash-001' AND event_type = 'RECOVERED_AFTER_CRASH'")
    assert cur.fetchone()[0] == 1, "and written to the audit log"
    cur.close()


def test_service_approval_with_a_mismatched_job_id_is_refused(tmp_path):
    """AmberService.approve_action finds an approval by exact (job_id, approval_id) only: another job's id changes nothing."""
    import pytest

    from amber.core.service import AmberService
    from amber.core.state_machine import ApprovalNotFound

    db_path = str(tmp_path / "test_mismatch.db")
    svc = AmberService(db_path=db_path, force_offline=True)
    job_info = svc.create_job(
        prompt="Evaluate switchgear vendor proposals, check CSI 26 24 19 spec compliance, level bids, and stage purchase order package.",
        project_id="project-alpha",
    )
    real_job_id = job_info["job_id"]
    svc.execute_job(real_job_id, auto_approve_tier3=False)

    pending = svc.get_pending_approval(real_job_id)
    assert pending is not None and "approval_token" not in pending
    approval_id = pending["approval_id"]

    with pytest.raises(ApprovalNotFound):
        svc.approve_action(job_id="completely-wrong-job-id", approval_id=approval_id, user_id="Priya Raman", action="APPROVE")
    assert svc.get_pending_approval(real_job_id)["approval_id"] == approval_id, "still waiting"

    res = svc.approve_action(job_id=real_job_id, approval_id=approval_id, user_id="Priya Raman", action="APPROVE", decision_reason="Approved per specification compliance.")
    assert res["status"] == "APPROVED" and res["job_id"] == real_job_id and res["decided_by"] == "Priya Raman" and len(res["payload_hash"]) == 64

    job_detail = svc.get_job(real_job_id)
    assert job_detail is not None
    assert job_detail["status"] == "COMPLETED"
    assert job_detail["active_approval_id"] is None
    assert svc.get_pending_approval(real_job_id) is None

