"""Schema v2 tests (Execution_Plan tasks 1.7 and 1.8).

1.7: step IDs are local to a job: one job must never overwrite or delete another job's steps/approvals.
1.8: the schema no longer blocks a general agent (free tool names, new statuses, extensible event/artifact types).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from amber.core.db import SCHEMA_VERSION, get_db_connection, init_db
from amber.core.models import PlanStep
from amber.core.state_machine import JobStateMachine

EXPECTED_TABLES = {
    "jobs", "job_plans", "plan_steps", "specialist_executions", "llm_calls",
    "idempotency_ledger", "action_audit_log", "project_artifacts", "virtual_clock_events",
    "human_approvals", "escalations", "outbox_messages", "purchase_orders",
    "project_record_updates", "schema_migrations",
}


@pytest.fixture()
def db_path(tmp_path: Path) -> str:
    path = str(tmp_path / "schema_v2.db")
    init_db(path)
    return path


def _steps(job_id: str, n: int = 3) -> list[PlanStep]:
    return [
        PlanStep(
            step_id=f"STEP-00{i + 1}",
            job_id=job_id,
            step_index=i,
            title=f"Step {i + 1}",
            assigned_specialist="conductor",
            tool_name="read_spec",
        )
        for i in range(n)
    ]


def _count(db_path: str, sql: str, params: tuple = ()) -> int:
    conn = get_db_connection(db_path)
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1.7: step ID collisions
# ---------------------------------------------------------------------------

def test_two_jobs_do_not_collide(db_path: str) -> None:
    sm = JobStateMachine(db_path=db_path)
    sm.create_job("job-A", "first job")
    sm.register_plan_steps("job-A", _steps("job-A"))
    appr = sm.stage_human_approval("job-A", "STEP-002", "SEND_EMAIL", {"to": "x@example.com"})

    # A second and third job reuse exactly the same step IDs.
    sm.create_job("job-B", "second job")
    sm.register_plan_steps("job-B", _steps("job-B", 2))
    sm.create_job("job-C", "third job")
    sm.register_plan_steps("job-C", _steps("job-C", 3))

    assert len(sm.get_plan_steps("job-A")) == 3
    assert len(sm.get_plan_steps("job-B")) == 2
    assert len(sm.get_plan_steps("job-C")) == 3
    # job A's approval must survive other jobs reusing its step IDs
    assert _count(db_path, "SELECT COUNT(*) FROM human_approvals WHERE approval_id = ?", (appr.approval_id,)) == 1
    # ...and the step it belongs to is still waiting for approval, not overwritten.
    status = _count(
        db_path,
        "SELECT COUNT(*) FROM plan_steps WHERE job_id = 'job-A' AND step_id = 'STEP-002' AND status = 'WAITING_APPROVAL'",
    )
    assert status == 1


def test_completing_a_step_in_one_job_leaves_the_other_untouched(db_path: str) -> None:
    sm = JobStateMachine(db_path=db_path)
    for jid in ("job-A", "job-B"):
        sm.create_job(jid, jid)
        sm.register_plan_steps(jid, _steps(jid))

    sm.complete_step_transaction(
        "job-A", "STEP-001", "spec_inspector", {"ok": True}, [], 0.9, duration_ms=12,
    )

    a = {s.step_id: s for s in sm.get_plan_steps("job-A")}
    b = {s.step_id: s for s in sm.get_plan_steps("job-B")}
    assert a["STEP-001"].status == "COMPLETED"
    assert a["STEP-001"].duration_ms == 12
    assert b["STEP-001"].status == "PENDING"
    # the specialist trace belongs to job-A only
    assert _count(db_path, "SELECT COUNT(*) FROM specialist_executions WHERE job_id = 'job-A'") == 1
    assert _count(db_path, "SELECT COUNT(*) FROM specialist_executions WHERE job_id = 'job-B'") == 0


def test_failing_a_step_is_scoped_to_its_job(db_path: str) -> None:
    sm = JobStateMachine(db_path=db_path)
    for jid in ("job-A", "job-B"):
        sm.create_job(jid, jid)
        sm.register_plan_steps(jid, _steps(jid))
    assert sm.fail_step_and_rollback("job-A", "STEP-001", "boom") is True
    assert _count(db_path, "SELECT retry_count FROM plan_steps WHERE job_id='job-A' AND step_id='STEP-001'") == 1
    assert _count(db_path, "SELECT retry_count FROM plan_steps WHERE job_id='job-B' AND step_id='STEP-001'") == 0


def test_registering_the_same_step_twice_updates_instead_of_replacing(db_path: str) -> None:
    sm = JobStateMachine(db_path=db_path)
    sm.create_job("job-A", "a")
    sm.register_plan_steps("job-A", _steps("job-A", 1))
    sm.complete_step_transaction("job-A", "STEP-001", "x", {"v": 1}, [], 0.8, duration_ms=5)
    # re-register (e.g. a re-plan): must not violate the FK of the existing specialist trace
    sm.register_plan_steps("job-A", _steps("job-A", 1))
    assert _count(db_path, "SELECT COUNT(*) FROM specialist_executions WHERE job_id='job-A'") == 1


# ---------------------------------------------------------------------------
# 1.8: schema no longer blocks a general agent
# ---------------------------------------------------------------------------

def test_all_v2_tables_exist_and_version_is_current(db_path: str) -> None:
    conn = get_db_connection(db_path)
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        version = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    finally:
        conn.close()
    assert EXPECTED_TABLES <= tables
    assert version == SCHEMA_VERSION == 3


def test_free_tool_names_and_waiting_statuses_are_allowed(db_path: str) -> None:
    sm = JobStateMachine(db_path=db_path)
    sm.create_job("job-A", "a")
    conn = get_db_connection(db_path)
    try:
        for i, status in enumerate(["WAITING_APPROVAL", "WAITING_HUMAN", "WAITING_EVENT"]):
            conn.execute(
                "INSERT INTO plan_steps (step_id, job_id, step_index, title, assigned_specialist, tool_name, status)"
                " VALUES (?, 'job-A', ?, 't', 'rfi_drafter', 'draft_rfi', ?)",
                (f"S{i}", i, status),
            )
        conn.commit()
        rows = conn.execute("SELECT status FROM plan_steps WHERE job_id='job-A' ORDER BY step_index").fetchall()
    finally:
        conn.close()
    assert [r[0] for r in rows] == ["WAITING_APPROVAL", "WAITING_HUMAN", "WAITING_EVENT"]


def test_new_event_and_artifact_types_are_allowed(db_path: str) -> None:
    sm = JobStateMachine(db_path=db_path)
    sm.create_job("job-A", "a")
    conn = get_db_connection(db_path)
    try:
        conn.execute(
            "INSERT INTO virtual_clock_events (event_id, job_id, scheduled_virtual_time, event_type, payload_json)"
            " VALUES ('E1', 'job-A', '2027-02-03T00:00:00Z', 'PRICE_CHANGE_AFTER_QUOTE', '{}')"
        )
        conn.execute(
            "INSERT INTO project_artifacts (artifact_id, job_id, artifact_type, title, content_json, sha256_hash)"
            " VALUES ('A1', 'job-A', 'RFI_DRAFT', 'RFI', '{}', 'h')"
        )
        conn.commit()
    finally:
        conn.close()


def test_job_status_waiting_human_is_allowed(db_path: str) -> None:
    sm = JobStateMachine(db_path=db_path)
    sm.create_job("job-A", "a", project_id="project-beta")
    conn = get_db_connection(db_path)
    try:
        conn.execute("UPDATE jobs SET status = 'WAITING_HUMAN' WHERE job_id = 'job-A'")
        conn.commit()
    finally:
        conn.close()
    job = sm.get_job("job-A")
    assert job is not None and job.status == "WAITING_HUMAN" and job.project_id == "project-beta"


# ---------------------------------------------------------------------------
# v1 -> v2 migration with backup
# ---------------------------------------------------------------------------

def test_v1_database_is_backed_up_then_rebuilt(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE jobs (job_id TEXT PRIMARY KEY, job_prompt TEXT NOT NULL);
        CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT);
        INSERT INTO schema_migrations (version) VALUES (1);
        INSERT INTO jobs VALUES ('old-job', 'legacy data');
        """
    )
    conn.commit()
    conn.close()

    init_db(str(db))

    backups = list((tmp_path / "backups").glob("amber_state_v1_*.db"))
    assert len(backups) == 1, "a v1 database must be backed up before the rebuild"
    old = sqlite3.connect(str(backups[0]))
    try:
        assert old.execute("SELECT job_prompt FROM jobs WHERE job_id='old-job'").fetchone()[0] == "legacy data"
    finally:
        old.close()

    new = get_db_connection(str(db))
    try:
        assert new.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == SCHEMA_VERSION
        assert new.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
        cols = {r[1] for r in new.execute("PRAGMA table_info(plan_steps)")}
    finally:
        new.close()
    assert {"tool_name", "inputs_json", "duration_ms"} <= cols


