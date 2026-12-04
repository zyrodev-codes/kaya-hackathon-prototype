"""Durable State Machine and Crash Recovery Engine for Amber Computer.

Manages Job and PlanStep lifecycle state transitions, safe progression transactions,
human approval gating, rollback logic, and mid-execution crash recovery rehydration
from SQLite WAL per docs/DATABASE.md Section 4.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Tuple

from amber.core.db import get_db_connection, transaction_context
from amber.core.models import (
    ActionAuditLog,
    HumanApprovalRequest,
    Job,
    JobStatus,
    PlanStep,
    SpecialistExecution,
    StepStatus,
    current_iso_time,
)

logger = logging.getLogger("amber.core.state_machine")

HMAC_SECRET = os.getenv("AMBER_HMAC_SECRET", "amber-construction-hmac-master-key-2027")
MAX_CRASH_RECOVERIES = 3     # a step that was interrupted by a crash this many times is not started again (it may be what kills the process)


class StateMachineError(Exception):
    """Raised when an invalid state transition or authorization failure occurs."""
    pass


class JobStateMachine:
    """Orchestrates persistent state transitions for jobs and plan steps."""

    def __init__(
        self,
        db_conn: Optional[sqlite3.Connection] = None,
        db_path: Optional[str] = None,
    ):
        self._db_path = db_path
        self._external_conn = db_conn

    def _get_conn(self) -> sqlite3.Connection:
        if self._external_conn:
            return self._external_conn
        return get_db_connection(self._db_path)

    # =========================================================================
    # Job Lifecycle
    # =========================================================================

    def create_job(
        self,
        job_id: str,
        prompt: str,
        virtual_clock_date: str = "2027-02-01T08:00:00Z",
        project_id: str = "project-alpha",
    ) -> Job:
        """Initialize a new job record in SQLite with status 'PLANNING'."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            now_iso = current_iso_time()
            with transaction_context(conn) as cursor:
                cursor.execute(
                    """
                    INSERT INTO jobs (
                        job_id, project_id, job_prompt, current_phase, status, virtual_clock_date,
                        total_tokens_consumed, total_cost_usd, created_at, updated_at
                    ) VALUES (?, ?, ?, 'INGESTION', 'PLANNING', ?, 0, 0.0, ?, ?)
                    """,
                    (job_id, project_id, prompt, virtual_clock_date, now_iso, now_iso),
                )
                # Audit log
                cursor.execute(
                    """
                    INSERT INTO action_audit_log (
                        job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at
                    ) VALUES (?, 'JOB_CREATED', 1, 'SYSTEM', 'CONDUCTOR', ?, ?, ?)
                    """,
                    (job_id, json.dumps({"prompt": prompt}), virtual_clock_date, now_iso),
                )

            return Job(
                job_id=job_id,
                job_prompt=prompt,
                project_id=project_id,
                current_phase="INGESTION",
                status="PLANNING",
                virtual_clock_date=virtual_clock_date,
                created_at=now_iso,
                updated_at=now_iso,
            )
        finally:
            if close_after:
                conn.close()

    def get_job(self, job_id: str) -> Optional[Job]:
        """Fetch Job by primary key."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,))
            row = cursor.fetchone()
            cursor.close()
            if not row:
                return None
            return Job(
                job_id=row["job_id"],
                job_prompt=row["job_prompt"],
                project_id=row["project_id"],
                current_phase=row["current_phase"],
                status=row["status"],
                virtual_clock_date=row["virtual_clock_date"],
                plan_version=row["plan_version"],
                replan_count=row["replan_count"],
                total_tokens_consumed=row["total_tokens_consumed"],
                total_cost_usd=row["total_cost_usd"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        finally:
            if close_after:
                conn.close()

    def register_plan_steps(self, job_id: str, steps: List[PlanStep]) -> None:
        """Persist generated DAG plan steps into the plan_steps table."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            with transaction_context(conn) as cursor:
                for step in steps:
                    cursor.execute(
                        """
                        INSERT INTO plan_steps (
                            step_id, job_id, step_index, title, description,
                            assigned_specialist, tool_name, status, dependencies_json,
                            inputs_json, output_json, confidence_score, retry_count, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(job_id, step_id) DO UPDATE SET
                            step_index = excluded.step_index,
                            title = excluded.title,
                            description = excluded.description,
                            assigned_specialist = excluded.assigned_specialist,
                            tool_name = excluded.tool_name,
                            status = excluded.status,
                            dependencies_json = excluded.dependencies_json,
                            inputs_json = excluded.inputs_json,
                            output_json = excluded.output_json,
                            confidence_score = excluded.confidence_score,
                            retry_count = excluded.retry_count
                        """,
                        (
                            step.step_id,
                            job_id,
                            step.step_index,
                            step.title,
                            step.description,
                            step.assigned_specialist,
                            step.tool_name,
                            step.status,
                            step.dependencies_json,
                            step.inputs_json,
                            step.output_json,
                            step.confidence_score,
                            step.retry_count,
                            step.created_at,
                        ),
                    )
                # Advance job status to EXECUTING
                cursor.execute(
                    "UPDATE jobs SET status = 'EXECUTING', updated_at = ? WHERE job_id = ?",
                    (current_iso_time(), job_id),
                )
        finally:
            if close_after:
                conn.close()

    def get_plan_steps(self, job_id: str) -> List[PlanStep]:
        """Retrieve ordered plan steps for a job."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM plan_steps WHERE job_id = ? ORDER BY step_index ASC",
                (job_id,),
            )
            rows = cursor.fetchall()
            cursor.close()
            return [
                PlanStep(
                    step_id=r["step_id"],
                    job_id=r["job_id"],
                    step_index=r["step_index"],
                    title=r["title"],
                    description=r["description"],
                    assigned_specialist=r["assigned_specialist"],
                    tool_name=r["tool_name"],
                    status=r["status"],
                    dependencies_json=r["dependencies_json"],
                    inputs_json=r["inputs_json"],
                    output_json=r["output_json"],
                    confidence_score=r["confidence_score"],
                    error_message=r["error_message"],
                    retry_count=r["retry_count"],
                    duration_ms=r["duration_ms"],
                    started_at=r["started_at"],
                    created_at=r["created_at"],
                    completed_at=r["completed_at"],
                )
                for r in rows
            ]
        finally:
            if close_after:
                conn.close()

    # =========================================================================
    # Safe Step Progression & Trace Commit
    # =========================================================================

    def complete_step_transaction(
        self,
        job_id: str,
        step_id: str,
        specialist_name: str,
        output_payload: Dict[str, Any],
        citations: List[Dict[str, Any]],
        confidence_score: Optional[float],
        duration_ms: Optional[int] = None,
        tokens_consumed: int = 0,
        cost_usd: float = 0.0,
        next_phase: Optional[str] = None,
        tool_name: Optional[str] = None,
        input_payload: Optional[Dict[str, Any]] = None,
        model_id: Optional[str] = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        """Atomically commit step completion, specialist execution trace, and audit log."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            now_iso = current_iso_time()
            out_json = json.dumps(output_payload)
            cit_json = json.dumps(citations)
            in_json = json.dumps(input_payload if input_payload is not None else {})
            exec_id = f"EXEC-{job_id}-{step_id}-{hashlib.sha256((in_json + out_json + now_iso).encode('utf-8')).hexdigest()[:8]}"

            with transaction_context(conn) as cursor:
                # 1. Update plan step
                cursor.execute(
                    """
                    UPDATE plan_steps
                    SET status = 'COMPLETED',
                        output_json = ?,
                        confidence_score = ?,
                        duration_ms = ?,
                        completed_at = ?
                    WHERE job_id = ? AND step_id = ?
                    """,
                    (out_json, confidence_score, duration_ms, now_iso, job_id, step_id),
                )

                # 2. Insert execution trace
                cursor.execute(
                    """
                    INSERT INTO specialist_executions (
                        execution_id, job_id, step_id, specialist_name, tool_name, input_payload,
                        output_payload, citations_json, confidence_score, duration_ms,
                        model_id, input_tokens, output_tokens, cost_usd, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        exec_id,
                        job_id,
                        step_id,
                        specialist_name,
                        tool_name,
                        in_json,
                        out_json,
                        cit_json,
                        confidence_score,
                        duration_ms,
                        model_id,
                        input_tokens,
                        output_tokens,
                        cost_usd,
                        now_iso,
                    ),
                )

                # 3. Insert audit log
                audit_event = json.dumps({
                    "step_id": step_id,
                    "specialist": specialist_name,
                    "confidence": confidence_score,
                })
                # Fetch virtual date from job
                cursor.execute("SELECT virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,))
                j_row = cursor.fetchone()
                v_date = j_row["virtual_clock_date"] if j_row else now_iso

                cursor.execute(
                    """
                    INSERT INTO action_audit_log (
                        job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at
                    ) VALUES (?, 'STEP_COMPLETED', 2, 'CONDUCTOR', ?, ?, ?, ?)
                    """,
                    (job_id, specialist_name, audit_event, v_date, now_iso),
                )

                # 4. Advance job metrics
                if next_phase:
                    cursor.execute(
                        """
                        UPDATE jobs
                        SET current_phase = ?,
                            total_tokens_consumed = total_tokens_consumed + ?,
                            total_cost_usd = total_cost_usd + ?,
                            updated_at = ?
                        WHERE job_id = ?
                        """,
                        (next_phase, tokens_consumed, cost_usd, now_iso, job_id),
                    )
                else:
                    cursor.execute(
                        """
                        UPDATE jobs
                        SET total_tokens_consumed = total_tokens_consumed + ?,
                            total_cost_usd = total_cost_usd + ?,
                            updated_at = ?
                        WHERE job_id = ?
                        """,
                        (tokens_consumed, cost_usd, now_iso, job_id),
                    )
            logger.info(f"Committed step completion: {step_id} by {specialist_name} (C={confidence_score})")
        finally:
            if close_after:
                conn.close()

    def fail_step_and_rollback(
        self,
        job_id: str,
        step_id: str,
        error_message: str,
        max_retries: int = 2,
    ) -> bool:
        """Handle step failure: increment retry count or mark FAILED and halt job."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            with transaction_context(conn) as cursor:
                cursor.execute(
                    "SELECT retry_count FROM plan_steps WHERE job_id = ? AND step_id = ?",
                    (job_id, step_id),
                )
                row = cursor.fetchone()
                retries = (row["retry_count"] if row else 0) + 1

                if retries <= max_retries:
                    # Retry step
                    cursor.execute(
                        """
                        UPDATE plan_steps
                        SET status = 'PENDING', retry_count = ?, error_message = ?
                        WHERE job_id = ? AND step_id = ?
                        """,
                        (retries, error_message, job_id, step_id),
                    )
                    return True  # Can retry
                else:
                    # Mark FAILED and halt job
                    cursor.execute(
                        """
                        UPDATE plan_steps
                        SET status = 'FAILED', retry_count = ?, error_message = ?
                        WHERE job_id = ? AND step_id = ?
                        """,
                        (retries, error_message, job_id, step_id),
                    )
                    cursor.execute(
                        "UPDATE jobs SET status = 'FAILED', updated_at = ? WHERE job_id = ?",
                        (current_iso_time(), job_id),
                    )
                    return False  # Failed permanently
        finally:
            if close_after:
                conn.close()

    # =========================================================================
    # Human Approval Gate (Tier 3 Non-Reversible Actions)
    # =========================================================================

    def stage_human_approval(
        self,
        job_id: str,
        step_id: str,
        action_type: str,
        proposed_payload: Dict[str, Any],
        risk_level: str = "CRITICAL",
    ) -> HumanApprovalRequest:
        """Stage an approval gate for a Tier 3 action and halt job execution."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            now_iso = current_iso_time()
            appr_id = f"APPR-{step_id}-{hashlib.sha256(now_iso.encode()).hexdigest()[:6]}"
            token_material = f"{appr_id}:{job_id}:{step_id}:{action_type}"
            token = "hmac_" + hmac.new(
                HMAC_SECRET.encode("utf-8"),
                token_material.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()[:24]

            payload_json = json.dumps(proposed_payload)

            with transaction_context(conn) as cursor:
                # 1. Block step
                cursor.execute(
                    "UPDATE plan_steps SET status = 'WAITING_APPROVAL' WHERE job_id = ? AND step_id = ?",
                    (job_id, step_id),
                )
                # 2. Block job
                cursor.execute(
                    "UPDATE jobs SET status = 'WAITING_FOR_APPROVAL', updated_at = ? WHERE job_id = ?",
                    (now_iso, job_id),
                )
                # 3. Insert human approval record
                cursor.execute(
                    """
                    INSERT INTO human_approvals (
                        approval_id, job_id, step_id, action_type, action_tier,
                        proposed_payload_json, risk_level, status, approval_token, created_at
                    ) VALUES (?, ?, ?, ?, 3, ?, ?, 'PENDING', ?, ?)
                    """,
                    (appr_id, job_id, step_id, action_type, payload_json, risk_level, token, now_iso),
                )
                # 4. Audit log
                cursor.execute(
                    """
                    INSERT INTO action_audit_log (
                        job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at
                    ) VALUES (?, 'APPROVAL_STAGED', 3, 'CONDUCTOR', 'APPROVAL_GATE', ?, ?, ?)
                    """,
                    (
                        job_id,
                        json.dumps({"approval_id": appr_id, "action_type": action_type}),
                        now_iso,
                        now_iso,
                    ),
                )

            logger.info(f"Staged Tier 3 human approval gate {appr_id} for step {step_id}")
            return HumanApprovalRequest(
                approval_id=appr_id,
                job_id=job_id,
                step_id=step_id,
                action_type=action_type,
                action_tier=3,
                proposed_payload_json=payload_json,
                risk_level=risk_level,  # type: ignore
                status="PENDING",
                approval_token=token,
                created_at=now_iso,
            )
        finally:
            if close_after:
                conn.close()

    def resolve_human_approval(
        self,
        approval_id: str,
        action: str,  # 'APPROVE', 'REJECT', 'MODIFY'
        approval_token: str,
        user_id: str,
        decision_reason: str,
        modified_payload: Optional[Dict[str, Any]] = None,
        apply_to_steps: bool = True,
        on_resolved: Optional[Callable[[sqlite3.Cursor], None]] = None,
    ) -> HumanApprovalRequest:
        """Process user decision on staged approval gate.

        By default the step and job rows are updated here (legacy behaviour: a rejection completes the job). The Conductor passes
        `apply_to_steps=False` and an `on_resolved(cursor)` callback that updates the steps itself; the callback runs inside the SAME transaction as
        the approval record, so the decision and its effect on the plan are stored together or not at all.
        """
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM human_approvals WHERE approval_id = ?", (approval_id,))
            row = cursor.fetchone()
            if not row:
                raise StateMachineError(f"Approval request '{approval_id}' not found")

            # Verify token
            if row["approval_token"] != approval_token:
                raise StateMachineError("Invalid cryptographic approval token")

            if row["status"] != "PENDING":
                raise StateMachineError(f"Approval is already resolved with status '{row['status']}'")

            now_iso = current_iso_time()
            new_status = "APPROVED" if action == "APPROVE" else ("REJECTED" if action == "REJECT" else "MODIFIED")
            job_id = row["job_id"]
            step_id = row["step_id"]

            with transaction_context(conn) as cur:
                # Update approval
                cur.execute(
                    """
                    UPDATE human_approvals
                    SET status = ?, decided_by = ?, decision_reason = ?, decided_at = ?
                    WHERE approval_id = ?
                    """,
                    (new_status, user_id, decision_reason, now_iso, approval_id),
                )

                if not apply_to_steps:
                    pass
                elif new_status in ("APPROVED", "MODIFIED"):
                    # Unblock step and job
                    cur.execute(
                        "UPDATE plan_steps SET status = 'RUNNING' WHERE job_id = ? AND step_id = ?",
                        (job_id, step_id),
                    )
                    cur.execute(
                        "UPDATE jobs SET status = 'EXECUTING', updated_at = ? WHERE job_id = ?",
                        (now_iso, job_id),
                    )
                else:
                    # Rejected: fail or skip step
                    cur.execute(
                        "UPDATE plan_steps SET status = 'SKIPPED', error_message = ? WHERE job_id = ? AND step_id = ?",
                        (f"Rejected by {user_id}: {decision_reason}", job_id, step_id),
                    )
                    cur.execute(
                        "UPDATE jobs SET status = 'COMPLETED', updated_at = ? WHERE job_id = ?",
                        (now_iso, job_id),
                    )

                # Audit log
                cur.execute(
                    """
                    INSERT INTO action_audit_log (
                        job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at
                    ) VALUES (?, ?, 3, 'HUMAN_USER', ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        "APPROVAL_REJECTED" if new_status == "REJECTED" else "APPROVAL_GRANTED",
                        user_id,
                        json.dumps({
                            "approval_id": approval_id,
                            "decision": new_status,
                            "reason": decision_reason,
                        }),
                        now_iso,
                        now_iso,
                    ),
                )
                if on_resolved is not None:
                    on_resolved(cur)

            return HumanApprovalRequest(
                approval_id=approval_id,
                job_id=job_id,
                step_id=step_id,
                action_type=row["action_type"],
                action_tier=row["action_tier"],
                proposed_payload_json=row["proposed_payload_json"],
                risk_level=row["risk_level"],
                status=new_status,  # type: ignore
                approval_token=approval_token,
                decided_by=user_id,
                decision_reason=decision_reason,
                decided_at=now_iso,
                created_at=row["created_at"],
            )
        finally:
            if close_after:
                conn.close()

    # =========================================================================
    # Crash Recovery & Step Rehydration Protocol
    # =========================================================================

    def rehydrate_active_jobs(self) -> List[Dict[str, Any]]:
        """Identify interrupted jobs, rollback in-flight actions, and rehydrate state."""
        conn = self._get_conn()
        close_after = self._external_conn is None
        try:
            cursor = conn.cursor()
            # 1. Identify active or blocked jobs
            cursor.execute(
                """
                SELECT job_id, job_prompt, current_phase, status, virtual_clock_date
                FROM jobs
                WHERE status IN ('EXECUTING', 'WAITING_FOR_APPROVAL', 'WAITING_HUMAN', 'WAITING_EVENT', 'PLANNING')
                """
            )
            active_jobs = cursor.fetchall()
            rehydrated = []

            for j in active_jobs:
                jid = j["job_id"]
                # 2. Retrieve steps
                cursor.execute(
                    """
                    SELECT step_id, step_index, title, assigned_specialist, status, dependencies_json, output_json, retry_count
                    FROM plan_steps
                    WHERE job_id = ?
                    ORDER BY step_index ASC
                    """,
                    (jid,),
                )
                steps = cursor.fetchall()

                # 3. Check for any in-flight uncommitted idempotency actions
                cursor.execute(
                    """
                    SELECT idempotency_key, action_type, target_entity_id
                    FROM idempotency_ledger
                    WHERE job_id = ? AND status = 'IN_PROGRESS'
                    """,
                    (jid,),
                )
                dangling_actions = cursor.fetchall()

                # Tier 3 actions left IN_PROGRESS are NOT touched here: when their step runs again the executor (amber/tools/executor.py)
                # looks for the side effect and either marks the action done or takes the claim over. Marking them FAILED here would
                # throw away the evidence that the action may already have happened.
                interrupted: List[Dict[str, Any]] = []
                with transaction_context(conn) as cur:
                    # A step left RUNNING was interrupted: it runs again, and the interruption is counted and logged.
                    for s in cur.execute(
                        "SELECT step_id, tool_name, retry_count, started_at FROM plan_steps WHERE job_id = ? AND status = 'RUNNING'", (jid,)
                    ).fetchall():
                        attempts = (s["retry_count"] or 0) + 1
                        gave_up = attempts > MAX_CRASH_RECOVERIES
                        cur.execute(
                            "UPDATE plan_steps SET status = ?, retry_count = ?, error_message = ? WHERE job_id = ? AND step_id = ?",
                            ("FAILED" if gave_up else "PENDING", attempts,
                             (f"interrupted by a crash {attempts} times; not run again" if gave_up else f"interrupted by a crash (attempt {attempts}); runs again"),
                             jid, s["step_id"]),
                        )
                        cur.execute(
                            "INSERT INTO action_audit_log (job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at) "
                            "VALUES (?, 'RECOVERED_AFTER_CRASH', 1, 'SYSTEM', 'RECOVERY', ?, ?, ?)",
                            (jid, json.dumps({"step_id": s["step_id"], "tool": s["tool_name"], "attempt": attempts, "started_at": s["started_at"],
                                              "outcome": "marked FAILED" if gave_up else "set back to PENDING"}), j["virtual_clock_date"], current_iso_time()),
                        )
                        interrupted.append({"step_id": s["step_id"], "tool": s["tool_name"], "attempt": attempts, "gave_up": gave_up})

                rehydrated.append({
                    "job_id": jid,
                    "prompt": j["job_prompt"],
                    "phase": j["current_phase"],
                    "status": j["status"],
                    "virtual_clock": j["virtual_clock_date"],
                    "steps_count": len(steps),
                    "dangling_actions_recovered": len(dangling_actions),   # Tier 3 actions left IN_PROGRESS, reconciled when their step runs again
                    "interrupted_steps": interrupted,
                })
                logger.info(f"Rehydrated job {jid} ({len(steps)} steps, {len(interrupted)} interrupted, {len(dangling_actions)} actions to reconcile)")

            cursor.close()
            return rehydrated
        finally:
            if close_after:
                conn.close()
