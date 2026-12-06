"""The Conductor loop.

One generic loop runs every job, whatever its plan: pick a ready step, resolve its `$from` inputs from the outputs stored
in SQLite, call the tool through the registry, check the result, then continue, retry, re-plan, or stop and ask a person.

* All state lives in SQLite (`jobs`, `plan_steps`, `job_plans`, `escalations`, `human_approvals`, `action_audit_log`).
  The `Conductor` object holds no job state, so a restart or a second instance can pick up any job.
* A Tier 3 step is only ever reached through its approval gate step. The gate stages a human approval and stops the job;
  `approve()` records the human decision; the Tier 3 tool then runs with an `ApprovalGrant` for that exact job, step and tool.
* Nothing here knows about switchgear or submittals: behaviour comes from the plan and the registry.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from pydantic import ValidationError

from amber.conductor.checks import CONFIDENCE_THRESHOLD, run_post_checks
from amber.conductor.outcome_check import describe, unmet_outcomes
from amber.conductor.plan_models import GATE_TOOL, PlanSpec, PlanStepSpec
from amber.conductor.plan_store import save_plan
from amber.conductor.routing import route_approval
from amber.conductor.refs import RefError, ref_step_ids, resolve_inputs
from amber.core import faults
from amber.core.db import get_db_connection, init_db
from amber.core.state_machine import ApprovalNotFound, JobStateMachine, StateMachineError
from amber.data.project_store import ProjectContext
from amber.llm.types import LLMError
from amber.tools.registry import (
    ApprovalGrant, ApprovalRequired, EscalationRequest, PermanentToolError, ToolContext, ToolRegistry, ToolResult, TransientToolError, get_registry,
    load_record_updates,
)

logger = logging.getLogger("amber.conductor")

MAX_RETRIES = 3          # a step is tried up to 4 times (the first call and 3 retries) before a person is asked
MAX_REPLANS = 2
TERMINAL_STEP = ("COMPLETED", "SKIPPED", "FAILED")
REPLANNABLE = ("NO_AWARD",)
DISAGREEMENT_DECISIONS = {"use_a": "retry", "use_b": "accept", "investigate": "skip"}
Emit = Callable[[str, Optional[str], str, str, str, Dict[str, Any]], None]  # job_id, step_id, component, thought_type, message, metadata


class _NoTransaction:
    """Stands in for `with conn:` when the caller already holds the transaction."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: Any) -> bool:
        return False


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _actor_type(spec) -> str:
    """Who did it, for the audit log: a specialist (it read or judged something) or the conductor's own tools and actions."""
    return "SPECIALIST" if spec.specialist else "CONDUCTOR"


def _actor_id(spec) -> str:
    return spec.specialist or spec.name


@dataclass
class StepView:
    step_id: str
    index: int
    title: str
    tool: str
    status: str
    deps: List[str]
    inputs: Dict[str, Any]
    output: Optional[Dict[str, Any]]
    summary: Optional[str]
    confidence: Optional[float]
    retry_count: int
    meta: Dict[str, Any]
    error: Optional[str]
    why: str

    @property
    def is_gate(self) -> bool:
        return self.tool == GATE_TOOL


@dataclass
class TickResult:
    job_id: str
    action: str  # STEP_COMPLETED | STEP_SKIPPED | WAITING_APPROVAL | WAITING_HUMAN | RETRYING | STEP_FAILED | REPLANNED | JOB_COMPLETED | JOB_FAILED | BLOCKED | IDLE
    job_status: str
    step_id: Optional[str] = None
    detail: str = ""
    approval_id: Optional[str] = None
    escalation_id: Optional[str] = None


@dataclass
class RunResult:
    job_id: str
    job_status: str
    ticks: List[TickResult] = field(default_factory=list)
    pending_approval_id: Optional[str] = None
    escalation_id: Optional[str] = None

    @property
    def executed(self) -> List[TickResult]:
        return [t for t in self.ticks if t.step_id and t.action in ("STEP_COMPLETED", "WAITING_APPROVAL", "WAITING_HUMAN", "STEP_FAILED", "REPLANNED")]


