"""Audit logging (Execution_Plan 4.7): every step and every specialist call is logged, with exact counts, in SQLite. No network."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List

import pytest
from pydantic import BaseModel

from amber.conductor.loop import Conductor
from amber.conductor.plan_models import PlannerResponse
from amber.conductor.plan_validation import validate_plan
from amber.core.db import init_db
from amber.core.service import AmberService
from amber.core.simulator import DiscreteEventSimulator
from amber.core.state_machine import JobStateMachine
from amber.llm.client import LLMClient
from amber.llm.providers.base import Provider
from amber.llm.types import LLMError, ProviderResponse
from amber.tools.registry import ToolRegistry, ToolResult, ToolSpec
from llm_fakes import FakeLLM, NoLLM
from flow_helpers import NO_SLEEP, make_job, q

BUYOUT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $425k"
BUYOUT_TIGHT = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget $300k"

# the 2.6a buy-out plan: 8 tool calls (S1..S7 and the report) and one approval gate that is not a tool call
TOOL_STEPS = ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "REPORT"]
SPECIALIST_OF = {"S2": "spec_inspector", "S3": "bid_analyst", "S4": "schedule_forecaster", "S5": "conductor_mcda"}


@pytest.fixture()
def db(tmp_path) -> str:
    path = str(tmp_path / "audit.db")
    init_db(path)
    return path


def events(db: str, *types: str, job_id: str = "JOB-1") -> List[tuple]:
    marks = ",".join("?" for _ in types)
    return q(db, f"SELECT log_id, event_type, action_tier, actor_type, actor_id, event_data FROM action_audit_log "
                 f"WHERE job_id = ? AND event_type IN ({marks}) ORDER BY log_id", job_id, *types)


def approved_run(db: str) -> Conductor:
    cond = make_job(db, BUYOUT)
    run = cond.run_until_blocked("JOB-1")
    token = q(db, "SELECT approval_token FROM human_approvals WHERE approval_id = ?", run.pending_approval_id)[0][0]
    cond.approve("JOB-1", run.pending_approval_id, "APPROVE", "Priya Raman", "ok", token)
    assert cond.run_until_blocked("JOB-1").job_status == "COMPLETED"
    return cond


class Empty(BaseModel):
    pass


class Out(BaseModel):
    value: int = 0


def custom_job(db: str, handlers: Dict[str, Any], steps: List[dict]) -> Conductor:
    reg = ToolRegistry()
    for name, fn in handlers.items():
        reg.register(ToolSpec(name=name, description=name, tier=1, input_model=Empty, output_model=Out, handler=fn, group="read"))
    reg.register(ToolSpec(name="report", description="r", tier=1, input_model=Empty, output_model=Out,
                          handler=lambda ctx, inp: ToolResult(output={"value": 9}, summary="report"), group="control"))
    JobStateMachine(db_path=db).create_job("JOB-1", "custom", "2027-02-01T08:00:00Z", "project-alpha")
    plan, errors = validate_plan(PlannerResponse.model_validate({"goal_summary": "custom", "steps": steps}), reg)
    assert plan is not None, errors
    cond = Conductor(db_path=db, registry=reg, llm=NoLLM(), sleep=NO_SLEEP)
    cond.start("JOB-1", plan)
    return cond


# ------------------------------------------------------------------------------------------------ a full run, counted exactly
class TestFullRunCounts:
    def test_one_specialist_row_per_tool_call(self, db):
        approved_run(db)
        rows = q(db, "SELECT step_id FROM specialist_executions ORDER BY created_at, rowid")
        assert [r[0] for r in rows] == TOOL_STEPS and len(rows) == 8, "8 tool calls -> 8 rows, no more, no fewer"

    def test_audit_rows_for_the_whole_run(self, db):
        approved_run(db)
        counts = dict(q(db, "SELECT event_type, COUNT(*) FROM action_audit_log WHERE event_type != 'THOUGHT' GROUP BY event_type"))
        assert counts == {"JOB_CREATED": 1, "PLAN_CREATED": 1, "STEP_STARTED": 8, "STEP_COMPLETED": 8, "APPROVAL_STAGED": 1,
                          "APPROVAL_GRANTED": 1, "ACTION_COMMITTED": 1, "JOB_COMPLETED": 1}

    def test_every_step_is_started_before_it_is_completed(self, db):
        approved_run(db)
        started = {json.loads(r[5])["step_id"]: r[0] for r in events(db, "STEP_STARTED")}
        done = {json.loads(r[5])["step_id"]: r[0] for r in events(db, "STEP_COMPLETED")}
        assert set(started) == set(done) == set(TOOL_STEPS)
        assert all(started[s] < done[s] for s in TOOL_STEPS)

    def test_every_status_change_of_a_step_has_an_audit_row(self, db):
        """Each step that is COMPLETED in plan_steps has a STEP_COMPLETED row; the gate's decision is the approval row."""
        approved_run(db)
        completed = {r[0] for r in q(db, "SELECT step_id FROM plan_steps WHERE status = 'COMPLETED' AND tool_name != 'approval_gate'")}
        logged = {json.loads(r[5])["step_id"] for r in events(db, "STEP_COMPLETED")}
        assert completed == logged
        assert q(db, "SELECT status FROM plan_steps WHERE step_id = 'GATE-S7'")[0][0] == "COMPLETED"
        assert len(events(db, "APPROVAL_GRANTED")) == 1

    def test_the_plan_creation_row_lists_the_steps(self, db):
        approved_run(db)
        (row,) = events(db, "PLAN_CREATED")
        data = json.loads(row[5])
        assert data["version"] == 1 and data["steps"] == ["S1", "S2", "S3", "S4", "S5", "S6", "GATE-S7", "S7", "REPORT"]

    def test_who_did_it_is_recorded(self, db):
        approved_run(db)
        by_step = {json.loads(r[5])["step_id"]: (r[3], r[4]) for r in events(db, "STEP_COMPLETED")}
        for step, specialist in SPECIALIST_OF.items():
            assert by_step[step] == ("SPECIALIST", specialist), step
        assert by_step["S1"][0] == "CONDUCTOR" and by_step["REPORT"][0] == "CONDUCTOR"
        (granted,) = events(db, "APPROVAL_GRANTED")
        assert granted[3:5] == ("HUMAN_USER", "Priya Raman") and granted[2] == 3

    def test_each_call_row_has_its_inputs_output_and_timing(self, db):
        approved_run(db)
        for step_id, inputs, output, duration in q(db, "SELECT step_id, input_payload, output_payload, duration_ms FROM specialist_executions"):
            assert isinstance(json.loads(inputs), dict) and json.loads(output), step_id
            assert duration is not None and duration >= 0

    def test_the_started_row_keeps_the_inputs_the_tool_was_called_with(self, db):
        approved_run(db)
        s3 = next(r for r in events(db, "STEP_STARTED") if json.loads(r[5])["step_id"] == "S3")
        assert json.loads(s3[5])["inputs"], "what was attempted is stored before the tool runs"


