"""Unified Business Logic and Orchestration Service for Amber Computer.

A thin facade: it keeps the REST/MCP/UI return shapes and delegates the work to

- ``Planner``   : request -> validated plan (LLM, template fallback, or an honest CANNOT_PLAN)
- ``Conductor`` : the generic loop that runs any plan, with all state in SQLite
- ``DiscreteEventSimulator`` : the virtual clock and scheduled events
- WebSocket broadcasting and artifact generation from stored step outputs

The service holds no job state in memory, so a restart loses nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from amber.conductor.llm_planner import Planner
from amber.conductor.loop import Conductor, RunResult, TickResult
from amber.config import is_offline
from amber.core.db import (
    DEFAULT_DB_PATH,
    get_db_connection,
    init_db,
    run_wal_checkpoint,
    verify_db_integrity,
)
from amber.core.idempotency import (
    IdempotencyConflictError,
    claim_idempotency_slot,
    commit_idempotency,
)
from amber.core.models import ProjectArtifact, current_iso_time
from amber.core.simulator import (
    DiscreteEventSimulator,
    SimulationAdvanceResult,
)
from amber.conductor.approval_view import build_view as build_approval_view
from amber.conductor.escalation_view import build_view as build_escalation_view
from amber.core.state_machine import ApprovalNotFound, EscalationNotFound, JobStateMachine, StateMachineError
from amber.data.project_store import ProjectContext

logger = logging.getLogger("amber.core.service")

TEST_APPROVER = "TEST-AUTO-APPROVER (simulated, test mode only)"


def test_mode() -> bool:
    return os.getenv("AMBER_TEST_MODE", "").strip().lower() in ("1", "true", "yes")


class AutoApproveDisabledError(StateMachineError):
    """`auto_approve_tier3` is a test helper; a person must approve irreversible actions."""


class _OfflineLLM:
    """LLM stand-in for deterministic mode."""

    enabled = False

    def complete_json(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover - guarded by `enabled`
        from amber.llm.types import LLMError

        raise LLMError("config", "no LLM provider is configured (deterministic mode)")


class AmberService:
    """Singleton service orchestrating jobs, simulation, conductor, and persistence."""

    def __init__(self, db_path: Optional[str] = None, force_offline: Optional[bool] = None):
        self.db_path = db_path or os.getenv("AMBER_DB_PATH", DEFAULT_DB_PATH)
        # None -> follow AMBER_OFFLINE_MODE (default: not offline). Tests set AMBER_OFFLINE_MODE=1 in conftest.py.
        self.force_offline = is_offline() if force_offline is None else force_offline

        init_db(self.db_path)

        self.state_machine = JobStateMachine(db_path=self.db_path)
        self.simulator = DiscreteEventSimulator(db_path=self.db_path)

        if self.force_offline:
            self.llm: Any = _OfflineLLM()
        else:
            from amber.llm.client import LLMClient

            self.llm = LLMClient.from_env(db_path=self.db_path)
        self.conductor = Conductor(db_path=self.db_path, llm=self.llm, emit=self._emit_thought)
        self.conductor.register_events(self.simulator)      # events the clock delivers now change the work (4.1)

        # WebSocket broadcast subscribers: List of async callables
        self._ws_listeners: Set[Callable[[str, Dict[str, Any]], Any]] = set()

    # =========================================================================
    # WebSocket Event Broadcasting
    # =========================================================================

    def register_ws_listener(self, listener: Callable[[str, Dict[str, Any]], Any]) -> None:
        """Register a callback to receive real-time events for a job."""
        self._ws_listeners.add(listener)

    def unregister_ws_listener(self, listener: Callable[[str, Dict[str, Any]], Any]) -> None:
        """Unregister a WebSocket callback."""
        self._ws_listeners.discard(listener)

    def broadcast_event(self, job_id: str, event_data: Dict[str, Any]) -> None:
        """Dispatch event payload to all registered listeners."""
        for listener in list(self._ws_listeners):
            try:
                listener(job_id, event_data)
            except Exception as exc:
                logger.error(f"Error broadcasting WebSocket event: {exc}")

    def _emit_thought(self, job_id: str, step_id: Optional[str], component: str, thought_type: str, message: str, metadata: Dict[str, Any]) -> None:
        self.broadcast_event(job_id, {
            "type": "AGENT_THOUGHT_STREAM", "job_id": job_id, "step_id": step_id, "specialist": component.upper(),
            "thought_type": thought_type, "chunk": message, "metadata": metadata or {}, "timestamp": current_iso_time(),
        })

    def _broadcast_ticks(self, job_id: str, run: RunResult) -> None:
        """One STEP_UPDATED per step the loop touched, plus APPROVAL_REQUIRED / ESCALATION events."""
        for tick in run.ticks:
            if tick.step_id and tick.action in ("STEP_COMPLETED", "WAITING_APPROVAL", "WAITING_HUMAN", "STEP_FAILED", "REPLANNED", "RETRYING"):
                step = self._step_row(job_id, tick.step_id)
                self.broadcast_event(job_id, {
                    "type": "STEP_UPDATED", "job_id": job_id, "step_id": tick.step_id, "status": step["status"] if step else tick.action,
                    "confidence_score": step["confidence_score"] if step else None, "duration_ms": step["duration_ms"] if step else None,
                    "timestamp": current_iso_time(),
                })
            if tick.action == "WAITING_APPROVAL" and tick.approval_id:
                pending = self._approval_event(job_id, tick.approval_id)
                if pending:
                    self.broadcast_event(job_id, pending)
            if tick.action == "WAITING_HUMAN" and tick.escalation_id:
                self.broadcast_event(job_id, {"type": "ESCALATION_CREATED", "job_id": job_id, "escalation_id": tick.escalation_id,
                                              "step_id": tick.step_id, "detail": tick.detail, "timestamp": current_iso_time()})
        if run.job_status == "COMPLETED":
            self.broadcast_event(job_id, {"type": "JOB_COMPLETED", "job_id": job_id, "status": "COMPLETED", "timestamp": current_iso_time()})

    def _step_row(self, job_id: str, step_id: str) -> Optional[Dict[str, Any]]:
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute("SELECT * FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, step_id)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def _approval_event(self, job_id: str, approval_id: str) -> Optional[Dict[str, Any]]:
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute("SELECT * FROM human_approvals WHERE approval_id = ?", (approval_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        payload = json.loads(row["proposed_payload_json"] or "{}")
        return {
            "type": "APPROVAL_REQUIRED", "job_id": job_id, "approval_id": approval_id, "action_type": row["action_type"], "action_tier": 3,
            "expires_at": row["expires_at"], "cost_usd": payload.get("total_amount_usd"), "vendor": payload.get("vendor"),
            "lead_time_weeks": payload.get("lead_time_weeks"), "float_days": payload.get("float_days"), "summary": payload.get("summary"),
            "citations": payload.get("verifiable_citations", []), "timestamp": row["created_at"],
        }

    # =========================================================================
    # Job Lifecycle
    # =========================================================================

    def create_job(
        self,
        prompt: str,
        project_id: str = "project-alpha",
        initial_virtual_date: Optional[str] = None,
        autonomous_mode: bool = False,
    ) -> Dict[str, Any]:
        """Create and plan a new construction management job from natural language.

        The planner returns a plan, or CANNOT_PLAN: then the job is created in WAITING_HUMAN with an escalation that lists
        exactly what is needed. A job never silently runs a default plan.
        """
        project = ProjectContext.load(project_id)
        v_date = initial_virtual_date or f"{project.baseline_date}T08:00:00Z"
        job_id = f"job-{project_id}-{datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6]}"

        created_job = self.state_machine.create_job(job_id=job_id, prompt=prompt, virtual_clock_date=v_date, project_id=project_id)
        outcome = Planner.plan(prompt, project=project, virtual_date=v_date, llm=self.llm, job_id=job_id, db_path=self.db_path)

        if outcome.status == "PLANNED" and outcome.plan is not None:
            self.conductor.start(job_id, outcome.plan)
            step_count = len(outcome.plan.steps)
        else:
            step_count = 0
            only_llm = bool(outcome.needed) and all(n.key == "llm_planner" for n in outcome.needed)
            options = sorted({a for n in outcome.needed for a in n.suggested_actions})
            self.conductor.create_job_escalation(
                job_id, "CANNOT_PLAN" if only_llm else "MISSING_CONTEXT", outcome.reason,
                next((n.question for n in outcome.needed if n.question), outcome.reason), options,
                [n.model_dump() for n in outcome.needed],
            )

        # Queue seed timeline events for this job in the simulator
        for mailbox_doc in project.documents_of_type("mailbox"):
            mailbox_file = project.root / mailbox_doc["path"]
            try:
                self.simulator.load_seed_mailbox_events(mailbox_file, job_id=job_id)
            except Exception as e:
                logger.warning(f"Failed to load mailbox events for {job_id}: {e}")

        if autonomous_mode and outcome.status == "PLANNED":
            self.execute_job(job_id, auto_approve_tier3=False)

        row = self.state_machine.get_job(job_id)
        return {
            "job_id": job_id,
            "prompt": prompt,
            "project_id": project_id,
            "status": row.status if row else "PLANNING",
            "current_phase": row.current_phase if row else "INGESTION",
            "virtual_clock_date": v_date,
            "total_tokens_consumed": row.total_tokens_consumed if row else 0,
            "total_cost_usd": row.total_cost_usd if row else 0.0,
            "step_count": step_count,
            "created_at": created_job.created_at,
            "planning": {
                "status": outcome.status,
                "source": outcome.source,
                "template": outcome.plan.template if outcome.plan else None,
                "goal_summary": outcome.plan.goal_summary if outcome.plan else None,
                "assumptions": outcome.plan.assumptions if outcome.plan else [],
                "reason": outcome.reason,
                "needed": [n.model_dump() for n in outcome.needed],
                "notes": outcome.notes,
                "model_id": outcome.model_id,
            },
        }

    def _resolve_job_id(self, job_id: str) -> Optional[str]:
        """The job with exactly this id, or None. There is no search by part of an id: a job id names one job."""
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute("SELECT job_id FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return row["job_id"] if row else None
        finally:
            conn.close()

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Full job detail read straight from SQLite: steps, plan version, pending approval and open escalations."""
        real_id = self._resolve_job_id(job_id)
        if real_id is None:
            return None
        job_id = real_id
        conn = get_db_connection(self.db_path)
        try:
            job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            steps_data: List[Dict[str, Any]] = []
            for r in conn.execute("SELECT * FROM plan_steps WHERE job_id = ? ORDER BY step_index ASC", (job_id,)):
                meta = json.loads(r["meta_json"] or "{}")
                steps_data.append({
                    "step_id": r["step_id"],
                    "step_index": r["step_index"],
                    "title": r["title"],
                    "description": r["description"],
                    "assigned_specialist": r["assigned_specialist"],
                    "tool_name": r["tool_name"],
                    "tier": meta.get("tier"),
                    "kind": meta.get("kind", "tool"),
                    "status": r["status"],
                    "confidence_score": r["confidence_score"],
                    "dependencies": json.loads(r["dependencies_json"] or "[]"),
                    "output": json.loads(r["output_json"]) if r["output_json"] else None,
                    "summary": r["summary"],
                    "error_message": r["error_message"],
                    "duration_ms": r["duration_ms"],
                    "completed_at": r["completed_at"],
                })
            appr = conn.execute("SELECT approval_id FROM human_approvals WHERE job_id = ? AND status = 'PENDING' LIMIT 1", (job_id,)).fetchone()
            escalations = [
                {"escalation_id": e["escalation_id"], "step_id": e["step_id"], "type": e["escalation_type"], "blocker": e["blocker"],
                 "question": e["question"], "options": json.loads(e["options_json"] or "[]"), "evidence": json.loads(e["evidence_json"] or "[]"),
                 "status": e["status"], "created_at": e["created_at"]}
                for e in conn.execute("SELECT * FROM escalations WHERE job_id = ? AND status = 'OPEN' ORDER BY created_at", (job_id,))
            ]
            completed = sum(1 for s in steps_data if s["status"] == "COMPLETED")
            return {
                "job_id": job["job_id"],
                "prompt": job["job_prompt"],
                "project_id": job["project_id"],
                "status": job["status"],
                "current_phase": job["current_phase"],
                "virtual_clock_date": job["virtual_clock_date"],
                "plan_version": job["plan_version"],
                "replan_count": job["replan_count"],
                "total_tokens_consumed": job["total_tokens_consumed"],
                "total_cost_usd": job["total_cost_usd"],
                "step_count": len(steps_data),
                "completed_step_count": completed,
                "steps": steps_data,
                "active_approval_id": appr["approval_id"] if appr else None,
                "open_escalations": escalations,
                "created_at": job["created_at"],
                "updated_at": job["updated_at"],
            }
        finally:
            conn.close()

    def list_jobs(
        self,
        status: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """List all jobs with pagination and optional status filter."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            if status:
                cursor.execute("SELECT COUNT(*) as cnt FROM jobs WHERE status = ?", (status,))
                total = cursor.fetchone()["cnt"]
                cursor.execute("SELECT * FROM jobs WHERE status = ? ORDER BY created_at DESC LIMIT ? OFFSET ?", (status, limit, offset))
            else:
                cursor.execute("SELECT COUNT(*) as cnt FROM jobs")
                total = cursor.fetchone()["cnt"]
                cursor.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset))

            rows = cursor.fetchall()
            items: List[Dict[str, Any]] = []
            for r in rows:
                j_id = r["job_id"]
                cursor.execute("SELECT COUNT(*) as total_s, SUM(CASE WHEN status='COMPLETED' THEN 1 ELSE 0 END) as comp_s FROM plan_steps WHERE job_id = ?", (j_id,))
                stats = cursor.fetchone()
                items.append({
                    "job_id": j_id,
                    "prompt": r["job_prompt"],
                    "status": r["status"],
                    "current_phase": r["current_phase"],
                    "virtual_clock_date": r["virtual_clock_date"],
                    "total_tokens_consumed": r["total_tokens_consumed"],
                    "total_cost_usd": r["total_cost_usd"],
                    "step_count": stats["total_s"] if stats else 0,
                    "completed_step_count": stats["comp_s"] if stats and stats["comp_s"] else 0,
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                })
            return {"items": items, "total": total, "limit": limit, "offset": offset}
        finally:
            conn.close()

    def get_step_detail(self, job_id: str, step_id: str) -> Optional[Dict[str, Any]]:
        """Granular step detail: output, the inputs actually used, and verifiable citations."""
        conn = get_db_connection(self.db_path)
        try:
            step_row = conn.execute("SELECT * FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, step_id)).fetchone()
            if not step_row:
                return None
            citations: List[Dict[str, Any]] = []
            used_inputs: Optional[Dict[str, Any]] = None
            for er in conn.execute("SELECT * FROM specialist_executions WHERE job_id = ? AND step_id = ? ORDER BY created_at", (job_id, step_id)):
                citations.extend(json.loads(er["citations_json"]) if er["citations_json"] else [])
                used_inputs = json.loads(er["input_payload"]) if er["input_payload"] else None
            meta = json.loads(step_row["meta_json"] or "{}")
            return {
                "step_id": step_id,
                "job_id": job_id,
                "step_index": step_row["step_index"],
                "title": step_row["title"],
                "assigned_specialist": step_row["assigned_specialist"],
                "tool_name": step_row["tool_name"],
                "tier": meta.get("tier"),
                "status": step_row["status"],
                "confidence_score": step_row["confidence_score"],
                "duration_ms": step_row["duration_ms"],
                "summary": step_row["summary"],
                "error_message": step_row["error_message"],
                "why": step_row["description"],
                "inputs": used_inputs if used_inputs is not None else json.loads(step_row["inputs_json"] or "{}"),
                "output": json.loads(step_row["output_json"]) if step_row["output_json"] else {},
                "citations": citations,
            }
        finally:
            conn.close()

    # =========================================================================
    # Step Execution & Orchestration
    # =========================================================================

    def _check_auto_approve(self, auto_approve_tier3: bool) -> bool:
        """auto_approve_tier3 only exists for tests (AMBER_TEST_MODE=1); in real use a person approves."""
        if not auto_approve_tier3:
            return False
        if not test_mode():
            raise AutoApproveDisabledError(
                "auto_approve_tier3 is disabled: irreversible actions need a named human to approve them at the approval gate."
            )
        return True

    def _auto_approve_pending(self, job_id: str, run: RunResult) -> RunResult:
        """Test helper: approve every gate as a clearly labelled simulated user, then keep running."""
        for _ in range(10):
            if not run.pending_approval_id or run.job_status != "WAITING_FOR_APPROVAL":
                break
            self.conductor.approve(job_id, run.pending_approval_id, "APPROVE", TEST_APPROVER, "auto-approved by the test helper")
            nxt = self.conductor.run_until_blocked(job_id)
            self._broadcast_ticks(job_id, nxt)
            run.ticks.extend(nxt.ticks)
            run.job_status, run.pending_approval_id, run.escalation_id = nxt.job_status, nxt.pending_approval_id, nxt.escalation_id
        return run

    def execute_job(
        self,
        job_id: str,
        auto_approve_tier3: bool = False,
    ) -> Dict[str, Any]:
        """Advance the job until an approval gate, a question for a human, a failure, or completion."""
        auto = self._check_auto_approve(auto_approve_tier3)
        job_id = self._resolve_job_id(job_id) or job_id
        run = self.conductor.run_until_blocked(job_id)
        self._broadcast_ticks(job_id, run)
        if auto:
            run = self._auto_approve_pending(job_id, run)
        self._synthesize_artifacts(job_id)

        executed = run.executed
        return {
            "job_id": job_id,
            "status": run.job_status,
            "steps_executed": len(executed),
            "executed_steps": [self._executed_entry(job_id, t) for t in executed],
            "pending_approval": run.pending_approval_id if run.job_status == "WAITING_FOR_APPROVAL" else None,
            "escalation_id": run.escalation_id if run.job_status == "WAITING_HUMAN" else None,
        }

    def _executed_entry(self, job_id: str, tick: TickResult) -> Dict[str, Any]:
        step = self._step_row(job_id, tick.step_id) if tick.step_id else None
        return {
            "step_id": tick.step_id,
            "title": step["title"] if step else None,
            "status": step["status"] if step else tick.action,
            "confidence_score": step["confidence_score"] if step else None,
        }

    def execute_single_step(
        self,
        job_id: str,
        step_id: Optional[str] = None,
        auto_approve_tier3: bool = False,
    ) -> Dict[str, Any]:
        """Run the next ready step of the plan (one tick of the conductor loop)."""
        self._check_auto_approve(auto_approve_tier3)
        job_id = self._resolve_job_id(job_id) or job_id
        nxt = self.conductor.peek_next(job_id)
        if step_id and nxt != step_id:
            return {"job_id": job_id, "message": f"Step {step_id} is not the next ready step (next: {nxt or 'none'})", "step": None}
        tick = self.conductor.tick(job_id)
        run = RunResult(job_id=job_id, job_status=tick.job_status, ticks=[tick], pending_approval_id=tick.approval_id, escalation_id=tick.escalation_id)
        self._broadcast_ticks(job_id, run)
        self._synthesize_artifacts(job_id)
        if not tick.step_id or tick.action in ("IDLE", "BLOCKED", "JOB_COMPLETED", "JOB_FAILED"):
            return {"job_id": job_id, "message": tick.detail or "No steps ready for execution", "status": tick.job_status, "step": None}
        step = self._step_row(job_id, tick.step_id) or {}
        return {
            "job_id": job_id,
            "step_id": tick.step_id,
            "status": step.get("status", tick.action),
            "confidence_score": step.get("confidence_score"),
            "output": json.loads(step["output_json"]) if step.get("output_json") else None,
        }

    # =========================================================================
    # Tier 3 Human Approval Gate
    # =========================================================================

    def approve_action(
        self,
        job_id: str,
        approval_id: str,
        action: str = "APPROVE",
        user_id: str = "",
        decision_reason: str = "",
        human_code: Optional[str] = None,
        require_code: bool = False,
    ) -> Dict[str, Any]:
        """Record a human decision on ONE approval of ONE job.

        The approval is found by exact `(job_id, approval_id)`; an approval of another job is "not found" here. There is no search by token, no
        "newest pending approval" and no default reason. The signing token never leaves the server. `require_code=True` is for an agent recording the
        decision of a person (MCP): the human approval code from the approval card must be given. Raises `ApprovalNotFound` (unknown job or approval),
        `ApprovalConflict` (already decided, expired, withdrawn, changed) or `StateMachineError` (wrong or missing code).
        """
        if not (user_id or "").strip():
            raise StateMachineError("Say who is deciding (decided_by): the decision is logged with a name.")
        action = (action or "").upper()
        if action not in ("APPROVE", "REJECT"):
            raise StateMachineError("action must be APPROVE or REJECT")
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute("SELECT * FROM human_approvals WHERE approval_id = ? AND job_id = ?", (approval_id, job_id)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApprovalNotFound(f"Approval '{approval_id}' not found for job '{job_id}'")
        target_step_id, action_type = row["step_id"], row["action_type"]

        is_approve = action == "APPROVE"
        self.conductor.approve(job_id, approval_id, action, user_id.strip(), decision_reason or "", human_code=human_code, require_code=require_code)
        self.broadcast_event(job_id, {
            "type": "STEP_UPDATED", "job_id": job_id, "step_id": target_step_id, "status": "COMPLETED" if is_approve else "SKIPPED",
            "timestamp": current_iso_time(),
        })
        if not is_approve:
            self.broadcast_event(job_id, {"type": "JOB_REJECTED", "job_id": job_id, "status": "REJECTED", "step_id": target_step_id,
                                          "timestamp": current_iso_time()})

        # Continue: after an approval the guarded action runs; after a rejection the job finishes with its report.
        run = self.conductor.run_until_blocked(job_id)
        self._broadcast_ticks(job_id, run)
        self._synthesize_artifacts(job_id)

        conn = get_db_connection(self.db_path)
        try:
            decided = conn.execute("SELECT payload_hash FROM human_approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            payload_hash = (decided["payload_hash"] if decided else None) or ""
            idemp_key = hashlib.sha256(f"{action_type}:{target_step_id}:{approval_id}:{payload_hash}".encode("utf-8")).hexdigest()
            try:
                claim_idempotency_slot(
                    conn=conn, idempotency_key=idemp_key, job_id=job_id, action_type=action_type,
                    target_entity_id=target_step_id, payload_hash=payload_hash,
                )
                commit_idempotency(
                    conn=conn, idempotency_key=idemp_key,
                    result_payload={"approval_id": approval_id, "status": "APPROVED" if is_approve else "REJECTED",
                                    "action_type": action_type, "decided_by": user_id},
                )
            except IdempotencyConflictError as ice:
                logger.warning(f"Idempotency ledger conflict for key {idemp_key}: {ice}")
            except Exception as ex:
                logger.warning(f"Error persisting idempotency ledger: {ex}")

            log_row = conn.execute("SELECT log_id FROM action_audit_log WHERE job_id = ? ORDER BY log_id DESC LIMIT 1", (job_id,)).fetchone()
            return {
                "approval_id": approval_id,
                "job_id": job_id,
                "status": "APPROVED" if is_approve else "REJECTED",
                "decided_by": user_id.strip(),
                "payload_hash": payload_hash,
                "executed_action": action_type,
                "idempotency_key": idemp_key,
                "committed_at": current_iso_time(),
                "audit_log_id": log_row["log_id"] if log_row else None,
                "job_status": run.job_status,
            }
        finally:
            conn.close()

    def get_approval(self, job_id: str, approval_id: str, include_code: bool = False) -> Dict[str, Any]:
        """The approval card for one approval of one job (5.4). `include_code` is True only for the routes behind the approval card itself."""
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute("SELECT * FROM human_approvals WHERE approval_id = ? AND job_id = ?", (approval_id, job_id)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApprovalNotFound(f"Approval '{approval_id}' not found for job '{job_id}'")
        return build_approval_view(self.db_path, row, include_code=include_code)

    def get_pending_approval(self, job_id: str, include_code: bool = True) -> Optional[Dict[str, Any]]:
        """The approval of exactly this job that waits for a human (None if there is none). Behind the approval card, so it carries the human code."""
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute("SELECT * FROM human_approvals WHERE job_id = ? AND status = 'PENDING' ORDER BY created_at DESC, rowid DESC LIMIT 1", (job_id,)).fetchone()
        finally:
            conn.close()
        return build_approval_view(self.db_path, row, include_code=include_code) if row else None

    # =========================================================================
    # Escalations: questions the agent could not answer alone
    # =========================================================================

    def get_escalations(self, job_id: str, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every escalation of exactly this job (newest first), each with its evidence, confidence breakdown and structured options."""
        if self._resolve_job_id(job_id) is None:
            raise EscalationNotFound(f"Job '{job_id}' not found")
        conn = get_db_connection(self.db_path)
        try:
            rows = conn.execute("SELECT * FROM escalations WHERE job_id = ? ORDER BY created_at DESC, rowid DESC", (job_id,)).fetchall()
        finally:
            conn.close()
        views = [build_escalation_view(r) for r in rows]
        return [v for v in views if status is None or v["status"] == status.upper()]

    def get_escalation(self, job_id: str, escalation_id: str) -> Dict[str, Any]:
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute("SELECT * FROM escalations WHERE escalation_id = ? AND job_id = ?", (escalation_id, job_id)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise EscalationNotFound(f"Escalation '{escalation_id}' not found for job '{job_id}'")
        return build_escalation_view(row)

    def answer_escalation(self, job_id: str, escalation_id: str, answered_by: str, option_id: Optional[str] = None, decision: Optional[str] = None,
                          value: Optional[str] = None, inputs: Optional[Dict[str, Any]] = None, via: str = "api") -> Dict[str, Any]:
        """A person's answer: pick one of the offered options (`option_id`) or name a decision, add a `value` (the reply to a question, or the text
        that completes a request that could not be planned) and optional new `inputs` for the step. The conductor applies it and the job goes on.

        Answering is not an approval of a Tier 3 action, so an agent may do it when the person lets it; the actor is recorded with `via`."""
        if not (answered_by or "").strip():
            raise StateMachineError("Say who is answering (answered_by): the answer is logged with a name.")
        card = self.get_escalation(job_id, escalation_id)
        if card["status"] != "OPEN":
            raise StateMachineError(f"Escalation '{escalation_id}' is already {card['status']}")
        if option_id:
            option = next((o for o in card["options"] if o["option_id"] == option_id), None)
            if option is None:
                raise StateMachineError(f"'{option_id}' is not one of the options: {[o['option_id'] for o in card['options']]}")
            decision = option["decision"]
        decision = (decision or "retry").lower()
        allowed = {o["decision"] for o in card["options"]}
        if decision not in allowed:
            raise StateMachineError(f"'{decision}' is not offered for this question. Offered: {sorted(allowed)}")
        who = f"{answered_by.strip()} (via {via})" if via != "api" else answered_by.strip()
        answer: Dict[str, Any] = {"decision": decision, "option_id": option_id, "value": value, "inputs": inputs or {}, "via": via}

        if card["step_id"] is None:               # a question about the whole job: the request could not be planned
            result = self._answer_job_level(job_id, card, decision, value, who, answer)
        else:
            result = self.conductor.answer_escalation(job_id, escalation_id, answer, answered_by=who)
            if decision != "abort":
                run = self.conductor.run_until_blocked(job_id)
                self._broadcast_ticks(job_id, run)
                self._synthesize_artifacts(job_id)
                result["job_status"] = run.job_status
        result["escalation"] = self.get_escalation(job_id, escalation_id)
        return result

    def _answer_job_level(self, job_id: str, card: Dict[str, Any], decision: str, value: Optional[str], who: str, answer: Dict[str, Any]) -> Dict[str, Any]:
        """The request could not be planned. `retry` plans it again with the person's text added; `abort` cancels."""
        if decision == "abort":
            out = self.conductor.answer_escalation(job_id, card["escalation_id"], answer, answered_by=who)
            out["job_status"] = "CANCELLED"
            return out
        conn = get_db_connection(self.db_path)
        try:
            job = conn.execute("SELECT job_prompt, project_id, virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        finally:
            conn.close()
        prompt = (job["job_prompt"] + (" " + value.strip() if value and value.strip() else "")).strip()
        project = ProjectContext.load(job["project_id"])
        outcome = Planner.plan(prompt, project=project, virtual_date=job["virtual_clock_date"], llm=self.llm, job_id=job_id, db_path=self.db_path)
        out = self.conductor.answer_escalation(job_id, card["escalation_id"], answer, answered_by=who)
        conn = get_db_connection(self.db_path)
        try:
            with conn:
                conn.execute("UPDATE jobs SET job_prompt = ? WHERE job_id = ?", (prompt, job_id))
        finally:
            conn.close()
        if outcome.status == "PLANNED" and outcome.plan is not None:
            self.conductor.start(job_id, outcome.plan)
            run = self.conductor.run_until_blocked(job_id)
            self._broadcast_ticks(job_id, run)
            self._synthesize_artifacts(job_id)
            out["job_status"] = run.job_status
            out["planned"] = True
        else:
            options = sorted({a for n in outcome.needed for a in n.suggested_actions})
            self.conductor.create_job_escalation(
                job_id, "MISSING_CONTEXT", outcome.reason, next((n.question for n in outcome.needed if n.question), outcome.reason), options,
                [n.model_dump() for n in outcome.needed])
            out["job_status"] = "WAITING_HUMAN"
            out["planned"] = False
        return out

    # =========================================================================
    # Virtual Simulation Clock & Time Stepping
    # =========================================================================

    def advance_time(self, days: int = 1, job_id: Optional[str] = None, run_follow_ups: bool = True) -> Dict[str, Any]:
        """Advance the discrete event simulation clock by N calendar days.

        Events that come due are handled by `Conductor.on_event` (see amber/conductor/events.py): each answers what it did, and the follow-up steps
        it added are then run (until an approval gate or a question for a human) unless `run_follow_ups=False`. `handled_events` and
        `re_evaluations_triggered` come from what the handlers actually did."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            if job_id:
                cursor.execute("SELECT job_id FROM jobs WHERE job_id = ?", (job_id,))
                if not cursor.fetchone():
                    self.state_machine.create_job(job_id, f"Job {job_id}", self._default_virtual_date())
            else:
                cursor.execute("SELECT job_id FROM jobs ORDER BY created_at DESC LIMIT 1")
                row = cursor.fetchone()
                if row:
                    job_id = row["job_id"]
                else:
                    job_id = "job-alpha-001"
                    self.state_machine.create_job(job_id, "Baseline Job", self._default_virtual_date())
        finally:
            conn.close()

        sim_res: SimulationAdvanceResult = self.simulator.advance_time(
            days=days,
            job_id=job_id,
        )

        # Broadcast time advance event
        self.broadcast_event(
            job_id or "global",
            {
                "type": "SIMULATION_TIME_ADVANCED",
                "new_virtual_date": sim_res.current_virtual_time,
                "advanced_days": days,
                "events_triggered": len(sim_res.dequeued_events),
                "timestamp": current_iso_time(),
            },
        )

        follow_ups: Dict[str, Any] = {}
        if run_follow_ups:
            for jid in dict.fromkeys(h["job_id"] for h in sim_res.handled_events if h.get("steps_added") or h.get("run_job")):
                follow_ups[jid] = self.execute_job(jid)
        return {
            "previous_virtual_time": sim_res.previous_virtual_time,
            "current_virtual_time": sim_res.current_virtual_time,
            "advanced_days": days,
            "dequeued_events": [e.model_dump() for e in sim_res.dequeued_events],
            "handled_events": sim_res.handled_events,
            "follow_ups": follow_ups,
            "re_evaluations_triggered": list(dict.fromkeys(r for h in sim_res.handled_events for r in h.get("re_evaluations", []))),
        }

    def get_simulation_state(self, job_id: Optional[str] = None) -> Dict[str, Any]:
        """Return the current simulation clock, elapsed days, and pending events."""
        return self.simulator.get_simulation_state(job_id=job_id)

    # =========================================================================
    # Mid-Execution Crash & Rehydration Recovery
    # =========================================================================

    def crash_job(self, job_id: str) -> Dict[str, Any]:
        """Development only: make THIS PROCESS DIE (`os._exit`) during the next step of the job, to show a real restart.

        Refused unless the server was started with AMBER_ENABLE_CRASH_ENDPOINT=1. The job is run on a background thread and the process
        dies right after the next step's tool has run and before its result is committed. Nothing is faked: after the restart the interrupted
        step is found RUNNING in SQLite and runs again (see `startup_recovery`).
        """
        from amber.core import faults

        job_id = self._resolve_job_id(job_id) or job_id
        next_step = self.conductor.peek_next(job_id)
        if next_step is None:
            row = self.state_machine.get_job(job_id)
            raise StateMachineError(f"Job {job_id} has no step ready to run, so there is nothing to interrupt (status: {row.status if row else 'unknown'})")
        faults.arm(job_id, "after")
        run_wal_checkpoint(self.db_path, mode="TRUNCATE")
        threading.Thread(target=self.execute_job, args=(job_id,), name=f"crash-{job_id}", daemon=True).start()
        return {
            "armed": True,
            "job_id": job_id,
            "will_die_during_step": next_step,
            "message": f"The server process will exit during step {next_step} of job {job_id}. Start it again on the same database: the interrupted step is picked up from SQLite.",
            "timestamp": current_iso_time(),
        }

    def startup_recovery(self, resume: Optional[bool] = None) -> Dict[str, Any]:
        """Run once when the server (or a worker) starts: put interrupted steps back in line and, unless told otherwise, carry on with the jobs
        that were executing. `AMBER_RESUME_ON_START=auto` (default) resumes them in the background; `manual` leaves them for POST .../recover and
        .../execute. Jobs that were waiting for a human stay waiting: their approvals and questions are in SQLite."""
        resume = (os.getenv("AMBER_RESUME_ON_START", "auto").strip().lower() != "manual") if resume is None else resume
        rehydrated = self.state_machine.rehydrate_active_jobs()
        resumed: List[str] = []
        for j in rehydrated:
            if j["status"] == "EXECUTING" and resume:
                resumed.append(j["job_id"])
                threading.Thread(target=self.execute_job, args=(j["job_id"],), name=f"resume-{j['job_id']}", daemon=True).start()
        waiting = [j["job_id"] for j in rehydrated if j["status"] in ("WAITING_FOR_APPROVAL", "WAITING_HUMAN", "WAITING_EVENT")]
        logger.info("startup recovery: %d active job(s), %d resumed, %d waiting for a human", len(rehydrated), len(resumed), len(waiting))
        return {"jobs": rehydrated, "resumed": resumed, "waiting_for_human": waiting, "resume_mode": "auto" if resume else "manual"}

    def recover_job(self, job_id: str) -> Dict[str, Any]:
        """Pick a job up again from SQLite alone. A plan is never made again for a job that has one.

        * an interrupted step goes back to PENDING and runs again (Tier 3 actions cannot repeat: idempotency ledger);
        * a plan that was stored but never started is started from the stored plan;
        * only a job that has no plan at all (it was still being planned) is planned, from its stored prompt.
        """
        job_id = self._resolve_job_id(job_id) or job_id
        self.state_machine.rehydrate_active_jobs()
        db_job = self.state_machine.get_job(job_id)
        if not db_job:
            raise StateMachineError(f"Cannot recover non-existent job {job_id}")
        snapshot = self.conductor.load(job_id)
        resumed = None
        if snapshot["plan_not_started"]:
            from amber.conductor.plan_models import PlanSpec

            self.conductor.start(job_id, PlanSpec.model_validate(snapshot["plan"]), reason="RESUMED_FROM_STORED_PLAN")
            resumed = "stored_plan"
        elif snapshot["needs_planning"] and db_job.status in ("PLANNING", "CREATED"):
            project = ProjectContext.load(db_job.project_id)
            outcome = Planner.plan(db_job.job_prompt, project=project, virtual_date=db_job.virtual_clock_date, llm=self.llm, job_id=job_id, db_path=self.db_path)
            if outcome.status == "PLANNED" and outcome.plan is not None:
                self.conductor.start(job_id, outcome.plan)
                resumed = "planned_now"
        if resumed:
            snapshot = self.conductor.load(job_id)
        conn = get_db_connection(self.db_path)
        try:
            keys = conn.execute("SELECT COUNT(*) AS n FROM idempotency_ledger WHERE job_id = ?", (job_id,)).fetchone()["n"]
        finally:
            conn.close()
        return {
            "recovered": True,
            "job_id": job_id,
            "status": snapshot["job"]["status"],
            "restored_step_count": len(snapshot["steps"]),
            "plan_version": snapshot["job"]["plan_version"],
            "resumed_from": resumed,
            "next_step_id": snapshot["next_step"]["step_id"] if snapshot["next_step"] else None,
            "pending_approval_ids": [a["approval_id"] for a in snapshot["pending_approvals"]],
            "open_escalation_ids": [e["escalation_id"] for e in snapshot["open_escalations"]],
            "idempotency_keys_preserved": keys,
            "timestamp": current_iso_time(),
        }

    # =========================================================================
    # Deliverables & Grounded Artifacts
    # =========================================================================

    def get_artifacts(self, job_id: str) -> List[Dict[str, Any]]:
        """All generated deliverables (bid matrix, compliance matrix, float report, PO package, transmittals, report)."""
        job_id = self._resolve_job_id(job_id) or job_id
        self._synthesize_artifacts(job_id)
        conn = get_db_connection(self.db_path)
        try:
            rows = conn.execute("SELECT * FROM project_artifacts WHERE job_id = ? ORDER BY created_at ASC, artifact_id ASC", (job_id,)).fetchall()
            return [{
                "artifact_id": r["artifact_id"], "job_id": r["job_id"], "step_id": r["step_id"], "artifact_type": r["artifact_type"],
                "title": r["title"], "mime_type": r["mime_type"], "sha256_hash": r["sha256_hash"],
                "content": json.loads(r["content_json"]), "created_at": r["created_at"],
            } for r in rows]
        finally:
            conn.close()

    # Names the UI and MCP resources used before the project layout existed -> document type in project.json.
    _LEGACY_DATASET_NAMES = {
        "specs": "spec", "spec_26_24_19": "spec", "spec_26_24_19_switchgear": "spec",
        "submittals": "submittal_log", "submittal_log": "submittal_log", "submittal_log_project_alpha": "submittal_log",
        "bids": "bid_set", "vendor_bids": "bid_set", "vendor_bids_switchgear": "bid_set",
        "schedule": "schedule", "master_cpm_schedule": "schedule",
        "mailbox": "mailbox", "project_mailbox": "mailbox",
    }

    def get_benchmark_dataset(self, dataset_name: str, project_id: Optional[str] = None) -> Dict[str, Any]:
        """Return one project document as JSON. ``dataset_name`` is a document type, doc id or file name."""
        if not dataset_name or ".." in dataset_name or "/" in dataset_name or "\\" in dataset_name:
            raise ValueError(f"Invalid dataset name '{dataset_name}': path traversal not permitted.")
        project = ProjectContext.load(project_id)
        clean = dataset_name.lower().replace("-", "_").replace(".json", "")
        wanted_type = self._LEGACY_DATASET_NAMES.get(clean)
        for doc in project.documents():
            stem = Path(doc["path"]).stem.lower().replace("-", "_")
            if doc["type"] == wanted_type or clean in {stem, doc["doc_id"].lower().replace("-", "_"), doc["type"]}:
                return project.document(doc["doc_id"])
        raise FileNotFoundError(f"Dataset '{dataset_name}' not found in project '{project.project_id}'")

    def _default_virtual_date(self) -> str:
        return f"{ProjectContext.load().baseline_date}T08:00:00Z"


    # =========================================================================
    # Internal Helpers
    # =========================================================================

    # tool name -> (artifact type, title, how to pick the content out of the step output)
    _ARTIFACT_TOOLS = {
        "level_bids": ("BID_LEVELING_MATRIX", lambda o: f"Normalized Bid Leveling Matrix: {o.get('package_name')} (CSI {o.get('csi_code')})", None),
        "spec_audit": ("SPEC_COMPLIANCE_MATRIX", lambda o: "Technical Compliance Audit", "audits"),
        "forecast_schedule": ("CPM_FLOAT_REPORT", lambda o: "CPM Schedule Critical Path Float Analysis & Lead-Time Forecast", None),
        "draft_po": ("PURCHASE_ORDER_PACKAGE", lambda o: f"Purchase Order Draft {o.get('po_number')}: {o.get('vendor')}", None),
        "track_submittals": ("VENDOR_TRANSMITTAL", lambda o: "Submittal Delinquency Audit & Vendor Transmittals", None),
        "assess_submittal_risk": ("SCHEDULE_RISK_REPORT", lambda o: "Schedule Risk of Late Submittals", None),
        "draft_rfi": ("RFI_DRAFT", lambda o: f"RFI Draft: {o.get('subject')}", None),
        "report": ("JOB_REPORT", lambda o: "Job Report: results, sources, confidence, models and cost", None),
    }

    @staticmethod
    def _artifact_id(art_type: str, job_id: str, step_id: str) -> str:
        digest = hashlib.sha1((job_id + ":" + step_id).encode("utf-8")).hexdigest()[:10]
        return "art-" + art_type.lower() + "-" + digest

    def _synthesize_artifacts(self, job_id: str) -> None:
        """Store one deliverable per completed step whose tool produces one. Ids are stable, so this is safe to repeat."""
        conn = get_db_connection(self.db_path)
        try:
            now_iso = current_iso_time()
            rows = conn.execute("SELECT step_id, tool_name, output_json FROM plan_steps WHERE job_id = ? AND status = 'COMPLETED' AND output_json IS NOT NULL",
                                (job_id,)).fetchall()
            artifacts: List[ProjectArtifact] = []
            for r in rows:
                spec = self._ARTIFACT_TOOLS.get(r["tool_name"])
                if not spec:
                    continue
                art_type, title_fn, key = spec
                output = json.loads(r["output_json"])
                content = output.get(key) if key else output
                content_str = json.dumps(content, default=str)
                artifacts.append(ProjectArtifact(
                    artifact_id=self._artifact_id(art_type, job_id, r["step_id"]),
                    job_id=job_id, step_id=r["step_id"], artifact_type=art_type, title=title_fn(output),
                    content_json=content_str, sha256_hash=hashlib.sha256(content_str.encode("utf-8")).hexdigest(), created_at=now_iso,
                ))
            with conn:
                for art in artifacts:
                    exists = conn.execute("SELECT sha256_hash FROM project_artifacts WHERE artifact_id = ?", (art.artifact_id,)).fetchone()
                    if exists and exists["sha256_hash"] == art.sha256_hash:
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO project_artifacts (artifact_id, job_id, step_id, artifact_type, title, file_path, content_json, mime_type, sha256_hash, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (art.artifact_id, art.job_id, art.step_id, art.artifact_type, art.title, art.file_path, art.content_json,
                         art.mime_type, art.sha256_hash, art.created_at),
                    )
        except Exception as e:
            logger.error(f"Failed to synthesize artifacts: {e}")
        finally:
            conn.close()

    def get_thoughts(self, job_id: str, limit: int = 500) -> List[Dict[str, Any]]:
        """The persisted thought stream of a job (audit log, event_type THOUGHT), oldest first."""
        conn = get_db_connection(self.db_path)
        try:
            out: List[Dict[str, Any]] = []
            for r in conn.execute("SELECT event_data, created_at FROM action_audit_log WHERE job_id = ? AND event_type = 'THOUGHT' ORDER BY log_id LIMIT ?", (job_id, limit)):
                d = json.loads(r["event_data"])
                out.append({"step_id": d.get("step_id"), "component": d.get("component"), "thought_type": d.get("thought_type"),
                            "message": d.get("message"), "metadata": d.get("metadata", {}), "timestamp": r["created_at"]})
            return out
        finally:
            conn.close()

    def get_journal(self, job_id: str, include_thoughts: bool = False, limit: int = 2000) -> Optional[Dict[str, Any]]:
        """The job's complete, ordered record: every audit row (plan created/revised, step started/completed/failed, escalation raised/answered,
        approval staged/granted/rejected, event received, crash recovery, model fallback ...), every specialist call (also the ones that failed)
        and every model call. Nothing is derived from memory: it is all read back from SQLite, so it is the same after a restart.

        `include_thoughts=True` adds the thought stream (the readable running commentary); it is left out by default because it repeats the rows."""
        job_id = self._resolve_job_id(job_id) or job_id
        conn = get_db_connection(self.db_path)
        try:
            if conn.execute("SELECT 1 FROM jobs WHERE job_id = ?", (job_id,)).fetchone() is None:
                return None
            where = "" if include_thoughts else "AND event_type != 'THOUGHT'"
            entries: List[Dict[str, Any]] = []
            for r in conn.execute(f"SELECT * FROM action_audit_log WHERE job_id = ? {where} ORDER BY log_id LIMIT ?", (job_id, limit)):
                data = json.loads(r["event_data"] or "{}")
                entries.append({"seq": r["log_id"], "timestamp": r["created_at"], "virtual_date": r["virtual_date"], "event": r["event_type"],
                                "tier": r["action_tier"], "actor_type": r["actor_type"], "actor_id": r["actor_id"],
                                "step_id": data.get("step_id") if isinstance(data, dict) else None,
                                "summary": _journal_summary(r["event_type"], data), "data": data})
            calls: List[Dict[str, Any]] = []
            for r in conn.execute("SELECT * FROM specialist_executions WHERE job_id = ? ORDER BY created_at, rowid", (job_id,)):
                out = json.loads(r["output_payload"] or "{}")
                error = out.get("error") if isinstance(out, dict) and set(out) == {"error"} else None
                calls.append({"execution_id": r["execution_id"], "step_id": r["step_id"], "specialist": r["specialist_name"], "tool": r["tool_name"],
                              "ok": error is None, "error": error, "confidence": r["confidence_score"], "duration_ms": r["duration_ms"],
                              "model_id": r["model_id"], "input_tokens": r["input_tokens"], "output_tokens": r["output_tokens"],
                              "cost_usd": r["cost_usd"], "citations": len(json.loads(r["citations_json"] or "[]")), "timestamp": r["created_at"]})
            llm = [dict(r) for r in conn.execute(
                "SELECT call_id, step_id, role, provider, model, input_tokens, output_tokens, latency_ms, cost_usd_billed, cache_hit, error, created_at "
                "FROM llm_calls WHERE job_id = ? ORDER BY created_at, rowid", (job_id,))]
            counts: Dict[str, int] = {}
            for e in entries:
                counts[e["event"]] = counts.get(e["event"], 0) + 1
            return {"job_id": job_id, "entries": entries, "specialist_calls": calls, "llm_calls": llm, "event_counts": counts,
                    "totals": {"entries": len(entries), "specialist_calls": len(calls), "failed_calls": sum(1 for c in calls if not c["ok"]),
                              "llm_calls": len(llm)}}
        finally:
            conn.close()

    def get_pending_approvals(self) -> List[Dict[str, Any]]:
        """Every approval still waiting for a human, newest first."""
        conn = get_db_connection(self.db_path)
        try:
            rows = conn.execute("SELECT * FROM human_approvals WHERE status = 'PENDING' ORDER BY created_at DESC").fetchall()
        finally:
            conn.close()
        return [build_approval_view(self.db_path, r, include_code=False) for r in rows]


def _journal_summary(event: str, data: Any) -> str:
    """One readable line for a journal row; the full row is in `data`."""
    if not isinstance(data, dict):
        return event
    for key in ("summary", "message", "blocker", "error", "reason", "trigger"):
        if data.get(key):
            return str(data[key])
    if event == "STEP_STARTED":
        return f"{data.get('step_id')} started: {data.get('tool')} (attempt {data.get('attempt', 1)})"
    if event in ("PLAN_CREATED", "PLAN_REVISED"):
        return f"{len(data.get('steps') or data.get('new_steps') or [])} step(s)"
    if event in ("APPROVAL_GRANTED", "APPROVAL_REJECTED"):
        return f"{data.get('approval_id')}: {data.get('decision')}"
    if event == "EVENT_RECEIVED":
        return f"{data.get('event_type')} ({data.get('event_id')})"
    return event


# Global singleton instance
_amber_service_instance: Optional[AmberService] = None


def get_amber_service() -> AmberService:
    """Return the global AmberService singleton instance."""
    global _amber_service_instance
    if _amber_service_instance is None:
        _amber_service_instance = AmberService()
    return _amber_service_instance
