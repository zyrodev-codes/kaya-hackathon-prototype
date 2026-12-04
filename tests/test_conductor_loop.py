"""Conductor loop (Execution_Plan 2.4): one generic loop, state in SQLite, gates, retries, re-plan, escalation. No network."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional

import pytest
from pydantic import BaseModel

from amber.conductor.llm_planner import Planner
from amber.conductor.loop import Conductor
from amber.conductor.plan_models import PlannerResponse
from amber.conductor.plan_store import load_plan
from amber.conductor.plan_validation import validate_plan
from amber.core.db import init_db
from amber.core.state_machine import JobStateMachine, StateMachineError
from amber.data.project_store import ProjectContext
from amber.tools import get_registry
from amber.tools.registry import EscalationRequest, ToolRegistry, ToolResult, ToolSpec
from llm_fakes import FakeLLM, NoLLM
from flow_helpers import NO_SLEEP, approval_card, make_job, q, statuses

BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"
BUYOUT_TIGHT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $300k"
CHASE = "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk"
@pytest.fixture()
def db(tmp_path) -> str:
    path = str(tmp_path / "loop.db")
    init_db(path)
    return path


def job_status(db: str, job_id: str = "JOB-1") -> str:
    return q(db, "SELECT status FROM jobs WHERE job_id = ?", job_id)[0][0]


# ------------------------------------------------------------------------------------------------ the happy path
class TestHappyPath:
    def test_buyout_runs_to_the_gate_and_stops(self, db):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        st = statuses(cond)
        assert run.job_status == "WAITING_FOR_APPROVAL" and run.pending_approval_id
        assert [st[s] for s in ("S1", "S2", "S3", "S4", "S5", "S6")] == ["COMPLETED"] * 6
        assert st["GATE-S7"] == "WAITING_APPROVAL" and st["S7"] == "PENDING" and st["REPORT"] == "PENDING"
        assert job_status(db) == "WAITING_FOR_APPROVAL"
        assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0, "nothing irreversible before approval"

    def test_inputs_are_resolved_from_stored_outputs_not_memory(self, db):
        cond = make_job(db, BUYOUT)
        cond.run_until_blocked("JOB-1")
        stored_inputs = json.loads(q(db, "SELECT inputs_json FROM plan_steps WHERE step_id='S2'")[0][0])
        assert stored_inputs == {"package_id": {"$from": "S1", "path": "package_id"}}
        used = json.loads(q(db, "SELECT input_payload FROM specialist_executions WHERE step_id='S2'")[0][0])
        assert used["package_id"] == "PKG-26-24-19"

    def test_approve_then_exactly_one_po_and_a_report(self, db):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        token = q(db, "SELECT approval_token FROM human_approvals WHERE approval_id = ?", run.pending_approval_id)[0][0]
        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman", "ok", token)
        done = cond.run_until_blocked("JOB-1")
        assert done.job_status == "COMPLETED"
        assert statuses(cond)["S7"] == "COMPLETED" and statuses(cond)["REPORT"] == "COMPLETED"
        assert q(db, "SELECT COUNT(*) FROM purchase_orders WHERE status='ISSUED'")[0][0] == 1
        again = cond.run_until_blocked("JOB-1")
        assert again.job_status == "COMPLETED" and q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 1

    def test_report_step_carries_sources_and_the_human_handoff(self, db):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman")
        cond.run_until_blocked("JOB-1")
        report = next(s for s in cond.steps("JOB-1") if s.step_id == "REPORT").output
        assert report["sources"] and any("Approval create_po: APPROVED" in h for h in report["human_handoff"])
        assert "deterministic" in report["ai_models_note"].lower()

    def test_every_step_records_real_duration_and_an_execution_row(self, db):
        cond = make_job(db, BUYOUT)
        cond.run_until_blocked("JOB-1")
        for s in cond.steps("JOB-1"):
            if s.status == "COMPLETED":
                assert q(db, "SELECT duration_ms FROM plan_steps WHERE step_id = ?", s.step_id)[0][0] is not None
                assert q(db, "SELECT COUNT(*) FROM specialist_executions WHERE step_id = ?", s.step_id)[0][0] == 1

    def test_thought_stream_is_persisted_and_pushed_to_listeners(self, db):
        seen: List[str] = []
        cond = Conductor(db_path=db, llm=NoLLM(), sleep=NO_SLEEP, emit=lambda job, step, comp, kind, msg, meta: seen.append(kind))
        make_job(db, BUYOUT, conductor=cond)
        cond.run_until_blocked("JOB-1")
        rows = q(db, "SELECT event_data FROM action_audit_log WHERE event_type = 'THOUGHT' ORDER BY log_id")
        kinds = [json.loads(r[0])["thought_type"] for r in rows]
        assert "STEP_STARTED" in kinds and "STEP_COMPLETED" in kinds and "APPROVAL_REQUIRED" in kinds
        assert "APPROVAL_REQUIRED" in seen
        assert any("PKG-26-24-19" in json.loads(r[0])["message"] for r in rows), "thoughts quote real results"

    def test_submittal_chase_goes_through_the_same_loop(self, db):
        cond = make_job(db, CHASE)
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_FOR_APPROVAL"
        st = statuses(cond)
        assert st["GATE-S5"] == "WAITING_APPROVAL" and st["S4"] == "COMPLETED"
        assert q(db, "SELECT COUNT(*) FROM outbox_messages WHERE status='SENT'")[0][0] == 0
        assert q(db, "SELECT COUNT(*) FROM outbox_messages WHERE status='DRAFT'")[0][0] >= 1
        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Marcus Vance")
        assert cond.run_until_blocked("JOB-1").job_status == "COMPLETED"
        sent = q(db, "SELECT COUNT(*) FROM outbox_messages WHERE status='SENT'")[0][0]
        assert sent >= 1


# ------------------------------------------------------------------------------------------------ state lives in SQLite
class TestStateInSQLite:
    def test_a_new_conductor_instance_continues_a_half_finished_job(self, db):
        first = make_job(db, BUYOUT)
        for _ in range(3):
            first.tick("JOB-1")
        assert statuses(first)["S3"] == "COMPLETED" and statuses(first)["S4"] == "PENDING"
        second = Conductor(db_path=db, llm=NoLLM(), sleep=NO_SLEEP)       # "after a restart": no shared memory
        run = second.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_FOR_APPROVAL"
        assert statuses(second)["S6"] == "COMPLETED"

    def test_a_step_left_running_by_a_crash_is_run_again(self, db):
        cond = make_job(db, BUYOUT)
        cond.tick("JOB-1")
        q_conn = sqlite3.connect(db)
        q_conn.execute("UPDATE plan_steps SET status = 'RUNNING' WHERE step_id = 'S1'")
        q_conn.commit()
        q_conn.close()
        JobStateMachine(db_path=db).rehydrate_active_jobs()
        assert statuses(cond)["S1"] == "PENDING"
        assert cond.run_until_blocked("JOB-1").job_status == "WAITING_FOR_APPROVAL"

    def test_plan_is_stored_as_version_1(self, db):
        make_job(db, BUYOUT)
        assert load_plan("JOB-1", db_path=db).version == 1


# ------------------------------------------------------------------------------------------------ Tier 3 safety
class TestTier3Safety:
    def test_tier3_step_cannot_run_without_a_human_approval(self, db):
        cond = make_job(db, BUYOUT)
        cond.run_until_blocked("JOB-1")
        conn = sqlite3.connect(db)      # tamper: pretend the gate was passed without any human decision
        conn.execute("UPDATE plan_steps SET status = 'COMPLETED' WHERE step_id = 'GATE-S7'")
        conn.execute("UPDATE jobs SET status = 'EXECUTING'")
        conn.commit()
        conn.close()
        run = cond.run_until_blocked("JOB-1")
        assert statuses(cond)["S7"] == "FAILED" and run.job_status == "FAILED"
        assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0
        assert q(db, "SELECT COUNT(*) FROM action_audit_log WHERE event_type = 'TIER3_BLOCKED'")[0][0] == 1

    def test_rejection_skips_the_tier3_step_and_the_job_still_reports(self, db):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        cond.approve("JOB-1", run.pending_approval_id, "REJECT", "Priya Raman", "too expensive")
        done = cond.run_until_blocked("JOB-1")
        st = statuses(cond)
        assert st["GATE-S7"] == "SKIPPED" and st["S7"] == "SKIPPED" and st["REPORT"] == "COMPLETED"
        assert done.job_status == "COMPLETED"
        assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0
        assert q(db, "SELECT status FROM human_approvals")[0][0] == "REJECTED"

    def test_wrong_token_is_refused(self, db):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        with pytest.raises(StateMachineError):
            cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "someone", "", "hmac_wrong")
        assert statuses(cond)["GATE-S7"] == "WAITING_APPROVAL"

    def test_an_approval_cannot_be_used_twice(self, db):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman")
        with pytest.raises(StateMachineError):
            cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman")


# ------------------------------------------------------------------------------------------------ custom tools: retry, failure, low confidence
class Empty(BaseModel):
    pass


class Out(BaseModel):
    value: int = 1


def custom_registry(handlers: Dict[str, Any]) -> ToolRegistry:
    reg = ToolRegistry()
    for name, fn in handlers.items():
        reg.register(ToolSpec(name=name, description=name, tier=1, input_model=Empty, output_model=Out, handler=fn, group="read"))
    reg.register(ToolSpec(name="report", description="r", tier=1, input_model=Empty, output_model=Out, handler=lambda ctx, inp: ToolResult(output={"value": 9}, summary="report"),
                          group="control"))
    return reg


def make_custom_job(db: str, reg: ToolRegistry, steps: List[dict], llm: Any = None) -> Conductor:
    JobStateMachine(db_path=db).create_job("JOB-1", "custom", "2027-02-01T08:00:00Z", "project-alpha")
    plan, errors = validate_plan(PlannerResponse.model_validate({"goal_summary": "custom", "steps": steps}), reg)
    assert plan is not None, errors
    cond = Conductor(db_path=db, registry=reg, llm=llm or NoLLM(), sleep=NO_SLEEP)
    cond.start("JOB-1", plan)
    return cond


class TestRetryAndFailure:
    def test_transient_error_is_retried_with_backoff_then_succeeds(self, db):
        calls = {"n": 0}
        delays: List[float] = []

        def flaky(ctx, inp):
            calls["n"] += 1
            if calls["n"] < 3:
                raise TimeoutError("provider timed out")
            return ToolResult(output={"value": 7}, summary="ok after retries", confidence=0.9)

        reg = custom_registry({"flaky": flaky})
        cond = make_custom_job(db, reg, [{"step_id": "S1", "tool": "flaky"}])
        cond._sleep = delays.append
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "COMPLETED" and calls["n"] == 3
        assert q(db, "SELECT retry_count FROM plan_steps WHERE step_id='S1'")[0][0] == 2
        assert q(db, "SELECT COUNT(*) FROM action_audit_log WHERE event_type='STEP_RETRY'")[0][0] == 2
        assert delays == [0.5, 1.0]

    def test_transient_error_that_never_clears_asks_a_human_after_the_retries(self, db):
        reg = custom_registry({"down": lambda ctx, inp: (_ for _ in ()).throw(ConnectionError("no route"))})
        cond = make_custom_job(db, reg, [{"step_id": "S1", "tool": "down"}])
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN" and statuses(cond)["S1"] == "WAITING_HUMAN"
        assert "no route" in q(db, "SELECT error_message FROM plan_steps WHERE step_id='S1'")[0][0]
        assert q(db, "SELECT escalation_type FROM escalations")[0][0] == "TOOL_FAILURE"

    def test_a_permanent_tool_error_is_not_retried_and_fails_the_job(self, db):
        from amber.tools.registry import PermanentToolError

        calls = {"n": 0}

        def refuses(ctx, inp):
            calls["n"] += 1
            raise PermanentToolError("the bid set is not in the project")

        cond = make_custom_job(db, custom_registry({"refuses": refuses}), [{"step_id": "S1", "tool": "refuses"}])
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "FAILED" and calls["n"] == 1
        assert q(db, "SELECT COUNT(*) FROM escalations")[0][0] == 0, "nobody is asked to retry what cannot work"

    def test_a_transient_tool_error_is_retried_up_to_three_times(self, db):
        from amber.tools.registry import TransientToolError

        calls = {"n": 0}

        def flaky(ctx, inp):
            calls["n"] += 1
            raise TransientToolError("503 service unavailable")

        cond = make_custom_job(db, custom_registry({"flaky": flaky}), [{"step_id": "S1", "tool": "flaky"}])
        run = cond.run_until_blocked("JOB-1")
        assert calls["n"] == 4 and run.job_status == "WAITING_HUMAN"
        assert q(db, "SELECT COUNT(*) FROM action_audit_log WHERE event_type='STEP_RETRY'")[0][0] == 3

    def test_a_bug_in_a_tool_is_not_retried(self, db):
        calls = {"n": 0}

        def broken(ctx, inp):
            calls["n"] += 1
            raise ValueError("bad data")

        reg = custom_registry({"broken": broken})
        cond = make_custom_job(db, reg, [{"step_id": "S1", "tool": "broken"}])
        assert cond.run_until_blocked("JOB-1").job_status == "FAILED" and calls["n"] == 1

    def test_steps_after_a_failure_do_not_run(self, db):
        reg = custom_registry({"broken": lambda ctx, inp: (_ for _ in ()).throw(ValueError("x")), "after": lambda ctx, inp: ToolResult(output={"value": 1}, summary="after")})
        cond = make_custom_job(db, reg, [{"step_id": "S1", "tool": "broken"}, {"step_id": "S2", "tool": "after", "depends_on": ["S1"]}])
        cond.run_until_blocked("JOB-1")
        assert statuses(cond)["S2"] in ("SKIPPED", "PENDING") and statuses(cond)["S2"] != "COMPLETED"


class TestLowConfidenceEscalation:
    def reg(self, conf: float = 0.5):
        return custom_registry({
            "unsure": lambda ctx, inp: ToolResult(output={"value": 3}, summary="not sure", confidence=conf),
            "next": lambda ctx, inp: ToolResult(output={"value": 4}, summary="next", confidence=0.95),
        })

    def steps(self):
        return [{"step_id": "S1", "tool": "unsure"}, {"step_id": "S2", "tool": "next", "depends_on": ["S1"]}]

    def test_low_confidence_stops_the_job_and_asks(self, db):
        cond = make_custom_job(db, self.reg(), self.steps())
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN" and run.escalation_id
        row = q(db, "SELECT escalation_type, status, question FROM escalations")[0]
        assert row[0] == "LOW_CONFIDENCE" and row[1] == "OPEN" and "0.50" in row[2]
        assert statuses(cond) == {"S1": "WAITING_HUMAN", "S2": "PENDING", "REPORT": "PENDING"}
        assert cond.run_until_blocked("JOB-1").ticks[0].action == "BLOCKED", "stays blocked until a human answers"

    def test_human_accepts_and_the_job_continues(self, db):
        cond = make_custom_job(db, self.reg(), self.steps())
        run = cond.run_until_blocked("JOB-1")
        cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "accept"}, "Priya Raman")
        done = cond.run_until_blocked("JOB-1")
        assert done.job_status == "COMPLETED" and statuses(cond)["S1"] == "COMPLETED"
        assert q(db, "SELECT status, answered_by FROM escalations")[0] == ("ANSWERED", "Priya Raman")

    def test_human_skips_the_step_and_dependents_are_skipped_but_the_report_runs(self, db):
        cond = make_custom_job(db, self.reg(), self.steps())
        run = cond.run_until_blocked("JOB-1")
        cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "skip"}, "Priya Raman")
        done = cond.run_until_blocked("JOB-1")
        assert statuses(cond) == {"S1": "SKIPPED", "S2": "SKIPPED", "REPORT": "COMPLETED"} and done.job_status == "COMPLETED"

    def test_human_aborts_the_job(self, db):
        cond = make_custom_job(db, self.reg(), self.steps())
        run = cond.run_until_blocked("JOB-1")
        cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "abort"}, "Priya Raman")
        assert job_status(db) == "CANCELLED"
        assert cond.run_until_blocked("JOB-1").ticks[0].action == "IDLE"

    def test_unknown_decision_and_double_answer_are_refused(self, db):
        cond = make_custom_job(db, self.reg(), self.steps())
        run = cond.run_until_blocked("JOB-1")
        with pytest.raises(StateMachineError):
            cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "shrug"})
        cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "accept"})
        with pytest.raises(StateMachineError):
            cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "accept"})

    def test_confident_results_do_not_escalate(self, db):
        cond = make_custom_job(db, self.reg(conf=0.8), self.steps())
        assert cond.run_until_blocked("JOB-1").job_status == "COMPLETED"
        assert q(db, "SELECT COUNT(*) FROM escalations")[0][0] == 0

    def test_ask_human_waits_and_the_answer_becomes_the_step_output(self, db):
        reg = get_registry()
        JobStateMachine(db_path=db).create_job("JOB-1", "ask", "2027-02-01T08:00:00Z", "project-alpha")
        plan, errors = validate_plan(PlannerResponse.model_validate({"goal_summary": "ask", "steps": [
            {"step_id": "S1", "tool": "ask_human", "inputs": {"question": "Which budget applies?", "options": ["$425k", "$460k"], "reason": "prompt and record differ"}}]}), reg)
        assert plan is not None, errors
        cond = Conductor(db_path=db, llm=NoLLM(), sleep=NO_SLEEP)
        cond.start("JOB-1", plan)
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN"
        assert q(db, "SELECT escalation_type FROM escalations")[0][0] == "QUESTION"
        cond.answer_escalation("JOB-1", run.escalation_id, {"decision": "accept", "value": "$460k"}, "Priya Raman")
        cond.run_until_blocked("JOB-1")
        out = next(s for s in cond.steps("JOB-1") if s.step_id == "S1").output
        assert out == {"status": "ANSWERED", "answer": "$460k"}


# ------------------------------------------------------------------------------------------------ re-plan
class TestReplan:
    def test_no_award_triggers_a_replan_that_replaces_only_pending_steps(self, db):
        llm = FakeLLM("replan_after_no_award")
        cond = make_job(db, BUYOUT_TIGHT, llm=llm)
        run = cond.run_until_blocked("JOB-1")
        st = statuses(cond)
        assert run.job_status in ("COMPLETED", "EXECUTING"), run.job_status
        assert [t.action for t in run.ticks].count("REPLANNED") == 1
        assert st["S5"] == "COMPLETED", "the step that found no award did its job and is final"
        assert all(st[s] == "COMPLETED" for s in ("S1", "S2", "S3", "S4"))
        assert "S6" not in st and "S7" not in st and "GATE-S7" not in st, "the old pending steps were replaced"
        assert st["S8"] == "COMPLETED" and st["REPORT"] == "COMPLETED" and job_status(db) == "COMPLETED"
        assert q(db, "SELECT replan_count, plan_version FROM jobs")[0] == (1, 2)
        assert q(db, "SELECT COUNT(*) FROM purchase_orders")[0][0] == 0
        assert q(db, "SELECT COUNT(*) FROM escalations")[0][0] == 0
        assert llm.calls[0]["role"] == "planner" and "RE-PLAN MODE" in llm.calls[0]["system"]
        assert "NO_AWARD" in llm.calls[0]["user"] and "S5" in llm.calls[0]["user"]

    def test_replan_is_stored_as_a_new_plan_version_with_the_reason(self, db):
        cond = make_job(db, BUYOUT_TIGHT, llm=FakeLLM("replan_after_no_award"))
        cond.run_until_blocked("JOB-1")
        rows = q(db, "SELECT version, reason FROM job_plans ORDER BY version")
        assert [r[0] for r in rows] == [1, 2] and rows[0][1] == "INITIAL_PLAN" and rows[1][1].startswith("REPLAN: NO_AWARD")
        v1, v2 = load_plan("JOB-1", 1, db), load_plan("JOB-1", 2, db)
        assert "S7" in [s.step_id for s in v1.steps] and "S8" in [s.step_id for s in v2.steps]
        assert "S5" in [s.step_id for s in v2.steps], "the finished steps stay in the plan history"

    def test_without_an_llm_no_award_goes_to_a_human_with_options(self, db):
        cond = make_job(db, BUYOUT_TIGHT)
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN"
        row = q(db, "SELECT escalation_type, options_json FROM escalations")[0]
        assert row[0] == "NO_AWARD" and json.loads(row[1])
        assert q(db, "SELECT replan_count FROM jobs")[0][0] == 0

    def test_an_invalid_replan_is_not_applied_and_a_human_is_asked(self, db):
        cond = make_job(db, BUYOUT_TIGHT, llm=FakeLLM("replan_invalid_reuses_id", "replan_invalid_reuses_id"))
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN"
        assert q(db, "SELECT replan_count FROM jobs")[0][0] == 0 and statuses(cond)["S7"] == "PENDING", "old plan untouched"

    def test_replan_is_limited(self, db):
        llm = FakeLLM(*(["replan_after_no_award"] * 5))
        cond = make_job(db, BUYOUT_TIGHT, llm=llm)
        q_conn = sqlite3.connect(db)
        q_conn.execute("UPDATE jobs SET replan_count = 2")
        q_conn.commit()
        q_conn.close()
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN" and llm.calls == []


# ------------------------------------------------------------------------------------------------ "nothing to do" is not a failure
class TestNothingToDo:
    def test_a_chase_with_no_late_submittals_completes_without_asking_for_an_approval(self, db):
        cond = make_job(db, "Chase every submittal more than 90 days late")
        run = cond.run_until_blocked("JOB-1")
        st = statuses(cond)
        assert run.job_status == "COMPLETED"
        assert st["S1"] == "COMPLETED" and st["S4"] == "COMPLETED"          # the tracker and the (empty) draft step ran
        assert st["GATE-S5"] == "SKIPPED" and st["S5"] == "SKIPPED"         # nothing to approve, nothing to send
        assert st["REPORT"] == "COMPLETED"
        assert q(db, "SELECT COUNT(*) FROM human_approvals")[0][0] == 0
        assert q(db, "SELECT COUNT(*) FROM outbox_messages")[0][0] == 0
        reason = q(db, "SELECT error_message FROM plan_steps WHERE step_id = 'GATE-S5'")[0][0]
        assert reason.startswith("nothing to do")
        kinds = [json.loads(r[0])["thought_type"] for r in q(db, "SELECT event_data FROM action_audit_log WHERE event_type = 'THOUGHT'")]
        assert "NOTHING_TO_DO" in kinds

    def test_a_real_input_error_is_still_a_failure(self, db):
        """Only an empty required list counts as 'nothing to do'; a wrong type must still fail loudly."""
        cond = make_job(db, CHASE)
        spec = get_registry().get("track_submittals")
        assert Conductor._nothing_to_do(spec, {"threshold_days": "not a number"}) is None
        send = get_registry().get("send_email")
        assert Conductor._nothing_to_do(send, {"message_ids": []}).startswith("nothing to do")
        assert Conductor._nothing_to_do(send, {"message_ids": ["M1"]}) is None
        assert cond is not None


class TestInvalidWiringIsReplanned:
    def _break_select_vendor(self, db, path="non_compliant_bid_ids"):
        """Simulate a planner mistake: select_vendor gets a list of ids where it needs the `audits` mapping."""
        raw = q(db, "SELECT inputs_json FROM plan_steps WHERE step_id = 'S5'")[0][0]
        inputs = json.loads(raw)
        inputs["spec_audits"] = {"$from": "S2", "path": path}
        conn = sqlite3.connect(db)
        conn.execute("UPDATE plan_steps SET inputs_json = ? WHERE step_id = 'S5'", (json.dumps(inputs),))
        conn.commit()
        conn.close()

    @staticmethod
    def _fixed_plan():
        return {"goal_summary": "fix the wiring", "steps": [
            {"step_id": "S8", "title": "Select the vendor", "tool": "select_vendor", "depends_on": ["S2", "S3", "S4"], "why": "Award by the rules.",
             "inputs": {"spec_audits": {"$from": "S2", "path": "audits"}, "bid_leveling": {"$from": "S3"}, "schedule_forecast": {"$from": "S4"},
                        "budget_usd": 425000.0}}]}

    def test_a_wrong_shape_reference_goes_back_to_the_planner_once(self, db):
        llm = FakeLLM(self._fixed_plan())
        cond = make_job(db, BUYOUT, llm=llm)
        self._break_select_vendor(db)
        run = cond.run_until_blocked("JOB-1")
        st = statuses(cond)
        assert [t.action for t in run.ticks].count("REPLANNED") == 1
        assert st["S5"] == "SKIPPED" and st["S8"] == "COMPLETED"                  # the bad step is replaced, the fixed one ran
        assert "INPUT_INVALID" in llm.calls[0]["user"] and "S5" in llm.calls[0]["user"]
        assert q(db, "SELECT replan_count FROM jobs")[0][0] == 1

    def test_a_reference_to_a_field_that_does_not_exist_is_replanned_too(self, db):
        llm = FakeLLM(self._fixed_plan())
        cond = make_job(db, BUYOUT, llm=llm)
        self._break_select_vendor(db, path="no_such_field")
        run = cond.run_until_blocked("JOB-1")
        assert [t.action for t in run.ticks].count("REPLANNED") == 1 and statuses(cond)["S8"] == "COMPLETED"
        assert "no_such_field" in llm.calls[0]["user"]

    def test_without_an_llm_the_same_mistake_fails_the_step_with_a_clear_message(self, db):
        cond = make_job(db, BUYOUT)
        self._break_select_vendor(db)
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "FAILED"
        msg = q(db, "SELECT error_message FROM plan_steps WHERE step_id = 'S5'")[0][0]
        assert "select_vendor is invalid" in msg and "spec_audits" in msg