# ------------------------------------------------------------------------------------------------ the other events
class TestOtherEvents:
    def test_replan_is_logged_as_plan_revised(self, db):
        cond = make_job(db, BUYOUT_TIGHT, llm=FakeLLM("replan_after_no_award"))
        cond.run_until_blocked("JOB-1")
        (row,) = events(db, "PLAN_REVISED")
        data = json.loads(row[5])
        assert data["trigger"].startswith("NO_AWARD") and data["new_steps"] and data["removed_steps"]
        assert len(events(db, "PLAN_CREATED")) == 1, "the first plan is not logged twice"

    def test_escalation_raised_and_answered(self, db):
        cond = make_job(db, BUYOUT)
        # force a low-confidence stop
        cond.threshold = 0.99
        run = cond.run_until_blocked("JOB-1")
        assert run.job_status == "WAITING_HUMAN"
        (raised,) = events(db, "ESCALATION_RAISED")
        esc_id = json.loads(raised[5])["escalation_id"]
        cond.answer_escalation("JOB-1", esc_id, {"decision": "accept"}, answered_by="Priya Raman")
        (answered,) = events(db, "ESCALATION_ANSWERED")
        assert answered[3:5] == ("HUMAN_USER", "Priya Raman")
        assert events(db, "ESCALATION_RAISED")[0][0] < answered[0]

    def test_a_rejection_is_logged_as_approval_rejected(self, db):
        cond = make_job(db, BUYOUT)
        run = cond.run_until_blocked("JOB-1")
        cond.approve("JOB-1", run.pending_approval_id, "REJECT", "Priya Raman", "too expensive")
        cond.run_until_blocked("JOB-1")
        assert len(events(db, "APPROVAL_REJECTED")) == 1 and not events(db, "APPROVAL_GRANTED")
        assert not events(db, "ACTION_COMMITTED"), "nothing was done after the rejection"

    def test_event_received_is_logged_when_the_clock_delivers_an_event(self, db):
        make_job(db, BUYOUT)
        sim = DiscreteEventSimulator(db_path=db, initial_virtual_time="2027-02-01T08:00:00Z")
        sim.schedule_event("EVT-1", "2027-02-04T10:00:00Z", "VENDOR_EMAIL_RECEIVED", {"vendor": "Orion Electric Co."}, job_id="JOB-1")
        sim.advance_time(days=2, job_id="JOB-1")
        assert not events(db, "EVENT_RECEIVED"), "not due yet"
        sim.advance_time(days=2, job_id="JOB-1")
        (row,) = events(db, "EVENT_RECEIVED")
        data = json.loads(row[5])
        assert data["event_id"] == "EVT-1" and data["event_type"] == "VENDOR_EMAIL_RECEIVED" and row[3:5] == ("SYSTEM", "EVENT_SIMULATOR")

    def test_crash_recovery_is_logged(self, db):
        cond = make_job(db, BUYOUT)
        cond.run_until_blocked("JOB-1", max_ticks=2)
        conn = sqlite3.connect(db)
        conn.execute("UPDATE plan_steps SET status = 'RUNNING' WHERE step_id = 'S3'")
        conn.commit()
        conn.close()
        JobStateMachine(db_path=db).rehydrate_active_jobs()
        (row,) = events(db, "RECOVERED_AFTER_CRASH")
        assert row[3:5] == ("SYSTEM", "RECOVERY") and json.loads(row[5])["step_id"] == "S3"