class Conductor:
    def __init__(
        self,
        db_path: Optional[str] = None,
        registry: Optional[ToolRegistry] = None,
        llm: Any = None,
        emit: Optional[Emit] = None,
        sleep: Callable[[float], None] = time.sleep,
        threshold: float = CONFIDENCE_THRESHOLD,
    ):
        self.db_path = db_path
        self.registry = registry or get_registry()
        self._llm = llm
        self.emit = emit
        self._sleep = sleep
        self.threshold = threshold
        init_db(db_path)
        self.state_machine = JobStateMachine(db_path=db_path)

    # ------------------------------------------------------------------ plumbing
    @property
    def llm(self) -> Any:
        if self._llm is None:
            from amber.llm import get_llm_client

            self._llm = get_llm_client(self.db_path)
        return self._llm

    def _conn(self) -> sqlite3.Connection:
        return get_db_connection(self.db_path)

    def _job(self, conn: sqlite3.Connection, job_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise StateMachineError(f"Job '{job_id}' does not exist")
        return row

    @staticmethod
    def _view(r: sqlite3.Row) -> StepView:
        return StepView(
            step_id=r["step_id"], index=r["step_index"], title=r["title"], tool=r["tool_name"] or "", status=r["status"],
            deps=json.loads(r["dependencies_json"] or "[]"), inputs=json.loads(r["inputs_json"] or "{}"),
            output=json.loads(r["output_json"]) if r["output_json"] else None, summary=r["summary"], confidence=r["confidence_score"],
            retry_count=r["retry_count"], meta=json.loads(r["meta_json"] or "{}"), error=r["error_message"], why=r["description"] or "",
        )

    def steps(self, job_id: str) -> List[StepView]:
        conn = self._conn()
        try:
            return [self._view(r) for r in conn.execute("SELECT * FROM plan_steps WHERE job_id = ? ORDER BY step_index", (job_id,))]
        finally:
            conn.close()

    def load(self, job_id: str) -> Dict[str, Any]:
        """Everything about a job, rebuilt from SQLite only (read-only; nothing is changed, nothing comes from memory).

        This is what a restarted process or a second instance sees: the job row, the stored plan and its versions, every step with the inputs it
        was (or will be) called with, its output, citations, confidence, duration and error, the staged approvals, the open escalations, and the
        step the next tick would run.
        """
        conn = self._conn()
        try:
            job = self._job(conn, job_id)
            views = [self._view(r) for r in conn.execute("SELECT * FROM plan_steps WHERE job_id = ? ORDER BY step_index", (job_id,))]
            versions = [dict(r) for r in conn.execute("SELECT version, reason, created_at FROM job_plans WHERE job_id = ? ORDER BY version", (job_id,))]
            stored = conn.execute("SELECT plan_json FROM job_plans WHERE job_id = ? ORDER BY version DESC LIMIT 1", (job_id,)).fetchone()
            runs: Dict[str, sqlite3.Row] = {}
            for r in conn.execute("SELECT step_id, input_payload, citations_json, model_id, input_tokens, output_tokens, cost_usd FROM specialist_executions "
                                  "WHERE job_id = ? ORDER BY created_at, rowid", (job_id,)):
                runs[r["step_id"]] = r      # the latest run of each step wins
            approvals = [{"approval_id": r["approval_id"], "step_id": r["step_id"], "action_type": r["action_type"], "status": r["status"],
                          "proposed_payload": json.loads(r["proposed_payload_json"] or "{}"), "decided_by": r["decided_by"], "created_at": r["created_at"],
                          "decision_reason": r["decision_reason"],
                          "routing": next((v.meta.get("routing") for v in views if v.step_id == r["step_id"]), None)}   # who is asked (4.2)
                         for r in conn.execute("SELECT * FROM human_approvals WHERE job_id = ? ORDER BY created_at, rowid", (job_id,))]
            escalations = [{"escalation_id": r["escalation_id"], "step_id": r["step_id"], "type": r["escalation_type"], "blocker": r["blocker"],
                            "question": r["question"], "options": json.loads(r["options_json"] or "[]"), "evidence": json.loads(r["evidence_json"] or "[]"),
                            "status": r["status"], "created_at": r["created_at"]}
                           for r in conn.execute("SELECT * FROM escalations WHERE job_id = ? ORDER BY created_at, rowid", (job_id,))]
            duration = {r["step_id"]: r["duration_ms"] for r in conn.execute("SELECT step_id, duration_ms FROM plan_steps WHERE job_id = ?", (job_id,))}
        finally:
            conn.close()

        outputs = self._outputs(views)
        steps: List[Dict[str, Any]] = []
        for v in views:
            run = runs.get(v.step_id)
            resolved = v.meta.get("resolved_inputs")
            if resolved is None and run is not None:
                resolved = json.loads(run["input_payload"] or "{}")
            if resolved is None and v.status == "PENDING" and not v.is_gate:
                try:
                    resolved = resolve_inputs(v.inputs, outputs)      # what the tool would be called with now
                except RefError:
                    resolved = None
            steps.append({
                "step_id": v.step_id, "index": v.index, "title": v.title, "tool": v.tool, "status": v.status, "depends_on": v.deps, "inputs": v.inputs,
                "resolved_inputs": resolved, "output": v.output, "summary": v.summary, "confidence": v.confidence, "duration_ms": duration.get(v.step_id),
                "retry_count": v.retry_count, "error": v.error, "citations": json.loads(run["citations_json"] or "[]") if run else [],
                "model_id": run["model_id"] if run else None, "meta": v.meta,
            })
        plan = PlanSpec.model_validate_json(stored["plan_json"]) if stored else None
        next_id = self.peek_next(job_id)
        return {
            "job": {"job_id": job["job_id"], "prompt": job["job_prompt"], "project_id": job["project_id"], "status": job["status"],
                    "current_phase": job["current_phase"], "virtual_clock_date": job["virtual_clock_date"], "plan_version": job["plan_version"],
                    "replan_count": job["replan_count"]},
            "plan": plan.model_dump(mode="json") if plan else None,
            "plan_versions": versions,
            "steps": steps,
            "pending_approvals": [a for a in approvals if a["status"] == "PENDING"],
            "approvals": approvals,
            "open_escalations": [e for e in escalations if e["status"] == "OPEN"],
            "escalations": escalations,
            "next_step": next((s for s in steps if s["step_id"] == next_id), None) if next_id else None,
            "needs_planning": plan is None and not steps,
            "plan_not_started": plan is not None and not steps,
        }

    def _project(self, job: sqlite3.Row) -> ProjectContext:
        project = ProjectContext.load(job["project_id"])
        return project.with_updates(load_record_updates(self.db_path, job["project_id"]))

    def _audit(self, conn: sqlite3.Connection, job_id: str, event_type: str, tier: int, actor_type: str, actor_id: str,
               data: Dict[str, Any], virtual_date: str) -> None:
        conn.execute(
            "INSERT INTO action_audit_log (job_id, event_type, action_tier, actor_type, actor_id, event_data, virtual_date, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (job_id, event_type, tier, actor_type, actor_id, json.dumps(data, default=str), virtual_date, _now()),
        )

    def thought(self, job_id: str, step_id: Optional[str], component: str, kind: str, message: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Persist one line of the thought stream (audit log, event_type THOUGHT) and push it to live listeners."""
        metadata = metadata or {}
        conn = self._conn()
        try:
            with conn:
                job = conn.execute("SELECT virtual_clock_date FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                self._audit(conn, job_id, "THOUGHT", 1, "CONDUCTOR", component,
                            {"step_id": step_id, "component": component, "thought_type": kind, "message": message, "metadata": metadata},
                            job["virtual_clock_date"] if job else _now())
        except Exception as exc:  # the thought stream must never break a job
            logger.error("could not persist thought: %s", exc)
        finally:
            conn.close()
        if self.emit:
            try:
                self.emit(job_id, step_id, component, kind, message, metadata)
            except Exception as exc:
                logger.error("thought listener failed: %s", exc)

    # ------------------------------------------------------------------ events from the simulated clock (4.1)
    def on_event(self, event: Any) -> Dict[str, Any]:
        """The handler registered with the simulator: decide what the event means for its job, add follow-up steps to the plan (a new plan
        version) and log it (`EVENT_HANDLED`). It does not run the steps: `run_until_blocked` does, like for any other step."""
        from amber.conductor.events import handle_event

        return handle_event(self, event)

    def register_events(self, simulator: Any) -> None:
        """Subscribe `on_event` to every event type that has a handler (`amber.conductor.events.EVENT_TYPES`)."""
        from amber.conductor.events import EVENT_TYPES

        for event_type in EVENT_TYPES:
            simulator.register_handler(event_type, self.on_event)

    # ------------------------------------------------------------------ plan registration
    def start(self, job_id: str, plan: PlanSpec, reason: str = "INITIAL_PLAN") -> None:
        """Write the plan's steps to `plan_steps`, store it as `job_plans` v1 (if not stored yet) and start the job."""
        conn = self._conn()
        try:
            with conn:
                job = self._job(conn, job_id)
                for i, s in enumerate(plan.steps):
                    self._insert_step(conn, job_id, s, i)
                conn.execute("UPDATE jobs SET status = 'EXECUTING', current_phase = 'EXECUTION', updated_at = ? WHERE job_id = ?", (_now(), job_id))
                self._audit(conn, job_id, "PLAN_CREATED", 1, "CONDUCTOR", "PLANNER",
                            {"steps": [s.step_id for s in plan.steps], "source": plan.source, "template": plan.template, "reason": reason, "version": 1},
                            job["virtual_clock_date"])
                # the plan version is written in the same transaction as the steps (unless the planner already stored version 1)
                if (conn.execute("SELECT MAX(version) AS v FROM job_plans WHERE job_id = ?", (job_id,)).fetchone()["v"] or 0) == 0:
                    save_plan(job_id, plan, reason=reason, conn=conn)
        finally:
            conn.close()

    def _insert_step(self, conn: sqlite3.Connection, job_id: str, s: PlanStepSpec, index: int) -> None:
        spec = self.registry.get(s.tool) if (s.kind == "tool" and self.registry.has(s.tool)) else None
        specialist = (spec.specialist if spec and spec.specialist else "conductor")
        inputs = {"gate_for": s.gate_for} if s.kind == "approval_gate" else s.inputs
        conn.execute(
            "INSERT INTO plan_steps (step_id, job_id, step_index, title, description, assigned_specialist, tool_name, status, "
            "dependencies_json, inputs_json, meta_json) VALUES (?,?,?,?,?,?,?,'PENDING',?,?,?)",
            (s.step_id, job_id, index, s.title, s.why, specialist, s.tool, json.dumps(s.depends_on), json.dumps(inputs),
             json.dumps({"tier": s.tier, "kind": s.kind, "gate_for": s.gate_for, "added_by_system": s.added_by_system})),
        )

    # ------------------------------------------------------------------ the loop
    def run_until_blocked(self, job_id: str, max_ticks: int = 60) -> RunResult:
        result = RunResult(job_id=job_id, job_status="EXECUTING")
        for _ in range(max_ticks):
            tick = self.tick(job_id)
            result.ticks.append(tick)
            result.job_status = tick.job_status
            if tick.approval_id:
                result.pending_approval_id = tick.approval_id
            if tick.escalation_id:
                result.escalation_id = tick.escalation_id
            if tick.action in ("WAITING_APPROVAL", "WAITING_HUMAN") and self._has_side_step(job_id):
                continue    # a person is being waited for, but steps added by an event can still run meanwhile (the next tick runs one)
            if tick.action in ("WAITING_APPROVAL", "WAITING_HUMAN", "BLOCKED", "JOB_COMPLETED", "JOB_FAILED", "IDLE"):
                break
        return result

    def _has_side_step(self, job_id: str) -> bool:
        conn = self._conn()
        try:
            steps = [self._view(r) for r in conn.execute("SELECT * FROM plan_steps WHERE job_id = ? ORDER BY step_index", (job_id,))]
        finally:
            conn.close()
        return self._next_event_step(steps) is not None

    def tick(self, job_id: str) -> TickResult:
        """Run at most one step. Loads state from SQLite, decides, executes, commits."""
        conn = self._conn()
        try:
            job = self._job(conn, job_id)
            if job["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
                return TickResult(job_id, "IDLE", job["status"], detail=f"job is {job['status']}")
            steps = [self._view(r) for r in conn.execute("SELECT * FROM plan_steps WHERE job_id = ? ORDER BY step_index", (job_id,))]
        finally:
            conn.close()
        if not steps:
            return TickResult(job_id, "IDLE", job["status"], detail="the job has no steps")

        healed = self._reconcile(job, steps)
        if healed:
            return healed

        waiting_appr = next((s for s in steps if s.status == "WAITING_APPROVAL"), None)
        waiting_human = next((s for s in steps if s.status == "WAITING_HUMAN"), None)
        if waiting_appr or waiting_human:
            # What an event added (steps E1-..., 4.1) does not depend on the person being waited for, so it carries on meanwhile. Tier 3 never does.
            side = self._next_event_step(steps)
            if side is not None:
                return self._run_tool_step(job, side, steps)
        if waiting_appr:
            return TickResult(job_id, "BLOCKED", "WAITING_FOR_APPROVAL", waiting_appr.step_id, "waiting for a human approval",
                              approval_id=self._pending_approval_id(job_id, waiting_appr.step_id))
        if waiting_human:
            return TickResult(job_id, "BLOCKED", "WAITING_HUMAN", waiting_human.step_id, "waiting for a human answer",
                              escalation_id=self._open_escalation_id(job_id, waiting_human.step_id))

        by_id = {s.step_id: s for s in steps}
        ready = self._next_ready(job_id, steps, by_id)
        if ready is None:
            return self._finish_if_done(job_id)

        if ready.is_gate:
            return self._stage_gate(job, ready, steps)
        return self._run_tool_step(job, ready, steps)

    def _reconcile(self, job: sqlite3.Row, steps: List[StepView]) -> Optional[TickResult]:
        """Finish what a crash left half done. Every write is one transaction, but a decision spans two (the approval record, then the gate step):
        a gate whose approval is already decided is brought up to date; a step waiting for an answer that was never stored goes back to PENDING."""
        job_id = job["job_id"]
        for g in steps:
            if g.is_gate and g.status in ("WAITING_APPROVAL", "RUNNING", "PENDING"):   # PENDING: a restart reset a RUNNING gate
                conn = self._conn()
                try:
                    row = conn.execute("SELECT * FROM human_approvals WHERE job_id = ? AND step_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                                       (job_id, g.step_id)).fetchone()
                finally:
                    conn.close()
                if row is not None and row["status"] in ("APPROVED", "MODIFIED", "REJECTED"):
                    decision = "APPROVE" if row["status"] in ("APPROVED", "MODIFIED") else "REJECT"
                    self._apply_decision(job_id, g.step_id, decision, row["decided_by"] or "unknown", row["decision_reason"] or "")
                    self._audit_simple(job, "RECOVERED_AFTER_CRASH", 1, "SYSTEM", "CONDUCTOR",
                                       {"step_id": g.step_id, "what": f"approval {row['approval_id']} was {row['status']} but the gate step had not been updated"})
                    return TickResult(job_id, "RECOVERED", "EXECUTING", g.step_id, f"finished the recorded decision on {g.step_id}")
        waiting = next((s for s in steps if s.status == "WAITING_HUMAN"), None)
        if waiting is not None and self._open_escalation_id(job_id, waiting.step_id) is None:
            conn = self._conn()
            try:
                answered = conn.execute("SELECT 1 FROM escalations WHERE job_id = ? AND step_id = ? AND status = 'ANSWERED' LIMIT 1",
                                        (job_id, waiting.step_id)).fetchone()
            finally:
                conn.close()
            if not answered:    # nobody was ever asked: run the step again
                self._set_step(job_id, waiting.step_id, "PENDING")
                self._audit_simple(job, "RECOVERED_AFTER_CRASH", 1, "SYSTEM", "CONDUCTOR",
                                   {"step_id": waiting.step_id, "what": "the step was waiting for a human but no question was stored; it runs again"})
                return TickResult(job_id, "RECOVERED", "EXECUTING", waiting.step_id, f"{waiting.step_id} runs again")
        return None

    def _next_event_step(self, steps: List[StepView]) -> Optional[StepView]:
        """A ready step added by an event (id E<n>-...) that may run while the job waits for a person: a tool step below Tier 3 whose dependencies are done."""
        done = {s.step_id for s in steps if s.status in TERMINAL_STEP}
        for s in steps:
            if (s.status == "PENDING" and re.match(r"^E\d+-", s.step_id) and not s.is_gate and self.registry.has(s.tool)
                    and self.registry.get(s.tool).tier < 3 and all(d in done for d in s.deps)):
                return s
        return None

    def peek_next(self, job_id: str) -> Optional[str]:
        """Id of the step the next tick would run (None if nothing is ready or the job is blocked)."""
        conn = self._conn()
        try:
            job = self._job(conn, job_id)
            steps = [self._view(r) for r in conn.execute("SELECT * FROM plan_steps WHERE job_id = ? ORDER BY step_index", (job_id,))]
        finally:
            conn.close()
        if job["status"] in ("COMPLETED", "FAILED", "CANCELLED") or any(s.status in ("WAITING_APPROVAL", "WAITING_HUMAN") for s in steps):
            return None
        for s in steps:
            if s.status == "PENDING" and all(d in {x.step_id for x in steps if x.status in TERMINAL_STEP} for d in s.deps):
                return s.step_id
        return None

    def _next_ready(self, job_id: str, steps: List[StepView], by_id: Dict[str, StepView]) -> Optional[StepView]:
        changed = True
        while changed:  # skip propagation: a step whose dependency was skipped or failed cannot run (the report still can)
            changed = False
            for s in steps:
                if s.status != "PENDING":
                    continue
                broken = [d for d in s.deps if by_id.get(d) and by_id[d].status in ("SKIPPED", "FAILED")]
                if broken and s.tool != "report":
                    self._set_step(job_id, s.step_id, "SKIPPED", error=f"skipped because {', '.join(broken)} did not complete")
                    s.status = "SKIPPED"
                    changed = True
        for s in steps:
            if s.status != "PENDING":
                continue
            if all(by_id.get(d) is not None and by_id[d].status in TERMINAL_STEP for d in s.deps):
                return s
        return None

    def _finish_if_done(self, job_id: str) -> TickResult:
        steps = self.steps(job_id)
        pending = [s for s in steps if s.status in ("PENDING", "RUNNING")]
        conn = self._conn()
        try:
            job = self._job(conn, job_id)
            if pending:
                return TickResult(job_id, "IDLE", job["status"], detail="steps are pending but none is ready (dependency problem)")
            failed = [s for s in steps if s.status == "FAILED"]
            # every step ran, but did the job do what was asked? A plan that left out the order or the e-mail must not say COMPLETED (L11)
            gaps = [] if failed else unmet_outcomes(job["job_prompt"], [(s.tool, s.status, s.error) for s in steps])
            # a job that was re-planned on purpose (no vendor qualified, a vendor slipped) may end without the original action; the re-plan
            # and its reason are in the log and the report says so, so that is not the silent gap this check is for
            unmet = [] if job["replan_count"] else gaps
            status = "FAILED" if (failed or unmet) else "COMPLETED"
            with conn:
                conn.execute("UPDATE jobs SET status = ?, current_phase = ?, updated_at = ? WHERE job_id = ?",
                             (status, "COMPLETED" if status == "COMPLETED" else "FAILED", _now(), job_id))
                self._audit(conn, job_id, "JOB_COMPLETED" if status == "COMPLETED" else "JOB_FAILED", 1, "CONDUCTOR", "CONDUCTOR",
                            {"steps": len(steps), "skipped": [s.step_id for s in steps if s.status == "SKIPPED"], "failed": [s.step_id for s in failed],
                             "unmet_outcomes": unmet, "unmet_after_replan": gaps if job["replan_count"] else []},
                            job["virtual_clock_date"])
        finally:
            conn.close()
        skipped = len([s for s in steps if s.status == "SKIPPED"])
        self.thought(job_id, None, "conductor", "FINISH",
                     f"Job {status.lower()}: {len(steps)} step(s), {skipped} skipped." + (" " + describe(unmet) + " Nothing was done outside the system." if unmet else ""))
        return TickResult(job_id, "JOB_COMPLETED" if status == "COMPLETED" else "JOB_FAILED", status)

    # ------------------------------------------------------------------ one tool step
    def _outputs(self, steps: List[StepView]) -> Dict[str, Any]:
        return {s.step_id: s.output for s in steps if s.status == "COMPLETED" and s.output is not None}

    def _upstream(self, conn: sqlite3.Connection, job_id: str, steps: List[StepView]) -> Dict[str, Dict[str, Any]]:
        cites: Dict[str, List[Dict[str, Any]]] = {}
        for r in conn.execute("SELECT step_id, citations_json FROM specialist_executions WHERE job_id = ? ORDER BY created_at", (job_id,)):
            cites[r["step_id"]] = json.loads(r["citations_json"] or "[]")
        return {
            s.step_id: {"tool": s.tool, "output": s.output or {}, "summary": s.summary or "", "confidence": s.confidence, "citations": cites.get(s.step_id, [])}
            for s in steps if s.status == "COMPLETED" and not s.is_gate
        }

    def _context(self, job: sqlite3.Row, step: StepView, steps: List[StepView], project: ProjectContext,
                 approval: Optional[ApprovalGrant] = None) -> ToolContext:
        conn = self._conn()
        try:
            upstream = self._upstream(conn, job["job_id"], steps)
        finally:
            conn.close()
        return ToolContext(job_id=job["job_id"], step_id=step.step_id, project=project, virtual_date=job["virtual_clock_date"],
                           db_path=self.db_path, llm=self.llm if self._llm is not None else None, approval=approval, upstream=upstream,
                           resolutions=self._resolutions(job["job_id"]))

    def _resolutions(self, job_id: str) -> Dict[str, str]:
        """Disagreements a person settled in this job: id -> 'data_files' (answered use_a), 'llm' (use_b) or 'investigate' (a person will look into it; not asked again). The answer holds for every later step."""
        conn = self._conn()
        try:
            rows = conn.execute("SELECT evidence_json, answer_json FROM escalations WHERE job_id = ? AND escalation_type = 'DISAGREEMENT' AND status = 'ANSWERED' "
                                "ORDER BY answered_at", (job_id,)).fetchall()
        finally:
            conn.close()
        out: Dict[str, str] = {}
        for r in rows:
            choice = {"use_a": "data_files", "use_b": "llm", "investigate": "investigate"}.get(str((json.loads(r["answer_json"] or "{}")).get("decision", "")).lower())
            if choice:
                for evidence in json.loads(r["evidence_json"] or "[]"):
                    for d in evidence.get("disagreements", []):
                        out[d["id"]] = choice
        return out

    @staticmethod
    def _nothing_to_do(spec, resolved: Dict[str, Any]) -> Optional[str]:
        """If the only thing wrong with the inputs is a required list that came out empty (an upstream step found nothing,
        e.g. no submittal is 90 days late), return a plain sentence. That is a normal outcome, not an error."""
        try:
            spec.input_model.model_validate(resolved)
            return None
        except ValidationError as exc:
            errors = exc.errors()
            if errors and all(e.get("type") == "too_short" and e.get("input") == [] for e in errors):
                fields = ", ".join(str(e["loc"][-1]) for e in errors)
                return f"nothing to do: there is nothing to feed '{fields}' (an earlier step found no items)"
            return None

    def _skip_nothing_to_do(self, job_id: str, step: StepView, reason: str) -> TickResult:
        self._set_step(job_id, step.step_id, "SKIPPED", error=reason)
        self.thought(job_id, step.step_id, "conductor", "NOTHING_TO_DO", f"{step.step_id}: {reason}")
        return TickResult(job_id, "STEP_SKIPPED", "EXECUTING", step.step_id, reason)

    def _replan_bad_wiring(self, job, step: StepView, spec, msg: str, problem: str) -> bool:
        """A plan that wires one step's output into another step's input wrongly is a planning mistake: hand it back to the planner
        (at most MAX_REPLANS times) instead of failing the job. The broken step is skipped and replaced; finished steps stay."""
        job_id = job["job_id"]
        if not ref_step_ids(step.inputs) or not self._can_replan(job_id):
            return False
        trigger = (f"INPUT_INVALID: step {step.step_id} ({spec.name}) {problem}. "
                   "Reference the right output field of the earlier step (see output_fields) and make sure its type matches the input.")
        if not self._replan(job, step, trigger):
            return False
        self._set_step(job_id, step.step_id, "SKIPPED", error=f"replaced after invalid input: {msg}")
        self.thought(job_id, step.step_id, "conductor", "REPLAN", f"Re-planned after invalid input to {spec.name}: {msg}")
        return True

    def _run_tool_step(self, job: sqlite3.Row, step: StepView, steps: List[StepView]) -> TickResult:
        job_id = job["job_id"]
        if not self.registry.has(step.tool):
            return self._fail_step(job_id, step, f"unknown tool '{step.tool}'", transient=False)
        spec = self.registry.get(step.tool)
        project = self._project(job)
        try:
            resolved = resolve_inputs(step.inputs, self._outputs(steps))
        except RefError as exc:
            msg = f"could not resolve inputs: {exc}"
            if self._replan_bad_wiring(job, step, spec, msg, f"names an output field that does not exist: {exc}"):
                return TickResult(job_id, "REPLANNED", "EXECUTING", step.step_id, msg)
            return self._fail_step(job_id, step, msg, transient=False)
        idle = self._nothing_to_do(spec, resolved)
        if idle:
            return self._skip_nothing_to_do(job_id, step, idle)

        grant: Optional[ApprovalGrant] = None
        if spec.tier == 3:
            grant = self._grant_for(job_id, step, steps)
            changed = self._approved_payload_changed(job_id, step, steps, resolved) if grant else None
            if changed:      # what a person approved is not what would now be executed: the approval no longer covers it
                self._audit_simple(job, "TIER3_BLOCKED", 3, "CONDUCTOR", spec.name, {"step_id": step.step_id, "reason": changed})
                return self._fail_step(job_id, step, f"blocked: {changed}", transient=False)
        # the inputs the tool is called with are stored with the step before it runs, so a crash leaves a record of exactly what was attempted
        self._start_step(job, step, spec, resolved)
        ctx = self._context(job, step, steps, project, grant)
        self.thought(job_id, step.step_id, spec.specialist or spec.group, "STEP_STARTED", f"{step.step_id}: {step.title} ({spec.name}, tier {spec.tier})")
        faults.maybe_crash(self.db_path, job_id, step.step_id, "before")   # development only: the process dies here when asked to

        t0 = time.perf_counter()
        try:
            owed = faults.take_tool_failure(self.db_path, job_id, spec.name, step.step_id)   # development: a failure armed by AMBER_FAULTS, an event or the endpoint
            if owed:
                raise TransientToolError(owed, virtual=True)
            result = self.registry.invoke(spec.name, ctx, resolved)
        except ApprovalRequired as exc:
            self._audit_simple(job, "TIER3_BLOCKED", 3, "CONDUCTOR", spec.name, {"step_id": step.step_id, "reason": str(exc)})
            self.thought(job_id, step.step_id, "conductor", "BLOCKED", f"Blocked: {exc}")
            return self._fail_step(job_id, step, f"blocked: {exc}", transient=False, call=(spec, resolved, int((time.perf_counter() - t0) * 1000)))
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(x) for x in first.get("loc", ()))
            msg = f"input or output of {spec.name} is invalid: {first['msg']}" + (f" (at {where})" if where else "")
            if self._replan_bad_wiring(job, step, spec, msg, f"got inputs of the wrong shape: {first['msg']}" + (f" at {where}" if where else "")):
                return TickResult(job_id, "REPLANNED", "EXECUTING", step.step_id, msg)
            return self._fail_step(job_id, step, msg, transient=False, call=(spec, resolved, int((time.perf_counter() - t0) * 1000)))
        except Exception as exc:
            return self._fail_step(job_id, step, f"{type(exc).__name__}: {exc}", transient=_is_transient(exc),
                                   call=(spec, resolved, int((time.perf_counter() - t0) * 1000)), virtual=bool(getattr(exc, "virtual", False)))
        duration_ms = int((time.perf_counter() - t0) * 1000)
        faults.maybe_crash(self.db_path, job_id, step.step_id, "after")    # the tool has run (a Tier 3 action may be done), nothing is committed yet
        return self._after_tool(job, step, spec, resolved, result, duration_ms, project)

    def _after_tool(self, job, step: StepView, spec, resolved, result: ToolResult, duration_ms: int, project: ProjectContext) -> TickResult:
        job_id = job["job_id"]
        for line in result.thoughts:
            self.thought(job_id, step.step_id, spec.specialist or spec.group, "REASONING", line)

        esc = result.escalate
        if esc is not None:
            if esc.escalation_type in REPLANNABLE and self._can_replan(job_id):
                replanned = self._replan(job, step, f"{esc.escalation_type}: {esc.blocker}")
                if replanned:
                    self._commit_step(job, step, spec, resolved, result, duration_ms, status="COMPLETED")
                    self.thought(job_id, step.step_id, "conductor", "REPLAN", f"Re-planned after {esc.escalation_type}: {esc.blocker}")
                    return TickResult(job_id, "REPLANNED", "EXECUTING", step.step_id, esc.blocker)
            return self._escalate(job, step, spec, resolved, result, duration_ms, esc)

        check = run_post_checks(spec, result, project, self.threshold)
        if check is not None:
            return self._escalate(job, step, spec, resolved, result, duration_ms, check)

        self._commit_step(job, step, spec, resolved, result, duration_ms, status="COMPLETED")
        suffix = " (already done earlier; nothing repeated)" if result.already_done else ""
        self.thought(job_id, step.step_id, spec.specialist or spec.group, "STEP_COMPLETED", f"{step.step_id} done{suffix}: {result.summary}",
                     {"confidence": result.confidence, "duration_ms": duration_ms})
        return TickResult(job_id, "STEP_COMPLETED", "EXECUTING", step.step_id, result.summary)

    # ------------------------------------------------------------------ persistence of one step result
    def _commit_step(self, job, step: StepView, spec, resolved, result: ToolResult, duration_ms: int, status: str,
                     conn: Optional[sqlite3.Connection] = None) -> None:
        """Write the step result, the execution record and the audit row in ONE transaction. With `conn`, the caller's transaction is used
        (the caller commits), so more rows (an escalation, a plan version) can be part of the same all-or-nothing write."""
        job_id = job["job_id"]
        own = conn is None
        c = conn if conn is not None else self._conn()
        try:
            with (c if own else _NoTransaction()):
                conn = c
                meta = dict(step.meta)
                meta.update({"run_mode": result.run_mode, "model_id": result.model_id, "already_done": result.already_done,
                             "confidence_breakdown": result.confidence_breakdown, "citation_check": result.citation_check,
                             "disagreements": result.disagreements, "resolved_inputs": resolved})
                now = _now()
                conn.execute(
                    "UPDATE plan_steps SET status = ?, output_json = ?, summary = ?, confidence_score = ?, duration_ms = ?, meta_json = ?, "
                    "error_message = NULL, completed_at = ? WHERE job_id = ? AND step_id = ?",
                    (status, json.dumps(result.output, default=str), result.summary, result.confidence, duration_ms, json.dumps(meta, default=str),
                     now if status == "COMPLETED" else None, job_id, step.step_id),
                )
                conn.execute(
                    "INSERT INTO specialist_executions (execution_id, job_id, step_id, specialist_name, tool_name, input_payload, output_payload, "
                    "citations_json, confidence_score, duration_ms, model_id, input_tokens, output_tokens, cost_usd, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"EXEC-{uuid.uuid4().hex[:12]}", job_id, step.step_id, spec.specialist or spec.group, spec.name,
                     json.dumps(resolved, default=str), json.dumps(result.output, default=str),
                     json.dumps([c.model_dump() for c in result.citations]), result.confidence, duration_ms, result.model_id,
                     result.input_tokens, result.output_tokens, result.cost_usd, now),
                )
                self._audit(conn, job_id, "STEP_COMPLETED", spec.tier, _actor_type(spec), _actor_id(spec),
                            {"step_id": step.step_id, "tool": spec.name, "tier": spec.tier, "confidence": result.confidence,
                             "summary": result.summary, "already_done": result.already_done, "duration_ms": duration_ms,
                             "citations": len(result.citations)}, job["virtual_clock_date"])
                conn.execute("UPDATE jobs SET updated_at = ? WHERE job_id = ?", (now, job_id))
        finally:
            if own:
                c.close()

    def _start_step(self, job, step: StepView, spec, resolved: Dict[str, Any]) -> None:
        """RUNNING + the inputs of the call + a STEP_STARTED audit row, in one transaction: if the process dies the log says what was started."""
        job_id = job["job_id"]
        conn = self._conn()
        try:
            with conn:
                row = conn.execute("SELECT meta_json, retry_count FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, step.step_id)).fetchone()
                meta = {**json.loads((row["meta_json"] if row else None) or "{}"), "resolved_inputs": resolved}
                conn.execute("UPDATE plan_steps SET status = 'RUNNING', started_at = ?, meta_json = ? WHERE job_id = ? AND step_id = ?",
                             (_now(), json.dumps(meta, default=str), job_id, step.step_id))
                self._audit(conn, job_id, "STEP_STARTED", spec.tier, _actor_type(spec), _actor_id(spec),
                            {"step_id": step.step_id, "tool": spec.name, "tier": spec.tier, "attempt": (row["retry_count"] if row else 0) + 1,
                             "inputs": resolved}, job["virtual_clock_date"])
        finally:
            conn.close()

    def _set_step(self, job_id: str, step_id: str, status: str, error: Optional[str] = None, started: bool = False,
                  meta_update: Optional[Dict[str, Any]] = None) -> None:
        conn = self._conn()
        try:
            with conn:
                sets, params = ["status = ?"], [status]
                if error is not None:
                    sets.append("error_message = ?")
                    params.append(error)
                if started:
                    sets.append("started_at = ?")
                    params.append(_now())
                if meta_update:
                    row = conn.execute("SELECT meta_json FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, step_id)).fetchone()
                    sets.append("meta_json = ?")
                    params.append(json.dumps({**json.loads((row["meta_json"] if row else None) or "{}"), **meta_update}, default=str))
                if status in ("COMPLETED", "SKIPPED", "FAILED"):
                    sets.append("completed_at = COALESCE(completed_at, ?)")
                    params.append(_now())
                conn.execute(f"UPDATE plan_steps SET {', '.join(sets)} WHERE job_id = ? AND step_id = ?", (*params, job_id, step_id))
        finally:
            conn.close()

    def _audit_simple(self, job, event: str, tier: int, actor: str, actor_id: str, data: Dict[str, Any]) -> None:
        conn = self._conn()
        try:
            with conn:
                self._audit(conn, job["job_id"], event, tier, actor, actor_id, data, job["virtual_clock_date"])
        finally:
            conn.close()

    # ------------------------------------------------------------------ failures and retries
    def _record_failed_call(self, conn: sqlite3.Connection, job_id: str, step: StepView, call, message: str) -> None:
        """A tool call that failed is still a call: it gets its own `specialist_executions` row (no output, no confidence, the error instead),
        so 'every specialist call is logged' also holds for the attempts that did not work. Written in the caller's transaction."""
        if call is None:
            return
        spec, resolved, duration_ms = call
        conn.execute(
            "INSERT INTO specialist_executions (execution_id, job_id, step_id, specialist_name, tool_name, input_payload, output_payload, "
            "citations_json, confidence_score, duration_ms, model_id, input_tokens, output_tokens, cost_usd, created_at) "
            "VALUES (?,?,?,?,?,?,?,'[]',NULL,?,NULL,0,0,NULL,?)",
            (f"EXEC-{uuid.uuid4().hex[:12]}", job_id, step.step_id, spec.specialist or spec.group, spec.name,
             json.dumps(resolved, default=str), json.dumps({"error": message}), duration_ms, _now()),
        )

    @staticmethod
    def _who(call, step: StepView):
        """(actor_type, actor_id) of a failure: the specialist whose call failed, else the conductor."""
        return (_actor_type(call[0]), _actor_id(call[0])) if call else ("CONDUCTOR", step.tool)

    def _fail_step(self, job_id: str, step: StepView, message: str, transient: bool, call=None, virtual: bool = False) -> TickResult:
        """A step's tool call failed. A transient failure is retried with exponential backoff (up to MAX_RETRIES retries, each one a STEP_RETRY audit row);
        when the retries are used up a person is asked (a TOOL_FAILURE escalation with the error trail) instead of the job failing. A permanent failure
        (bad input, missing data, a bug) fails the step and the job at once: trying again cannot change the answer.

        `virtual`: the failure came from a simulated tool, so the backoff is counted in virtual time (logged in the audit row, not slept)."""
        retries = step.retry_count + 1
        conn = self._conn()
        try:
            job = self._job(conn, job_id)
            if transient and retries <= MAX_RETRIES:
                delay = min(8.0, 0.5 * (2 ** (retries - 1)))
                with conn:
                    self._record_failed_call(conn, job_id, step, call, message)
                    conn.execute("UPDATE plan_steps SET status = 'PENDING', retry_count = ?, error_message = ? WHERE job_id = ? AND step_id = ?",
                                 (retries, message, job_id, step.step_id))
                    self._audit(conn, job_id, "STEP_RETRY", 1, *self._who(call, step),
                                {"step_id": step.step_id, "attempt": retries, "max_retries": MAX_RETRIES, "error": message, "backoff_seconds": delay,
                                 "backoff_clock": "virtual" if virtual else "real"}, job["virtual_clock_date"])
                self.thought(job_id, step.step_id, "conductor", "RETRY",
                             f"{step.step_id} hit a temporary problem ({message}); retry {retries}/{MAX_RETRIES} after {delay:.1f}s{' (virtual time)' if virtual else ''}")
                if not virtual:
                    self._sleep(delay)
                return TickResult(job_id, "RETRYING", "EXECUTING", step.step_id, message)
            if transient:
                return self._escalate_failure(conn, job, step, message, call, retries)
            with conn:
                self._record_failed_call(conn, job_id, step, call, message)
                conn.execute("UPDATE plan_steps SET status = 'FAILED', retry_count = ?, error_message = ?, completed_at = ? WHERE job_id = ? AND step_id = ?",
                             (step.retry_count, message, _now(), job_id, step.step_id))
                conn.execute("UPDATE jobs SET status = 'FAILED', current_phase = 'FAILED', updated_at = ? WHERE job_id = ?", (_now(), job_id))
                self._audit(conn, job_id, "STEP_FAILED", 1, *self._who(call, step), {"step_id": step.step_id, "error": message, "permanent": True},
                            job["virtual_clock_date"])
        finally:
            conn.close()
        self.thought(job_id, step.step_id, "conductor", "FAILURE", f"{step.step_id} failed: {message}")
        return TickResult(job_id, "STEP_FAILED", "FAILED", step.step_id, message)

    def _escalate_failure(self, conn: sqlite3.Connection, job, step: StepView, message: str, call, attempts: int) -> TickResult:
        """The retries are used up: record the failure, keep the step (it can be run again) and ask a person, with every attempt's error."""
        job_id = job["job_id"]
        esc_id = f"ESC-{uuid.uuid4().hex[:10]}"
        trail = []
        for r in conn.execute("SELECT event_data, created_at FROM action_audit_log WHERE job_id = ? AND event_type = 'STEP_RETRY' ORDER BY log_id", (job_id,)):
            d = json.loads(r["event_data"])
            if d.get("step_id") == step.step_id:
                trail.append({"attempt": d.get("attempt"), "error": d.get("error"), "at": r["created_at"]})
        trail.append({"attempt": attempts, "error": message, "at": _now()})
        trail = trail[-attempts:]          # a step that was answered "retry" earlier starts a new trail
        tool = call[0].name if call else step.tool
        blocker = f"{tool} failed {attempts} times in a row; the last error was: {message}"
        question = (f"Step {step.step_id} ({step.title}) could not be completed: the tool {tool} failed on all {attempts} attempts "
                    f"(the first call and {MAX_RETRIES} retries). What should I do?")
        options = ["retry: run the step again (the retry count starts from zero)",
                   "skip: continue without this step (steps that need its result are skipped too)",
                   "abort: stop the job"]
        with conn:
            self._record_failed_call(conn, job_id, step, call, message)
            conn.execute("UPDATE plan_steps SET status = 'WAITING_HUMAN', retry_count = ?, error_message = ? WHERE job_id = ? AND step_id = ?",
                         (attempts, message, job_id, step.step_id))
            conn.execute(
                "INSERT INTO escalations (escalation_id, job_id, step_id, escalation_type, blocker, question, evidence_json, options_json, status, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,'OPEN',?)",
                (esc_id, job_id, step.step_id, "TOOL_FAILURE", blocker, question, json.dumps(trail, default=str), json.dumps(options), _now()),
            )
            conn.execute("UPDATE jobs SET status = 'WAITING_HUMAN', current_phase = 'ESCALATED', updated_at = ? WHERE job_id = ?", (_now(), job_id))
            self._audit(conn, job_id, "STEP_FAILED", 1, *self._who(call, step),
                        {"step_id": step.step_id, "error": message, "attempts": attempts, "retries_exhausted": True, "escalation_id": esc_id}, job["virtual_clock_date"])
            self._audit(conn, job_id, "ESCALATION_RAISED", 1, "CONDUCTOR", tool,
                        {"escalation_id": esc_id, "type": "TOOL_FAILURE", "step_id": step.step_id, "blocker": blocker}, job["virtual_clock_date"])
        self.thought(job_id, step.step_id, "conductor", "ESCALATION", f"Need a human (TOOL_FAILURE): {blocker}")
        return TickResult(job_id, "WAITING_HUMAN", "WAITING_HUMAN", step.step_id, blocker, escalation_id=esc_id)

    # ------------------------------------------------------------------ escalation (ask a human)
    def _escalate(self, job, step: StepView, spec, resolved, result: ToolResult, duration_ms: int, esc: EscalationRequest) -> TickResult:
        job_id = job["job_id"]
        esc_id = f"ESC-{uuid.uuid4().hex[:10]}"
        conn = self._conn()
        try:
            with conn:   # the step result, its WAITING_HUMAN status and the escalation are one write: a crash cannot leave a step waiting for a question that was never stored
                self._commit_step(job, step, spec, resolved, result, duration_ms, status="WAITING_HUMAN", conn=conn)
                conn.execute(
                    "INSERT INTO escalations (escalation_id, job_id, step_id, escalation_type, blocker, question, evidence_json, confidence_json, "
                    "options_json, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,'OPEN',?)",
                    (esc_id, job_id, step.step_id, esc.escalation_type, esc.blocker, esc.question or esc.blocker,
                     json.dumps(esc.evidence, default=str), json.dumps(result.confidence_breakdown, default=str) if result.confidence_breakdown else None,
                     json.dumps(esc.options), _now()),
                )
                conn.execute("UPDATE jobs SET status = 'WAITING_HUMAN', current_phase = 'ESCALATED', updated_at = ? WHERE job_id = ?", (_now(), job_id))
                self._audit(conn, job_id, "ESCALATION_RAISED", 1, "CONDUCTOR", spec.name,
                            {"escalation_id": esc_id, "type": esc.escalation_type, "step_id": step.step_id, "blocker": esc.blocker}, job["virtual_clock_date"])
        finally:
            conn.close()
        self.thought(job_id, step.step_id, "conductor", "ESCALATION", f"Need a human ({esc.escalation_type}): {esc.blocker}")
        return TickResult(job_id, "WAITING_HUMAN", "WAITING_HUMAN", step.step_id, esc.blocker, escalation_id=esc_id)

    def create_job_escalation(self, job_id: str, escalation_type: str, blocker: str, question: str, options: List[str],
                              evidence: List[Dict[str, Any]], step_id: Optional[str] = None) -> str:
        """An escalation that belongs to the job rather than to a step (for example: the planner cannot plan)."""
        esc_id = f"ESC-{uuid.uuid4().hex[:10]}"
        conn = self._conn()
        try:
            with conn:
                job = self._job(conn, job_id)
                conn.execute(
                    "INSERT INTO escalations (escalation_id, job_id, step_id, escalation_type, blocker, question, evidence_json, options_json, status, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,'OPEN',?)",
                    (esc_id, job_id, step_id, escalation_type, blocker, question, json.dumps(evidence, default=str), json.dumps(options), _now()),
                )
                conn.execute("UPDATE jobs SET status = 'WAITING_HUMAN', current_phase = 'ESCALATED', updated_at = ? WHERE job_id = ?", (_now(), job_id))
                self._audit(conn, job_id, "ESCALATION_RAISED", 1, "CONDUCTOR", "PLANNER",
                            {"escalation_id": esc_id, "type": escalation_type, "blocker": blocker}, job["virtual_clock_date"])
        finally:
            conn.close()
        self.thought(job_id, step_id, "conductor", "ESCALATION", f"Need a human ({escalation_type}): {blocker}")
        return esc_id

    def answer_escalation(self, job_id: str, escalation_id: str, answer: Dict[str, Any], answered_by: str = "human") -> Dict[str, Any]:
        """Record a human answer and resume. `answer["decision"]` is one of retry | accept | skip | abort (default retry).
        `answer["inputs"]` (optional) overrides inputs of the step before a retry; `answer["value"]` is the reply to an ask_human question."""
        decision = str(answer.get("decision", "retry")).lower()
        if decision not in ("retry", "accept", "skip", "abort", *DISAGREEMENT_DECISIONS):
            raise StateMachineError(f"Unknown decision '{decision}'. Use retry, accept, skip or abort (use_a, use_b or investigate for a disagreement).")
        effective = DISAGREEMENT_DECISIONS.get(decision, decision)   # use_a: run the step again on the data files; use_b: keep the model's reading
        conn = self._conn()
        try:
            esc = conn.execute("SELECT * FROM escalations WHERE escalation_id = ? AND job_id = ?", (escalation_id, job_id)).fetchone()
            if esc is None:
                raise StateMachineError(f"Escalation '{escalation_id}' not found for job '{job_id}'")
            if esc["status"] != "OPEN":
                raise StateMachineError(f"Escalation '{escalation_id}' is already {esc['status']}")
            job = self._job(conn, job_id)
            step_id = esc["step_id"]
            if effective == "accept" and esc["escalation_type"] == "TOOL_FAILURE":
                raise StateMachineError("A failed tool call has no result to accept. Answer retry, skip or abort.")
            if decision in DISAGREEMENT_DECISIONS and esc["escalation_type"] != "DISAGREEMENT":
                raise StateMachineError(f"'{decision}' answers a DISAGREEMENT escalation, but '{escalation_id}' is a {esc['escalation_type']} escalation")
            with conn:
                conn.execute("UPDATE escalations SET status = 'ANSWERED', answer_json = ?, answered_by = ?, answered_at = ? WHERE escalation_id = ?",
                             (json.dumps(answer, default=str), answered_by, _now(), escalation_id))
                if effective == "abort":
                    conn.execute("UPDATE plan_steps SET status = 'SKIPPED', completed_at = ? WHERE job_id = ? AND status IN ('PENDING','WAITING_HUMAN','WAITING_APPROVAL')",
                                 (_now(), job_id))
                    conn.execute("UPDATE jobs SET status = 'CANCELLED', updated_at = ? WHERE job_id = ?", (_now(), job_id))
                elif step_id:
                    row = conn.execute("SELECT * FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, step_id)).fetchone()
                    if effective == "retry":
                        inputs = json.loads(row["inputs_json"] or "{}")
                        inputs.update(answer.get("inputs") or {})
                        conn.execute("UPDATE plan_steps SET status = 'PENDING', retry_count = 0, error_message = NULL, inputs_json = ?, output_json = NULL, completed_at = NULL "
                                     "WHERE job_id = ? AND step_id = ?", (json.dumps(inputs), job_id, step_id))
                    elif effective == "accept":
                        output = json.loads(row["output_json"]) if row["output_json"] else {}
                        if row["tool_name"] == "ask_human":
                            output = {"status": "ANSWERED", "answer": answer.get("value")}
                        conn.execute("UPDATE plan_steps SET status = 'COMPLETED', output_json = ?, completed_at = ? WHERE job_id = ? AND step_id = ?",
                                     (json.dumps(output, default=str), _now(), job_id, step_id))
                    else:
                        conn.execute("UPDATE plan_steps SET status = 'SKIPPED', error_message = ?, completed_at = ? WHERE job_id = ? AND step_id = ?",
                                     (f"skipped by {answered_by}", _now(), job_id, step_id))
                if effective != "abort":
                    conn.execute("UPDATE jobs SET status = 'EXECUTING', current_phase = 'EXECUTION', updated_at = ? WHERE job_id = ?", (_now(), job_id))
                self._audit(conn, job_id, "ESCALATION_ANSWERED", 1, "HUMAN_USER", answered_by,
                            {"escalation_id": escalation_id, "decision": decision, "step_id": step_id}, job["virtual_clock_date"])
        finally:
            conn.close()
        self.thought(job_id, step_id, "conductor", "HUMAN_ANSWER", f"{answered_by} answered {escalation_id}: {decision}")
        return {"escalation_id": escalation_id, "decision": decision, "step_id": step_id}

    def _open_escalation_id(self, job_id: str, step_id: Optional[str]) -> Optional[str]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT escalation_id FROM escalations WHERE job_id = ? AND status = 'OPEN' ORDER BY created_at DESC LIMIT 1", (job_id,)).fetchone()
            return row["escalation_id"] if row else None
        finally:
            conn.close()

    # ------------------------------------------------------------------ approval gates (Tier 3)
    def _stage_gate(self, job, gate: StepView, steps: List[StepView]) -> TickResult:
        job_id = job["job_id"]
        target = next((s for s in steps if s.step_id == gate.inputs.get("gate_for")), None)
        if target is None or not self.registry.has(target.tool):
            return self._fail_step(job_id, gate, "approval gate has no valid Tier 3 step to guard", transient=False)
        spec = self.registry.get(target.tool)
        project = self._project(job)
        try:
            resolved = resolve_inputs(target.inputs, self._outputs(steps))
        except RefError as exc:
            return self._fail_step(job_id, gate, f"could not build the approval card: {exc}", transient=False)
        idle = self._nothing_to_do(spec, resolved)
        if idle:                                  # nothing to approve: skip the gate; the guarded step is skipped with it
            return self._skip_nothing_to_do(job_id, gate, idle)
        ctx = self._context(job, target, steps, project)
        try:
            inp = spec.input_model.model_validate(resolved)
            card = spec.approval_card(ctx, inp) if spec.approval_card else {"summary": f"Approve {spec.name}"}
        except Exception as exc:
            return self._fail_step(job_id, gate, f"could not build the approval card for {spec.name}: {exc}", transient=False)
        card = {**card, "tool": spec.name, "target_step_id": target.step_id, "inputs": resolved}
        if gate.meta.get("supersedes"):        # an event withdrew an earlier approval of this action: the new card says what changed
            card["supersedes"] = gate.meta["supersedes"]
        routing = route_approval(project, card.get("total_amount_usd"), job["virtual_clock_date"])   # who is asked (None when no amount is involved)
        approval = self.state_machine.stage_human_approval(job_id, gate.step_id, spec.name, card, risk_level="CRITICAL")
        self._set_step(job_id, gate.step_id, "WAITING_APPROVAL", started=True, meta_update={"routing": routing} if routing else None)
        if routing and routing["status"] != "ASSIGNED":
            self._audit_simple(job, "APPROVAL_WAITING", 3, "SYSTEM", "APPROVAL_ROUTER", {"approval_id": approval.approval_id, **routing})
        self.thought(job_id, gate.step_id, "conductor", "APPROVAL_REQUIRED", f"Waiting for a human to approve: {card.get('summary', spec.name)}",
                     {"approval_id": approval.approval_id, "tool": spec.name})
        return TickResult(job_id, "WAITING_APPROVAL", "WAITING_FOR_APPROVAL", gate.step_id, card.get("summary", ""), approval_id=approval.approval_id)

    def _pending_approval_id(self, job_id: str, step_id: str) -> Optional[str]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT approval_id FROM human_approvals WHERE job_id = ? AND step_id = ? AND status = 'PENDING' LIMIT 1", (job_id, step_id)).fetchone()
            return row["approval_id"] if row else None
        finally:
            conn.close()

    def approve(self, job_id: str, approval_id: str, decision: str, user_id: str, reason: str = "", approval_token: str = "",
                human_code: Optional[str] = None, require_code: bool = False) -> Dict[str, Any]:
        """Record a human decision on a staged approval. APPROVE lets the guarded Tier 3 step run on the next tick;
        REJECT skips that step (and what depends on it) but the job still finishes with a report.

        The approval must belong to `job_id` (exact match). The server-side token is checked inside the state machine (`approval_token` is only
        accepted for old callers and must then be the right one). `require_code=True` is for decisions an agent records for a person (MCP):
        the human approval code from the approval card must be given."""
        decision = decision.upper()
        if decision not in ("APPROVE", "REJECT"):
            raise StateMachineError("decision must be APPROVE or REJECT")
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM human_approvals WHERE approval_id = ? AND job_id = ?", (approval_id, job_id)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApprovalNotFound(f"Approval '{approval_id}' not found for job '{job_id}'")
        gate_id = row["step_id"]
        applied: Dict[str, Optional[str]] = {}
        # the approval record and the new state of the gate step (and the job) are one transaction
        self.state_machine.resolve_human_approval(
            approval_id, decision, approval_token or None, user_id, reason, apply_to_steps=False, job_id=job_id, human_code=human_code,
            require_code=require_code, on_resolved=lambda cur: applied.update(target=self._apply_decision(job_id, gate_id, decision, user_id, reason, cur=cur)))
        target_id = applied.get("target")
        self.thought(job_id, gate_id, "conductor", "HUMAN_DECISION", f"{user_id} {'approved' if decision == 'APPROVE' else 'rejected'} {row['action_type']}")
        return {"approval_id": approval_id, "job_id": job_id, "decision": decision, "step_id": gate_id, "target_step_id": target_id,
                "action_type": row["action_type"], "decided_by": user_id}

    def _apply_decision(self, job_id: str, gate_id: str, decision: str, user_id: str, reason: str, cur: Optional[Any] = None) -> Optional[str]:
        """Bring the gate step (and, on REJECT, the step it guards) in line with the decision recorded on the approval. Safe to repeat.
        With `cur` (a cursor or connection inside a transaction the caller owns) nothing is committed here."""
        if cur is None:
            conn = self._conn()
            try:
                with conn:
                    return self._apply_decision(job_id, gate_id, decision, user_id, reason, cur=conn)
            finally:
                conn.close()
        gate = cur.execute("SELECT inputs_json FROM plan_steps WHERE job_id = ? AND step_id = ?", (job_id, gate_id)).fetchone()
        target_id = json.loads(gate["inputs_json"] or "{}").get("gate_for") if gate else None
        now = _now()
        if decision == "APPROVE":
            cur.execute("UPDATE plan_steps SET status = 'COMPLETED', completed_at = ? WHERE job_id = ? AND step_id = ?", (now, job_id, gate_id))
        else:
            cur.execute("UPDATE plan_steps SET status = 'SKIPPED', error_message = ?, completed_at = ? WHERE job_id = ? AND step_id = ?",
                        (f"rejected by {user_id}", now, job_id, gate_id))
            if target_id:
                cur.execute("UPDATE plan_steps SET status = 'SKIPPED', error_message = ?, completed_at = ? WHERE job_id = ? AND step_id = ?",
                            (f"approval rejected by {user_id}: {reason}".strip(), now, job_id, target_id))
        cur.execute("UPDATE jobs SET status = 'EXECUTING', current_phase = 'EXECUTION', updated_at = ? WHERE job_id = ?", (now, job_id))
        return target_id

    def _approved_payload_changed(self, job_id: str, step: StepView, steps: List[StepView], resolved: Dict[str, Any]) -> Optional[str]:
        """None if the inputs this Tier 3 step is about to run with are exactly the ones on the approved card, else a sentence saying so."""
        gate = next((g for g in steps if g.is_gate and g.inputs.get("gate_for") == step.step_id), None)
        if gate is None:
            return None
        conn = self._conn()
        try:
            row = conn.execute("SELECT proposed_payload_json FROM human_approvals WHERE job_id = ? AND step_id = ? AND status IN ('APPROVED','MODIFIED') "
                               "ORDER BY decided_at DESC LIMIT 1", (job_id, gate.step_id)).fetchone()
        finally:
            conn.close()
        card_inputs = (json.loads(row["proposed_payload_json"] or "{}") if row else {}).get("inputs")
        if card_inputs is None:
            return None
        if json.dumps(card_inputs, sort_keys=True, default=str) != json.dumps(resolved, sort_keys=True, default=str):
            return "the approved payload differs from what would now be executed; a new approval is needed"
        return None

    def _grant_for(self, job_id: str, step: StepView, steps: List[StepView]) -> Optional[ApprovalGrant]:
        gate = next((g for g in steps if g.is_gate and g.inputs.get("gate_for") == step.step_id), None)
        if gate is None:
            return None
        conn = self._conn()
        try:
            row = conn.execute("SELECT approval_id, decided_by FROM human_approvals WHERE job_id = ? AND step_id = ? AND status IN ('APPROVED','MODIFIED') "
                               "ORDER BY decided_at DESC LIMIT 1", (job_id, gate.step_id)).fetchone()
        finally:
            conn.close()
        return ApprovalGrant(row["approval_id"], job_id, step.step_id, step.tool, row["decided_by"] or "unknown") if row else None

    # ------------------------------------------------------------------ re-planning
    def _can_replan(self, job_id: str) -> bool:
        conn = self._conn()
        try:
            job = self._job(conn, job_id)
        finally:
            conn.close()
        if job["replan_count"] >= MAX_REPLANS:
            return False
        return bool(getattr(self.llm, "enabled", False))

    def _replan(self, job, failing: StepView, trigger: str) -> bool:
        """Ask the planner for new steps to replace the PENDING ones. Completed steps are never touched."""
        from amber.conductor.llm_planner import Planner

        job_id = job["job_id"]
        steps = self.steps(job_id)
        project = self._project(job)
        completed = {s.step_id: {"tool": s.tool, "summary": s.summary or "", "output_keys": list((s.output or {}).keys())} for s in steps
                     if s.status == "COMPLETED" and not s.is_gate}
        completed[failing.step_id] = {"tool": failing.tool, "summary": f"{failing.tool} reported: {trigger}", "output_keys": []}
        pending = [s for s in steps if s.status == "PENDING"]
        outcome = Planner.replan(job["job_prompt"], project=project, llm=self.llm, virtual_date=job["virtual_clock_date"], job_id=job_id,
                                 completed=completed, pending=[{"step_id": s.step_id, "tool": s.tool, "title": s.title} for s in pending],
                                 trigger=trigger, registry=self.registry, taken_ids=[s.step_id for s in steps if s.status != "PENDING"])
        if outcome.status != "PLANNED" or outcome.plan is None:
            self.thought(job_id, failing.step_id, "conductor", "REPLAN_FAILED", "Re-plan not possible: " + (outcome.reason or "; ".join(outcome.notes)))
            return False
        conn = self._conn()
        try:
            with conn:
                conn.execute("DELETE FROM plan_steps WHERE job_id = ? AND status = 'PENDING'", (job_id,))
                start = (conn.execute("SELECT MAX(step_index) AS m FROM plan_steps WHERE job_id = ?", (job_id,)).fetchone()["m"] or 0) + 1
                for i, s in enumerate(outcome.plan.steps):
                    self._insert_step(conn, job_id, s, start + i)
                conn.execute("UPDATE jobs SET replan_count = replan_count + 1, plan_version = plan_version + 1, updated_at = ? WHERE job_id = ?", (_now(), job_id))
                self._audit(conn, job_id, "PLAN_REVISED", 1, "CONDUCTOR", "PLANNER",
                            {"trigger": trigger, "new_steps": [s.step_id for s in outcome.plan.steps], "removed_steps": [s.step_id for s in pending]},
                            job["virtual_clock_date"])
                # the new plan version is stored in the same transaction as the steps it describes
                save_plan(job_id, self._current_plan(conn, job_id, outcome.plan), reason=f"REPLAN: {trigger}", conn=conn)
        finally:
            conn.close()
        return True

    def _current_plan(self, conn: sqlite3.Connection, job_id: str, new_part: PlanSpec) -> PlanSpec:
        """The whole plan after a re-plan: every step now in `plan_steps` (completed ones as they ran)."""
        specs: List[PlanStepSpec] = []
        for s in [self._view(r) for r in conn.execute("SELECT * FROM plan_steps WHERE job_id = ? ORDER BY step_index", (job_id,))]:
            tier = int(s.meta.get("tier", 1))
            specs.append(PlanStepSpec(step_id=s.step_id, title=s.title, tool=s.tool, inputs=s.inputs if not s.is_gate else {}, depends_on=s.deps,
                                      why=s.why, tier=tier if tier in (1, 2, 3) else 1, kind="approval_gate" if s.is_gate else "tool",
                                      gate_for=s.inputs.get("gate_for") if s.is_gate else None, added_by_system=bool(s.meta.get("added_by_system"))))
        return PlanSpec(goal_summary=new_part.goal_summary, parsed_constraints=new_part.parsed_constraints, assumptions=new_part.assumptions,
                        missing_context=new_part.missing_context, steps=specs, source=new_part.source, template=new_part.template)


def save_plan_if_missing(db_path: Optional[str], job_id: str, plan: PlanSpec, reason: str) -> bool:
    """Store the plan as the next version unless the planner already stored this job's first version."""
    from amber.conductor.plan_store import latest_version

    if latest_version(job_id, db_path) > 0:
        return False
    save_plan(job_id, plan, reason=reason, db_path=db_path)
    return True


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, PermanentToolError):
        return False
    if isinstance(exc, TransientToolError):
        return True
    if isinstance(exc, LLMError):
        return exc.retryable
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, sqlite3.OperationalError) and ("locked" in str(exc).lower() or "busy" in str(exc).lower()):
        return True
    return False
