"""Persistence: the plan, every step result, approvals and escalations live in SQLite only, every change is one
transaction, and a process that starts with no memory continues from the exact same step. No network."""

from __future__ import annotations

import json
import sqlite3

import pytest

from amber.conductor import loop as loop_module
from amber.conductor.llm_planner import Planner
from amber.conductor.loop import Conductor
from amber.conductor.plan_store import load_plan
from amber.core.db import init_db
from amber.core.service import AmberService
from amber.core.state_machine import JobStateMachine
from llm_fakes import FakeLLM, NoLLM
from flow_helpers import NO_SLEEP, make_job, q, statuses

BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"
BUYOUT_TIGHT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $300k"


class ProcessDied(BaseException):
    """Stands for the process being killed at one exact point: BaseException, so no `except Exception` in the code can swallow it."""


@pytest.fixture()
def db(tmp_path) -> str:
    path = str(tmp_path / "persist.db")
    init_db(path)
    return path


def fresh(db: str, llm=None) -> Conductor:
    """A conductor in a "new process": no shared objects with any earlier one."""
    return Conductor(db_path=db, llm=llm if llm is not None else NoLLM(), sleep=NO_SLEEP)


def restart(db: str) -> None:
    """What the service does when it starts: interrupted steps go back to PENDING."""
    JobStateMachine(db_path=db).rehydrate_active_jobs()


# ------------------------------------------------------------------------------------------------ what is stored
class TestWhatIsStored:
    def test_the_plan_is_stored_as_version_1_and_matches_the_steps(self, db):
        make_job(db, BUYOUT)
        plan = load_plan("JOB-1", db_path=db)
        assert plan.version == 1 and [s.step_id for s in plan.steps] == [r[0] for r in q(db, "SELECT step_id FROM plan_steps ORDER BY step_index")]

    def test_a_replan_stores_version_2_and_plan_steps_reflect_it(self, db):
        cond = make_job(db, BUYOUT_TIGHT, llm=FakeLLM("replan_after_no_award"))
        cond.run_until_blocked("JOB-1")
        latest = load_plan("JOB-1", db_path=db)
        assert latest.version == 2 and q(db, "SELECT plan_version FROM jobs")[0][0] == 2
        assert [s.step_id for s in latest.steps] == [r[0] for r in q(db, "SELECT step_id FROM plan_steps ORDER BY step_index")]
        assert [r[0] for r in q(db, "SELECT version FROM job_plans ORDER BY version")] == [1, 2]

    def test_every_finished_step_keeps_inputs_output_citations_confidence_duration(self, db):
        cond = make_job(db, BUYOUT)
        cond.run_until_blocked("JOB-1")
        snap = cond.load("JOB-1")
        done = [s for s in snap["steps"] if s["status"] == "COMPLETED" and s["tool"] not in ("approval_gate",)]
        assert len(done) >= 6
        for s in done:
            assert s["resolved_inputs"] is not None and s["output"] is not None and s["confidence"] is not None and s["duration_ms"] is not None, s["step_id"]
        audit = next(s for s in done if s["tool"] == "spec_audit")
        assert audit["citations"] and audit["resolved_inputs"] == {"package_id": "PKG-26-24-19"}

    def test_the_resolved_inputs_are_stored_before_the_tool_runs(self, db, monkeypatch):
        cond = make_job(db, BUYOUT)

        def die(self, *a, **k):
            raise ProcessDied()

        monkeypatch.setattr(loop_module.ToolRegistry, "invoke", die)
        with pytest.raises(ProcessDied):
            cond.tick("JOB-1")
        step = cond.load("JOB-1")["steps"][0]
        assert step["status"] == "RUNNING" and step["resolved_inputs"] is not None and step["output"] is None

    def test_a_failed_step_keeps_its_error(self, db):
        from test_conductor_loop import TestRetryAndFailure as T, make_custom_job, custom_registry
        from amber.tools.registry import ToolResult

        def boom(ctx, inp):
            raise ValueError("bad value")

        cond = make_custom_job(db, custom_registry({"boom": boom}), [{"step_id": "S1", "tool": "boom"}])
        cond.run_until_blocked("JOB-1")
        step = cond.load("JOB-1")["steps"][0]
        assert step["status"] == "FAILED" and "bad value" in step["error"]

    def test_approvals_and_escalations_are_read_back_from_the_database(self, db):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        snap = fresh(db).load("JOB-1")
        assert [a["approval_id"] for a in snap["pending_approvals"]] == [run.pending_approval_id]
        assert snap["pending_approvals"][0]["proposed_payload"]["tool"] == "create_po"
        tight = make_job(db, BUYOUT_TIGHT, job_id="JOB-2")
        run2 = tight.run_until_blocked("JOB-2")
        esc = fresh(db).load("JOB-2")["open_escalations"]
        assert [e["escalation_id"] for e in esc] == [run2.escalation_id] and esc[0]["type"] == "NO_AWARD" and esc[0]["evidence"]