# ------------------------------------------------------------------------------------------------ failed calls are calls too
class TestFailedCalls:
    def test_a_failed_attempt_gets_its_own_row_and_the_retry_another(self, db):
        calls = {"n": 0}

        def flaky(ctx, inp):
            calls["n"] += 1
            if calls["n"] < 2:
                raise TimeoutError("provider timed out")
            return ToolResult(output={"value": 7}, summary="ok", confidence=0.9)

        custom_job(db, {"flaky": flaky}, [{"step_id": "S1", "tool": "flaky"}]).run_until_blocked("JOB-1")
        rows = q(db, "SELECT output_payload, confidence_score FROM specialist_executions WHERE step_id = 'S1' ORDER BY created_at, rowid")
        assert len(rows) == 2 == calls["n"]
        assert json.loads(rows[0][0]) == {"error": "TimeoutError: provider timed out"} and rows[0][1] is None
        assert json.loads(rows[1][0]) == {"value": 7}
        s1_starts = [json.loads(r[5]) for r in events(db, "STEP_STARTED") if json.loads(r[5])["step_id"] == "S1"]
        assert [d["attempt"] for d in s1_starts] == [1, 2] and len(events(db, "STEP_RETRY")) == 1

    def test_a_call_that_fails_for_good_is_logged_and_the_job_fails(self, db):
        custom_job(db, {"broken": lambda ctx, inp: (_ for _ in ()).throw(ValueError("bad data"))}, [{"step_id": "S1", "tool": "broken"}]).run_until_blocked("JOB-1")
        assert q(db, "SELECT COUNT(*) FROM specialist_executions")[0][0] == 1
        (failed,) = events(db, "STEP_FAILED")
        assert "bad data" in json.loads(failed[5])["error"]

    def test_the_journal_marks_failed_calls(self, db):
        custom_job(db, {"broken": lambda ctx, inp: (_ for _ in ()).throw(ValueError("bad data"))}, [{"step_id": "S1", "tool": "broken"}]).run_until_blocked("JOB-1")
        journal = AmberService(db_path=db, force_offline=True).get_journal("JOB-1")
        (call,) = journal["specialist_calls"]
        assert call["ok"] is False and "bad data" in call["error"]
        assert journal["totals"]["failed_calls"] == 1