def test_init_db_is_idempotent_on_a_v2_database(db_path: str, tmp_path: Path) -> None:
    sm = JobStateMachine(db_path=db_path)
    sm.create_job("job-A", "keep me")
    init_db(db_path)  # second call must not wipe or back up anything
    assert sm.get_job("job-A") is not None
    assert not (Path(db_path).parent / "backups").exists()


def test_v2_database_is_migrated_in_place_without_losing_data(tmp_path: Path) -> None:
    """v2 -> v3 only adds plan_steps.summary and meta_json; existing rows survive."""
    db = tmp_path / "v2.db"
    init_db(str(db))
    conn = sqlite3.connect(str(db))
    conn.execute("INSERT INTO jobs (job_id, job_prompt, status) VALUES ('J2', 'keep me', 'PLANNING')")
    conn.execute("ALTER TABLE plan_steps DROP COLUMN summary")
    conn.execute("ALTER TABLE plan_steps DROP COLUMN meta_json")
    conn.execute("ALTER TABLE escalations DROP COLUMN question")
    conn.execute("DELETE FROM schema_migrations WHERE version = 3")
    conn.commit()
    conn.close()

    init_db(str(db))

    new = sqlite3.connect(str(db))
    try:
        assert new.execute("SELECT job_prompt FROM jobs WHERE job_id='J2'").fetchone()[0] == "keep me"
        assert {"summary", "meta_json"} <= {r[1] for r in new.execute("PRAGMA table_info(plan_steps)")}
        assert "question" in {r[1] for r in new.execute("PRAGMA table_info(escalations)")}
        assert new.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 3
    finally:
        new.close()
    assert not (tmp_path / "backups").exists()