# ------------------------------------------------------------------------------------------------ nothing in memory
class TestNothingInMemory:
    def test_load_is_read_only_and_identical_from_a_new_instance(self, db):
        cond = make_job(db, BUYOUT)
        for _ in range(3):
            cond.tick("JOB-1")
        before = q(db, "SELECT COUNT(*) FROM action_audit_log")[0][0], q(db, "SELECT step_id, status FROM plan_steps ORDER BY step_index")
        a, b = cond.load("JOB-1"), fresh(db).load("JOB-1")
        assert a == b
        assert before == (q(db, "SELECT COUNT(*) FROM action_audit_log")[0][0], q(db, "SELECT step_id, status FROM plan_steps ORDER BY step_index"))

    def test_the_next_tick_runs_the_same_step_with_the_inputs_the_snapshot_promised(self, db):
        cond = make_job(db, BUYOUT)
        for _ in range(3):
            cond.tick("JOB-1")
        promised = cond.load("JOB-1")["next_step"]
        del cond
        new = fresh(db)
        assert new.load("JOB-1")["next_step"] == promised
        tick = new.tick("JOB-1")
        assert tick.step_id == promised["step_id"] and tick.action == "STEP_COMPLETED"
        stored = next(s for s in new.load("JOB-1")["steps"] if s["step_id"] == promised["step_id"])
        assert stored["resolved_inputs"] == promised["resolved_inputs"] and promised["resolved_inputs"]

    def test_the_service_keeps_no_job_state_and_a_second_service_finishes_the_job(self, db):
        first = AmberService(db_path=db, force_offline=True)
        assert not hasattr(first, "_conductors")
        job_id = first.create_job(BUYOUT)["job_id"]
        for _ in range(4):
            first.conductor.tick(job_id)
        done_before = {s["step_id"]: s["status"] for s in first.conductor.load(job_id)["steps"]}
        del first
        second = AmberService(db_path=db, force_offline=True)
        rec = second.recover_job(job_id)
        assert rec["recovered"] and rec["resumed_from"] is None
        assert {s["step_id"]: s["status"] for s in second.conductor.load(job_id)["steps"]} == done_before
        run = second.conductor.run_until_blocked(job_id)
        assert run.job_status == "WAITING_FOR_APPROVAL"
        out = {s["tool"]: s["output"] for s in second.conductor.load(job_id)["steps"] if s["output"]}
        from tests.alpha_data import BID_FULLY_COMPLIANT, BIDS, leveled_total
        assert out["select_vendor"]["winning_vendor"] == BIDS[BID_FULLY_COMPLIANT]["vendor_name"] and out["select_vendor"]["total_approved_amount_usd"] == leveled_total(BID_FULLY_COMPLIANT)

    def test_recovery_never_plans_again_for_a_job_that_has_a_plan(self, db, monkeypatch):
        service = AmberService(db_path=db, force_offline=True)
        job_id = service.create_job(BUYOUT)["job_id"]
        service.conductor.tick(job_id)
        plan_before = load_plan(job_id, db_path=db).model_dump()

        def no_planning(*a, **k):
            raise AssertionError("the planner must not run again")

        monkeypatch.setattr(Planner, "plan", staticmethod(no_planning))
        AmberService(db_path=db, force_offline=True).recover_job(job_id)
        assert load_plan(job_id, db_path=db).model_dump() == plan_before and q(db, "SELECT COUNT(*) FROM job_plans")[0][0] == 1

    def test_a_plan_that_was_stored_but_never_started_is_started_from_the_stored_plan(self, db, monkeypatch):
        service = AmberService(db_path=db, force_offline=True)
        project_id = "project-alpha"
        from amber.data.project_store import ProjectContext

        project = ProjectContext.load(project_id)
        JobStateMachine(db_path=db).create_job("JOB-P", BUYOUT, f"{project.baseline_date}T08:00:00Z", project_id)
        Planner.plan(BUYOUT, project=project, llm=NoLLM(), job_id="JOB-P", db_path=db)      # the planner stored the plan, then "the process died"
        assert q(db, "SELECT COUNT(*) FROM plan_steps WHERE job_id = 'JOB-P'")[0][0] == 0
        monkeypatch.setattr(Planner, "plan", staticmethod(lambda *a, **k: (_ for _ in ()).throw(AssertionError("no new planning"))))
        rec = AmberService(db_path=db, force_offline=True).recover_job("JOB-P")
        assert rec["resumed_from"] == "stored_plan" and rec["restored_step_count"] >= 8 and rec["next_step_id"] == "S1"
        assert q(db, "SELECT COUNT(*) FROM job_plans WHERE job_id = 'JOB-P'")[0][0] == 1

    def test_a_job_that_died_while_it_was_being_planned_is_planned_from_its_prompt(self, db):
        from amber.data.project_store import ProjectContext

        project = ProjectContext.load("project-alpha")
        JobStateMachine(db_path=db).create_job("JOB-N", BUYOUT, f"{project.baseline_date}T08:00:00Z", "project-alpha")
        rec = AmberService(db_path=db, force_offline=True).recover_job("JOB-N")
        assert rec["resumed_from"] == "planned_now" and rec["restored_step_count"] >= 8