# ------------------------------------------------------------------------------------------------ the model fallback
class _Stub(Provider):
    def __init__(self):
        super().__init__(api_key=None, base_url="http://stub.invalid")

    @staticmethod
    def default_base_url() -> str:
        return "http://stub.invalid"

    def list_models(self):
        return []


class _Down(_Stub):
    name = "downprov"

    def complete(self, **kw):
        raise LLMError("server", "503 unavailable", status=503, retryable=True)


class _Up(_Stub):
    name = "upprov"

    def complete(self, **kw):
        return ProviderResponse(text='{"ok": true}', input_tokens=3, output_tokens=2, model=kw["model"])


class TestModelFallbackIsLogged:
    def test_fallback_provider_switch_writes_an_audit_row(self, db, monkeypatch):
        monkeypatch.setenv("AMBER_OFFLINE_MODE", "0")
        monkeypatch.setenv("AMBER_WORKER_MODEL", "w-model")
        monkeypatch.setenv("AMBER_PLANNER_MODEL", "p-model")
        monkeypatch.setenv("AMBER_LLM_PROVIDER", "gemini")
        monkeypatch.setenv("AMBER_LLM_CACHE", "off")
        make_job(db, BUYOUT)
        client = LLMClient(_Down(), db_path=db, fallback=_Up(), sleep=lambda s: None)
        monkeypatch.setattr(type(client), "enabled", property(lambda self: True))
        result = client.complete_json("worker", "sys", "user", None, job_id="JOB-1", step_id="S2")
        assert result.fallback_used
        (row,) = events(db, "LLM_FALLBACK")
        data = json.loads(row[5])
        assert data["step_id"] == "S2" and "upprov" in data["message"] and row[3:5] == ("SYSTEM", "LLM_CLIENT")

    def test_no_job_no_audit_row(self, db, monkeypatch):
        monkeypatch.setenv("AMBER_WORKER_MODEL", "w-model")
        monkeypatch.setenv("AMBER_LLM_CACHE", "off")
        client = LLMClient(_Down(), db_path=db, fallback=_Up(), sleep=lambda s: None)
        monkeypatch.setattr(type(client), "enabled", property(lambda self: True))
        client.complete_json("worker", "sys", "user", None)
        assert q(db, "SELECT COUNT(*) FROM action_audit_log WHERE event_type = 'LLM_FALLBACK'")[0][0] == 0


# ------------------------------------------------------------------------------------------------ the journal
class TestJournal:
    def test_journal_matches_the_tables(self, db):
        approved_run(db)
        journal = AmberService(db_path=db, force_offline=True).get_journal("JOB-1")
        assert journal["totals"]["specialist_calls"] == 8 and journal["totals"]["failed_calls"] == 0
        assert journal["totals"]["entries"] == 22 == sum(journal["event_counts"].values())
        assert [e["seq"] for e in journal["entries"]] == sorted(e["seq"] for e in journal["entries"]), "oldest first"
        assert all(e["summary"] for e in journal["entries"])
        assert not any(e["event"] == "THOUGHT" for e in journal["entries"])
        calls = {c["step_id"]: c for c in journal["specialist_calls"]}
        assert calls["S2"]["specialist"] == "spec_inspector" and calls["S2"]["ok"] and calls["S2"]["duration_ms"] is not None

    def test_thoughts_only_on_request(self, db):
        approved_run(db)
        service = AmberService(db_path=db, force_offline=True)
        with_thoughts = service.get_journal("JOB-1", include_thoughts=True)
        assert any(e["event"] == "THOUGHT" for e in with_thoughts["entries"])
        assert with_thoughts["totals"]["entries"] > service.get_journal("JOB-1")["totals"]["entries"]

    def test_unknown_job_has_no_journal(self, db):
        assert AmberService(db_path=db, force_offline=True).get_journal("JOB-NOPE") is None

    def test_a_new_process_reads_the_same_journal(self, db):
        approved_run(db)
        first = AmberService(db_path=db, force_offline=True).get_journal("JOB-1")
        second = AmberService(db_path=db, force_offline=True).get_journal("JOB-1")
        assert first == second