# ------------------------------------------------------------------------------------------------ every change is all-or-nothing
class TestOneTransaction:
    def test_an_escalation_is_never_stored_without_its_step_or_the_other_way_round(self, db, monkeypatch):
        cond = make_job(db, BUYOUT_TIGHT)
        real = Conductor._audit

        def dying(self, conn, job_id, event_type, *a, **k):
            if event_type == "ESCALATION_RAISED":
                raise ProcessDied()
            return real(self, conn, job_id, event_type, *a, **k)

        monkeypatch.setattr(Conductor, "_audit", dying)
        with pytest.raises(ProcessDied):
            cond.run_until_blocked("JOB-1")
        assert q(db, "SELECT COUNT(*) FROM escalations")[0][0] == 0, "no question stored"
        assert q(db, "SELECT status FROM plan_steps WHERE step_id = 'S5'")[0][0] == "RUNNING", "and the step did not move to WAITING_HUMAN"
        assert q(db, "SELECT COUNT(*) FROM specialist_executions WHERE step_id = 'S5'")[0][0] == 0, "nor was its result half-written"
        monkeypatch.undo()
        restart(db)
        run = fresh(db).run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN" and q(db, "SELECT COUNT(*) FROM escalations")[0][0] == 1
        assert q(db, "SELECT COUNT(*) FROM specialist_executions WHERE step_id = 'S5'")[0][0] == 1

    def test_a_step_waiting_for_a_question_nobody_stored_runs_again(self, db):
        cond = make_job(db, BUYOUT)
        cond.tick("JOB-1")
        conn = sqlite3.connect(db)
        conn.execute("UPDATE plan_steps SET status = 'WAITING_HUMAN' WHERE step_id = 'S1'")   # what a half-written escalation used to leave
        conn.commit()
        conn.close()
        run = fresh(db).run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_FOR_APPROVAL" and statuses(cond)["S1"] == "COMPLETED"
        assert q(db, "SELECT COUNT(*) FROM action_audit_log WHERE event_type = 'RECOVERED_AFTER_CRASH'")[0][0] == 1

    def test_a_re_plan_is_stored_with_its_steps_or_not_at_all(self, db, monkeypatch):
        cond = make_job(db, BUYOUT_TIGHT, llm=FakeLLM("replan_after_no_award"))

        def dying(*a, **k):
            raise ProcessDied()

        monkeypatch.setattr(loop_module, "save_plan", dying)
        with pytest.raises(ProcessDied):
            cond.run_until_blocked("JOB-1")
        ids = [r[0] for r in q(db, "SELECT step_id FROM plan_steps ORDER BY step_index")]
        assert "S6" in ids and "S7" in ids and "S8" not in ids, "the old pending steps were not replaced"
        assert q(db, "SELECT plan_version, replan_count FROM jobs")[0] == (1, 0) and q(db, "SELECT COUNT(*) FROM job_plans")[0][0] == 1
        monkeypatch.undo()
        restart(db)
        done = fresh(db, FakeLLM("replan_after_no_award")).run_until_blocked("JOB-1")
        assert done.job_status == "COMPLETED" and q(db, "SELECT plan_version FROM jobs")[0][0] == 2 and load_plan("JOB-1", db_path=db).version == 2

    def test_a_plan_version_and_its_steps_are_written_together_at_start(self, db, monkeypatch):
        from amber.data.project_store import ProjectContext

        project = ProjectContext.load("project-alpha")
        JobStateMachine(db_path=db).create_job("JOB-S", BUYOUT, f"{project.baseline_date}T08:00:00Z", "project-alpha")
        outcome = Planner.plan(BUYOUT, project=project, llm=NoLLM(), job_id=None, db_path=db)     # not stored: the job has no plan yet
        monkeypatch.setattr(loop_module, "save_plan", lambda *a, **k: (_ for _ in ()).throw(ProcessDied()))
        with pytest.raises(ProcessDied):
            fresh(db).start("JOB-S", outcome.plan)
        assert q(db, "SELECT COUNT(*) FROM plan_steps WHERE job_id = 'JOB-S'")[0][0] == 0, "no steps without their plan"
        assert q(db, "SELECT status FROM jobs WHERE job_id = 'JOB-S'")[0][0] != "EXECUTING"


class TestApprovalDecision:
    def die_while_applying(self, monkeypatch):
        def dying(self, *a, **k):
            raise ProcessDied()

        monkeypatch.setattr(Conductor, "_apply_decision", dying)

    @pytest.mark.parametrize("decision", ["APPROVE", "REJECT"])
    def test_a_crash_while_deciding_leaves_the_approval_pending_and_nothing_half_done(self, db, monkeypatch, decision):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        self.die_while_applying(monkeypatch)
        with pytest.raises(ProcessDied):
            cond.approve("JOB-1", run.pending_approval_id, decision, "Priya Raman", "ok")
        assert q(db, "SELECT status FROM human_approvals")[0][0] == "PENDING", "the decision and its effect are one write"
        assert statuses(cond)["GATE-S7"] == "WAITING_APPROVAL" and q(db, "SELECT status FROM jobs")[0][0] == "WAITING_FOR_APPROVAL"
        monkeypatch.undo()
        restart(db)
        again = fresh(db)
        assert again.run_until_blocked("JOB-1").job_status == "WAITING_FOR_APPROVAL"
        again.approve("JOB-1", run.pending_approval_id, decision, "Priya Raman", "ok")
        assert again.run_until_blocked("JOB-1").job_status == "COMPLETED"
        assert q(db, "SELECT COUNT(*) FROM human_approvals")[0][0] == 1
        assert q(db, "SELECT COUNT(*) FROM purchase_orders WHERE status='ISSUED'")[0][0] == (1 if decision == "APPROVE" else 0)

    def test_a_rejection_does_not_end_the_job_before_the_report(self, db):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        cond.approve("JOB-1", run.pending_approval_id, "REJECT", "Priya Raman", "too dear")
        assert q(db, "SELECT status FROM jobs")[0][0] == "EXECUTING" and statuses(cond)["S7"] == "SKIPPED" and statuses(cond)["REPORT"] == "PENDING"

    @pytest.mark.parametrize("decision,gate_status", [("APPROVED", "RUNNING"), ("REJECTED", "WAITING_APPROVAL")])
    def test_a_decision_found_recorded_but_not_applied_is_finished(self, db, decision, gate_status):
        """The half-written state that older code could leave (approval decided, gate step not updated) is repaired by the next tick."""
        cond = make_job(db, BUYOUT)
        cond.run_until_blocked("JOB-1")
        conn = sqlite3.connect(db)
        conn.execute("UPDATE human_approvals SET status = ?, decided_by = 'Priya Raman'", (decision,))
        conn.execute("UPDATE plan_steps SET status = ? WHERE step_id = 'GATE-S7'", (gate_status,))
        conn.commit()
        conn.close()
        done = fresh(db).run_until_blocked("JOB-1")
        st = statuses(cond)
        assert done.job_status == "COMPLETED" and q(db, "SELECT COUNT(*) FROM human_approvals")[0][0] == 1
        assert st["S7"] == ("COMPLETED" if decision == "APPROVED" else "SKIPPED")
        assert q(db, "SELECT COUNT(*) FROM purchase_orders WHERE status='ISSUED'")[0][0] == (1 if decision == "APPROVED" else 0)
        assert q(db, "SELECT COUNT(*) FROM action_audit_log WHERE event_type = 'RECOVERED_AFTER_CRASH'")[0][0] == 1

    def test_a_pending_approval_is_not_staged_twice(self, db):
        cond = make_job(db, BUYOUT)
        cond.run_until_blocked("JOB-1")
        fresh(db).run_until_blocked("JOB-1")
        fresh(db).tick("JOB-1")
        assert q(db, "SELECT COUNT(*) FROM human_approvals WHERE status = 'PENDING'")[0][0] == 1
